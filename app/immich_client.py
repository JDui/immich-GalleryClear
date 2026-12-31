import asyncio
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import httpx
import ijson

# Immich API reference:
# - deleteAssets: https://api.immich.app/endpoints/assets/deleteAssets
# - searchMetadata: https://api.immich.app/endpoints/search/searchMetadata
# - server-info: https://api.immich.app/endpoints/server-info


@dataclass
class APILogEntry:
    timestamp: str
    method: str
    path: str
    status: Optional[int]
    error: Optional[str] = None
    correlation_id: Optional[str] = None
    raw_error: Optional[Dict[str, Any]] = None


class ImmichClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        log_size: int = 20,
        min_interval_ms: int = 0,
        max_concurrency: int = 6,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self._client: Optional[httpx.AsyncClient] = None
        self.logs: deque[APILogEntry] = deque(maxlen=log_size)
        self._min_interval = max(0, min_interval_ms) / 1000.0
        self._rate_lock = asyncio.Lock()
        self._last_request_at = 0.0
        self._max_concurrency = max(1, max_concurrency)
        self._semaphore = asyncio.Semaphore(self._max_concurrency)

    @staticmethod
    def _truncate(text: Optional[str], max_len: int = 240) -> Optional[str]:
        if text is None:
            return None
        if len(text) <= max_len:
            return text
        return text[: max_len - 3] + "..."

    @staticmethod
    def _sanitize_error_obj(error_obj: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not isinstance(error_obj, dict):
            return None
        keep_keys = ("message", "error", "statusCode", "correlationId")
        sanitized = {k: error_obj.get(k) for k in keep_keys if k in error_obj}
        return sanitized or None

    async def _throttle(self) -> None:
        if self._min_interval <= 0:
            return
        async with self._rate_lock:
            now = time.monotonic()
            wait = self._min_interval - (now - self._last_request_at)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_request_at = time.monotonic()

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=15, follow_redirects=True)
        return self._client

    async def _log(
        self,
        *,
        method: str,
        path: str,
        status: Optional[int],
        error: Optional[str],
        correlation_id: Optional[str],
        raw_error: Optional[Dict[str, Any]] = None,
    ) -> None:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        safe_error = self._truncate(error, 240)
        safe_raw = self._sanitize_error_obj(raw_error)
        self.logs.append(
            APILogEntry(
                timestamp=ts,
                method=method,
                path=path,
                status=status,
                error=safe_error,
                correlation_id=correlation_id,
                raw_error=safe_raw,
            )
        )

    async def _request(
        self, method: str, path: str, *, stream: bool = False, **kwargs: Any
    ) -> httpx.Response:
        client = await self._get_client()
        url = f"{self.base_url}{path}"
        headers = kwargs.pop("headers", {}) or {}
        if self.api_key:
            headers["x-api-key"] = self.api_key
        headers.setdefault("Accept", "*/*")
        try:
            async with self._semaphore:
                await self._throttle()
                if stream:
                    request = client.build_request(method, url, headers=headers, **kwargs)
                    response = await client.send(request, stream=True)
                else:
                    response = await client.request(method, url, headers=headers, **kwargs)
        except httpx.RequestError as exc:  # Network or DNS error
            await self._log(
                method=method,
                path=path,
                status=None,
                error=str(exc),
                correlation_id=None,
                raw_error=None,
            )
            raise

        correlation_id = None
        error_message = None
        error_obj: Optional[Dict[str, Any]] = None
        if response.status_code >= 400:
            try:
                error_obj = response.json()
                correlation_id = error_obj.get("correlationId")
                message = error_obj.get("message") or error_obj.get("error")
                if isinstance(message, list):
                    message = "; ".join(map(str, message))
                error_message = (
                    f"{message or 'Immich API error'} (status {response.status_code})"
                )
            except Exception:
                error_message = f"Immich API error (status {response.status_code})"
                error_obj = None

        await self._log(
            method=method,
            path=path,
            status=response.status_code,
            error=error_message,
            correlation_id=correlation_id,
            raw_error=error_obj,
        )

        if response.status_code >= 400 and not stream:
            response.raise_for_status()

        return response

    async def get_server_info(self) -> Tuple[bool, Optional[int], Optional[str]]:
        """
        Hit Immich server-info endpoint for health check.
        Try `/api/server-info` first (newer path), then fallback to `/server-info` for older deployments.
        Returns: (ok, status_code, error_message)
        """
        paths = ["/api/server-info", "/server-info"]
        last_error: Optional[str] = None
        last_status: Optional[int] = None
        for path in paths:
            try:
                response = await self._request("GET", path)
                return response.is_success, response.status_code, None
            except httpx.HTTPStatusError as exc:
                last_status = exc.response.status_code if exc.response else None
                last_error = str(exc)
                # try next path
            except Exception as exc:
                last_error = str(exc)
        return False, last_status, last_error

    async def get_asset_statistics(self) -> Tuple[Optional[int], Optional[str]]:
        """
        Fetch asset statistics to get total asset count.
        Endpoint: /api/asset/statistics or /api/assets/statistics (permission: asset.statistics)
        Returns (total asset count, debug message) or (None, debug)
        """
        paths = ["/api/asset/statistics", "/asset/statistics", "/api/assets/statistics", "/assets/statistics"]
        for path in paths:
            try:
                resp = await self._request("GET", path)
                data = resp.json()
                if isinstance(data, dict):
                    total = data.get("total")
                    if total is not None:
                        return int(total), f"{path} -> total={total}"
                    return None, f"{path} -> no total, keys={list(data.keys())}"
            except httpx.HTTPStatusError:
                continue
            except Exception:
                continue
        return None, None

    async def search_assets(
        self,
        page: int = 1,
        size: int = 200,
        skip_override: Optional[int] = None,
        album_ids: Optional[List[str]] = None,
    ) -> Tuple[List[Dict[str, Any]], Optional[int]]:
        """
        Use the documented searchMetadata endpoint to fetch assets.
        Reference: https://api.immich.app/endpoints/search/searchMetadata
        """
        skip = skip_override if skip_override is not None else (page - 1) * size
        # Send both page/size and skip/take to be compatible with older/newer Immich versions
        body = {
            "page": page,
            "size": size,
            "skip": skip,
            "take": size,
            "isArchived": False,
            "isTrashed": False,
        }
        if album_ids:
            body["albumIds"] = album_ids
        response = await self._request("POST", "/api/search/metadata", json=body)
        data = response.json()

        # Handle legacy list shapes like [count, count, [items]]
        items_field: Any
        total_count: Optional[int] = None
        if isinstance(data, list):
            if len(data) >= 1 and isinstance(data[0], (int, float)):
                total_count = int(data[0])
            items_field = data[-1] if data else []
        else:
            items_field = data.get("items") or data.get("assets") or data.get("data") or []
            total_count = (
                data.get("totalCount")
                or data.get("total")
                or total_count
            )

        if isinstance(items_field, dict):
            if total_count is None:
                # `count` is the number of items in the current result page in
                # current Immich responses, not the library-wide total. Using
                # it as a total makes every full page look like a one-page
                # library. Only explicit total fields are safe here.
                for key in ("totalCount", "total"):
                    if items_field.get(key) is not None:
                        total_count = items_field.get(key)
                        break
            nested = (
                items_field.get("items")
                or items_field.get("assets")
                or items_field.get("data")
            )
            if nested is not None:
                items_field = nested
            else:
                items_field = list(items_field.values())
        if not isinstance(items_field, list):
            items_field = [items_field]

        normalized: List[Dict[str, Any]] = []
        for item in items_field:
            if not isinstance(item, dict):
                continue
            normalized.append(item)

        try:
            total_count = int(total_count) if total_count is not None else None
        except Exception:
            total_count = None
        return normalized, total_count

    async def delete_assets(self, ids: List[str]) -> Dict[str, Any]:
        """
        Move assets to Immich trash via deleteAssets.
        Reference: https://api.immich.app/endpoints/assets/deleteAssets
        """
        payload = {"ids": ids, "force": False}
        response = await self._request("DELETE", "/api/assets", json=payload)
        return response.json() if response.content else {"status": "ok"}

    async def restore_assets(self, ids: List[str]) -> Tuple[int, List[str]]:
        """
        Restore assets from trash.
        Tries multiple endpoints for compatibility.
        """
        if not ids:
            return 0, []
        payloads = [{"ids": ids}, {"assetIds": ids}]
        paths = [
            "/api/assets/restore",
            "/api/assets/restoreAssets",
            "/api/assets/restore",
            "/api/assets/untrash",
        ]
        for path in paths:
            for body in payloads:
                try:
                    resp = await self._request("POST", path, json=body)
                    data = resp.json() if resp.content else {}
                    failed = []
                    if isinstance(data, dict):
                        failed = (
                            data.get("failedIds")
                            or data.get("failedAssetIds")
                            or data.get("failed")
                            or []
                        )
                    return len(ids) - len(failed), [str(x) for x in failed]
                except httpx.HTTPStatusError:
                    continue
                except Exception:
                    continue
        raise RuntimeError("Failed to restore assets")

    async def ensure_album(self, name: str) -> str:
        """
        Ensure album exists, return albumId.
        Create if missing.
        Reference: https://api.immich.app/endpoints/albums/createAlbum
        """
        # Only create after a successful list. Treating a transient list failure as
        # "not found" can create duplicate tracking albums.
        albums = await self.list_albums()
        for album in albums:
            if album.get("albumName") == name and album.get("id"):
                return str(album["id"])

        # Create
        body = {"albumName": name, "assetIds": []}
        r = await self._request("POST", "/api/albums", json=body)
        data = r.json()
        album_id = data.get("id")
        if not album_id:
            raise RuntimeError("Failed to create album")
        return album_id

    async def add_assets_to_album(
        self, album_id: str, ids: List[str]
    ) -> Tuple[List[str], List[str]]:
        """
        Add assets to album.
        Reference: https://api.immich.app/endpoints/albums/addAssetsToAlbum
        """
        if not ids:
            return [], []
        body = {"ids": ids}
        paths = [
            f"/api/albums/{album_id}/assets",
            f"/api/album/{album_id}/assets",
            f"/api/albums/{album_id}/asset",
        ]
        for path in paths:
            try:
                response = await self._request("PUT", path, json=body)
                try:
                    data = response.json() if response.content else {}
                except Exception:
                    data = {}
                if isinstance(data, dict):
                    failed = (
                        data.get("failedIds")
                        or data.get("failedAssetIds")
                        or data.get("failed")
                        or []
                    )
                    failed_ids = [str(x) for x in failed]
                    failed_set = set(failed_ids)
                    added_ids = [asset_id for asset_id in ids if asset_id not in failed_set]
                    return failed_ids, added_ids
                if isinstance(data, list):
                    failed_ids: List[str] = []
                    added_ids: List[str] = []
                    for item in data:
                        if not isinstance(item, dict):
                            continue
                        asset_id = item.get("id") or item.get("assetId")
                        if not asset_id:
                            continue
                        asset_id = str(asset_id)
                        if item.get("success") is True:
                            added_ids.append(asset_id)
                        elif str(item.get("error") or "").lower() != "duplicate":
                            failed_ids.append(asset_id)
                    return failed_ids, added_ids
                return [], list(ids)
            except httpx.HTTPStatusError as exc:
                if exc.response is not None and exc.response.status_code not in {404, 405}:
                    raise
                continue
        raise RuntimeError("Failed to add assets to album")

    async def remove_assets_from_album(self, album_id: str, ids: List[str]) -> List[str]:
        """
        Remove assets from album.
        """
        if not ids:
            return []
        body = {"ids": ids}
        paths = [
            f"/api/albums/{album_id}/assets",
            f"/api/album/{album_id}/assets",
            f"/api/albums/{album_id}/asset",
        ]
        for path in paths:
            try:
                resp = await self._request("DELETE", path, json=body)
                data = resp.json() if resp.content else {}
                failed = []
                if isinstance(data, dict):
                    failed = (
                        data.get("failedIds")
                        or data.get("failedAssetIds")
                        or data.get("failed")
                        or []
                    )
                return [str(x) for x in failed]
            except httpx.HTTPStatusError:
                continue
            except Exception:
                continue
        raise RuntimeError("Failed to remove assets from album")

    async def list_albums(self) -> List[Dict[str, Any]]:
        response = await self._request("GET", "/api/albums")
        data = response.json()
        if isinstance(data, list):
            return [a for a in data if isinstance(a, dict)]
        raise RuntimeError("Unexpected album list response from Immich")

    async def find_album_by_name(self, name: str) -> Optional[str]:
        albums = await self.list_albums()
        for album in albums:
            if album.get("albumName") == name:
                return album.get("id")
        return None

    async def rename_album(self, album_id: str, new_name: str) -> None:
        """
        Rename album to the correct name to fix garbled titles.
        """
        body = {"albumName": new_name}
        paths = [f"/api/albums/{album_id}", f"/api/album/{album_id}"]
        last_error: Optional[Exception] = None
        for path in paths:
            try:
                await self._request("PUT", path, json=body)
                return
            except Exception as exc:
                last_error = exc
                continue
        if last_error:
            raise last_error

    async def delete_album_by_id(self, album_id: str) -> None:
        """
        Delete an album (does not delete assets).
        """
        paths = [f"/api/albums/{album_id}", f"/api/album/{album_id}"]
        last_error: Optional[Exception] = None
        for path in paths:
            try:
                await self._request("DELETE", path)
                return
            except Exception as exc:
                last_error = exc
                continue
        if last_error:
            raise last_error

    async def delete_album_by_name(self, name: str) -> bool:
        """
        Delete album by name if exists. Returns True if deleted or not found.
        """
        album_id = await self.find_album_by_name(name)
        if not album_id:
            return True
        try:
            await self.delete_album_by_id(album_id)
            return True
        except Exception:
            return False

    @staticmethod
    async def _album_ids(response: httpx.Response) -> Optional[List[str]]:
        """Read only IDs from large album DTOs, never the complete asset tree."""
        ids: List[str] = []
        events = ijson.sendable_list()
        parser = ijson.parse_coro(events)
        embedded = False
        count = 0
        item_id = nested_id = None
        # A fixed chunk bounds both decoded JSON and the event queue.
        async for chunk in response.aiter_bytes(chunk_size=32768):
            parser.send(chunk)
            for path, event, value in events:
                if not path and event not in ("start_map", "map_key", "end_map"):
                    raise ValueError("Unexpected album response from Immich")
                if path == "assetCount":
                    count = int(value or 0)
                elif path in ("assets", "albumAssets") and event == "start_array":
                    embedded = True
                elif path in ("assets.item.id", "albumAssets.item.id"):
                    item_id = value
                elif path in ("assets.item.asset.id", "albumAssets.item.asset.id"):
                    nested_id = value
                elif path in ("assets.item", "albumAssets.item") and event == "end_map":
                    if item_id or nested_id:
                        ids.append(str(item_id or nested_id))
                    item_id = nested_id = None
            events.clear()
        parser.close()
        return ids if embedded or not count else None

    async def list_album_asset_ids(self, album_id: str) -> List[str]:
        """
        Get asset ids in an album.
        """
        paths = [f"/api/albums/{album_id}", f"/api/album/{album_id}"]
        last_error: Optional[Exception] = None
        for path in paths:
            try:
                resp = await self._request("GET", path, stream=True)
                try:
                    resp.raise_for_status()
                    ids = await self._album_ids(resp)
                finally:
                    await resp.aclose()
                if ids is not None:
                    return ids
                return await self._search_album_asset_ids(album_id)
            except httpx.HTTPStatusError as exc:
                last_error = exc
                if exc.response is not None and exc.response.status_code not in {404, 405}:
                    raise
                continue
            except Exception as exc:
                last_error = exc
                continue
        if last_error:
            raise last_error
        raise RuntimeError(f"Unable to list assets for album {album_id}")

    async def _search_album_asset_ids(self, album_id: str) -> List[str]:
        """Compatibility path for Immich versions that omit assets from album DTOs."""
        page_size = 200
        ids = []
        seen = set()
        page = 1
        while page <= 1_048_576:
            # A single first request keeps small albums cheap. Limit speculative
            # lookahead and consume in order, even when responses finish out of order.
            width = 1 if page == 1 else min(4, self._max_concurrency)
            results = await asyncio.gather(*(
                self.search_assets(page=n, size=page_size, album_ids=[album_id])
                for n in range(page, page + width)
            ), return_exceptions=True)
            for result in results:
                if isinstance(result, BaseException):
                    raise result
                items, _ = result  # Immich may report the current page size as total.
                for item in items:
                    asset_id = item.get("id") or item.get("assetId")
                    if not asset_id or asset_id in seen:
                        raise RuntimeError("Album changed during pagination or invalid ID")
                    seen.add(asset_id)
                    ids.append(asset_id)
                if len(items) < page_size:
                    return ids
                page += 1
        raise RuntimeError("Album pagination exceeded safety limit")

    async def list_all_album_asset_ids(self) -> set[str]:
        albums = await self.list_albums()
        album_ids = iter(str(album["id"]) for album in albums if album.get("id"))
        ids: set[str] = set()

        async def collect():
            for album_id in album_ids:
                ids.update(await self.list_album_asset_ids(album_id))

        # A streaming request releases its request slot once headers arrive.
        # Bound the number of album bodies being decoded as well.
        workers = [collect() for _ in range(min(len(albums), self._max_concurrency))]
        results = await asyncio.gather(*workers, return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
        return ids

    async def list_assets(self, skip: int = 0, take: int = 500) -> List[Dict[str, Any]]:
        """
        Fallback asset list when searchMetadata returns empty.
        Uses GET /api/assets (stable list endpoint).
        Reference: https://api.immich.app/endpoints/assets/getAssets
        """
        params = {
            "isArchived": "false",
            "isTrashed": "false",
            "skip": str(skip),
            "take": str(take),
        }
        try:
            response = await self._request("GET", "/api/assets", params=params)
            data = response.json()
            if isinstance(data, dict):
                items = data.get("assets") or data.get("items") or data.get("data") or []
            else:
                items = data
            normalized: List[Dict[str, Any]] = []
            for item in items:
                if isinstance(item, dict):
                    normalized.append(item)
            return normalized
        except httpx.HTTPStatusError as exc:
            # Some deployments may not expose GET /api/assets; fall back to searchMetadata semantics
            if exc.response is not None and exc.response.status_code == 404:
                assets, _ = await self.search_assets(page=1, size=take)
                return assets
            raise

    async def stream_video(self, asset_id: str, *, headers: Dict[str, str]) -> httpx.Response:
        """Prefer Immich's browser playback rendition, including for Live Photos."""
        headers = {**headers, "Accept": "video/*,*/*", "Accept-Encoding": "identity"}
        response = await self._request(
            "GET", f"/api/assets/{asset_id}/video/playback", stream=True, headers=headers
        )
        # Older servers may only expose the original. Preserve range errors (416).
        if response.status_code in (404, 405, 501):
            await response.aclose()
            return await self._request(
                "GET", f"/api/assets/{asset_id}/original", stream=True, headers=headers
            )
        return response

    async def stream_original(
        self, asset_id: str, *, headers: Optional[Dict[str, str]] = None
    ) -> httpx.Response:
        """
        Stream original asset (for gif/video preview when requested).
        Reference: https://api.immich.app/endpoints/assets/downloadFile
        """
        hdrs = headers or {}
        hdrs.setdefault("Accept", "image/gif,image/*,video/*,*/*")
        paths = [
            f"/api/assets/{asset_id}/original",
            f"/api/assets/{asset_id}/original?download=true",
            f"/api/assets/{asset_id}/download",
            f"/api/asset/download/{asset_id}",
            f"/api/asset/original/{asset_id}",
            f"/api/asset/file/{asset_id}",
        ]
        last_exc: Optional[Exception] = None
        for path in paths:
            try:
                resp = await self._request("GET", path, stream=True, headers=hdrs)
                if resp.status_code < 400 and resp.headers.get("content-length") != "0":
                    return resp
                await resp.aclose()
            except Exception as exc:
                last_exc = exc
                continue
        if last_exc:
            raise last_exc
        raise RuntimeError("Unable to fetch original asset")

    async def stream_thumbnail(self, asset_id: str) -> httpx.Response:
        """
        Proxy thumbnail from Immich cache.
        Reference: https://api.immich.app/endpoints/assets/getAssetThumbnail
        Tries multiple query variants to improve compatibility.
        """
        paths = [
            f"/api/assets/{asset_id}/thumbnail?size=preview&format=jpeg",
            f"/api/assets/{asset_id}/thumbnail?size=preview&format=webp",
            f"/api/assets/{asset_id}/thumbnail?size=thumbnail&format=webp",
            f"/api/assets/{asset_id}/thumbnail?size=thumbnail&format=jpeg",
            f"/api/assets/{asset_id}/thumbnail?isWebp=false",
            f"/api/assets/{asset_id}/thumbnail",
            # Legacy paths (older Immich):
            f"/api/asset/thumbnail/{asset_id}",
            f"/api/asset/thumbnail/{asset_id}?isWebp=false",
        ]
        headers = {"Accept": "image/*"}
        last_exc: Optional[Exception] = None
        for path in paths:
            try:
                resp = await self._request("GET", path, stream=True, headers=headers)
                if resp.status_code < 400 and resp.headers.get("content-length") != "0":
                    return resp
                await resp.aclose()
            except Exception as exc:
                last_exc = exc
                continue
        if last_exc:
            raise last_exc
        raise RuntimeError("Unable to fetch thumbnail")

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None
