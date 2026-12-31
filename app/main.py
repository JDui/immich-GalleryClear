import logging
import math
import asyncio
import os
import random
import sqlite3
import time
from collections import OrderedDict
from datetime import datetime
from functools import wraps
from pathlib import Path
from uuid import uuid4
from typing import Dict, List, Optional, Set, Tuple

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .album_index import AlbumIndex
from .immich_client import ImmichClient
from .models import SeenRepository
from .schemas import (
    AssetItem,
    DebugDBInfo,
    DebugLogEntry,
    DebugLogResponse,
    DebugStatus,
    DeleteRequest,
    DeleteResponse,
    NextRequest,
    NextResponse,
    RandomResponse,
    RoundAsset,
    RoundSnapshotRequest,
    UISettingsRequest,
)


def get_env_int(key: str, default: int) -> int:
    try:
        return int(os.getenv(key, default))
    except ValueError:
        return default


IMMICH_BASE_URL = os.getenv("IMMICH_BASE_URL", "").rstrip("/")
IMMICH_API_KEY = os.getenv("IMMICH_API_KEY", "")

# UI defaults (persisted in DB once user changes)
DEFAULT_GRID_ROWS = 3
DEFAULT_GRID_COLS = 2
DEFAULT_GRID_COUNT = DEFAULT_GRID_ROWS * DEFAULT_GRID_COLS
DEFAULT_FILTER_MODE = "exclude-prescreen"
DEFAULT_THEME = "rainbow"
THEME_OPTIONS = {"rainbow", "gradient", "blur"}
PAGE_SIZE = 200
MAX_GRID_COUNT = get_env_int("MAX_GRID_COUNT", 500)

SEARCH_MAX_PAGES = get_env_int("SEARCH_MAX_PAGES", 30)

# Album names
SEEN_ALBUM_NAME = "immichClearSeen"
FAV_ALBUM_NAME = "iCCollection"

# API pacing / log size controls
IMMICH_LOG_SIZE = get_env_int("IMMICH_LOG_SIZE", 50)
IMMICH_MIN_INTERVAL_MS = get_env_int("IMMICH_MIN_INTERVAL_MS", 10)
IMMICH_MAX_CONCURRENCY = get_env_int("IMMICH_MAX_CONCURRENCY", 10)
ALBUM_CACHE_TTL_SEC = get_env_int("ALBUM_CACHE_TTL_SEC", 300)
ALBUM_ID_CACHE_TTL_SEC = get_env_int("ALBUM_ID_CACHE_TTL_SEC", 300)
ALL_ALBUM_CACHE_TTL_SEC = get_env_int("ALL_ALBUM_CACHE_TTL_SEC", 60)
PAGES_CACHE_TTL_SEC = get_env_int("PAGES_CACHE_TTL_SEC", 300)
PAGE_PROBE_LIMIT = get_env_int("PAGE_PROBE_LIMIT", 1_048_576)


def validate_count(count: int) -> None:
    if count <= 0:
        raise HTTPException(status_code=400, detail="count 必须大于 0")
    if count > MAX_GRID_COUNT:
        raise HTTPException(
            status_code=400,
            detail=f"count 不能超过 {MAX_GRID_COUNT}",
        )

# If DB_PATH is set to empty string, fall back to default to avoid sqlite errors
_db_env = os.getenv("DB_PATH")
DB_PATH_RAW = _db_env or "/app/data/random_cleaner.db"
if DB_PATH_RAW.endswith("/"):
    DB_PATH_RAW = os.path.join(DB_PATH_RAW.rstrip("/"), "random_cleaner.db")
DB_PATH = DB_PATH_RAW
ACTIVE_DB_PATH = DB_PATH
DEBUG_MODE = os.getenv("DEBUG_MODE", "false").lower() == "true"

# Ensure database directory exists when running locally (outside container)
Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
# Ensure file exists (sqlite will create if missing). If permission denied, we handle below.
try:
    Path(DB_PATH).touch(exist_ok=True)
except Exception:
    pass


def init_seen_repository() -> SeenRepository:
    """
    Try configured DB_PATH; if it fails and ALLOW_DB_FALLBACK=true, fall back to /tmp.
    """
    allow_fallback = os.getenv("ALLOW_DB_FALLBACK", "true").lower() == "true"
    try:
        global ACTIVE_DB_PATH
        repo = SeenRepository(DB_PATH)
        ACTIVE_DB_PATH = DB_PATH
        return repo
    except (sqlite3.OperationalError, PermissionError) as exc:
        if not allow_fallback:
            raise
        fallback = "/tmp/random_cleaner.db"
        Path(fallback).parent.mkdir(parents=True, exist_ok=True)
        print(f"[warn] DB path not writable: {DB_PATH}, fallback to {fallback}. Error: {exc}")
        repo = SeenRepository(fallback)
        ACTIVE_DB_PATH = fallback
        return repo


seen_repo = init_seen_repository()


def load_ui_settings() -> tuple[int, str, str]:
    return seen_repo.get_ui_settings(DEFAULT_GRID_COUNT, DEFAULT_FILTER_MODE, DEFAULT_THEME)


immich_client = ImmichClient(
    IMMICH_BASE_URL,
    IMMICH_API_KEY,
    log_size=IMMICH_LOG_SIZE,
    min_interval_ms=IMMICH_MIN_INTERVAL_MS,
    max_concurrency=IMMICH_MAX_CONCURRENCY,
)

_album_asset_cache: Dict[str, Tuple[Set[str], float]] = {}
_album_id_cache: Dict[str, Tuple[str, float]] = {}
_all_album_asset_cache: Optional[Tuple[Set[str], float]] = None
_page_cache: Dict[int, Tuple[int, Optional[int], float]] = {}

# One small record per open document. Large album sets stay shared and are
# updated by mark/undo actions. API callers without a view retain TTL semantics.
_views: OrderedDict[str, set[str]] = OrderedDict()
_tail_task: Optional[asyncio.Task] = None
_deferred_pages: Dict[str, Set[int]] = {}


def remember_view(view: Optional[str]) -> None:
    if view:
        if len(view) > 80:
            raise HTTPException(status_code=400, detail="Invalid view identifier")
        _views.setdefault(view, set())
        _views.move_to_end(view)
        if len(_views) > 128:
            _views.popitem(last=False)


def _is_cache_valid(ts: float, ttl: int) -> bool:
    if ttl <= 0:
        return True
    return (time.monotonic() - ts) <= ttl

async def get_album_id_cached(name: str, *, create_if_missing: bool = False) -> Optional[str]:
    entry = _album_id_cache.get(name)
    if entry and _is_cache_valid(entry[1], ALBUM_ID_CACHE_TTL_SEC):
        return entry[0]
    if create_if_missing:
        album_id = await immich_client.ensure_album(name)
    else:
        album_id = await immich_client.find_album_by_name(name)
    if album_id:
        _album_id_cache[name] = (album_id, time.monotonic())
    return album_id

_slots = {SEEN_ALBUM_NAME: 0, FAV_ALBUM_NAME: 1}
_index = AlbumIndex(ACTIVE_DB_PATH + ".albums.sqlite")
_revision = dict.fromkeys(_slots, 0)
_locks = {name: asyncio.Lock() for name in _slots}
_workers = []
_source = {}
_activity = {name: asyncio.Event() for name in _slots}


def publish_album(name, ids):
    global _all_album_asset_cache
    previous = _album_asset_cache.get(name)
    _album_asset_cache[name] = (ids, time.monotonic())
    if previous is None or previous[0] != ids:
        _all_album_asset_cache = None
        _deferred_pages.clear()
        seen_repo.clear_exhausted_pages()


async def refresh_album(name, background):
    async with _locks[name]:
        if not background and name in _album_asset_cache:
            return True
        revision = _revision[name]
        slot = _slots[name]
        if background:
            album = await immich_client.find_album_by_name(name)
        else:
            album = await get_album_id_cached(name, create_if_missing=False)
        if revision != _revision[name]:
            return False
        if album:
            _album_id_cache[name] = (album, time.monotonic())
        else:
            _album_id_cache.pop(name, None)
        if _source.get(name) != album:
            _album_asset_cache.pop(name, None)
            _source[name] = album
        if album and name not in _album_asset_cache:
            cached = _index.load(slot, album)
            if cached is not None:
                publish_album(name, cached)
                if not background:
                    return True
        ids = set(await immich_client.list_album_asset_ids(album)) if album else set()
        # A concurrent confirmed edit invalidates the entire paginated snapshot.
        if revision != _revision[name]:
            return False
        old = _album_asset_cache.get(name)
        if not old or old[0] != ids:
            _index.replace(slot, album, ids)
        publish_album(name, ids)
        return True


async def reconcile_album(name):
    while True:
        try:
            complete = await refresh_album(name, True)
            if complete:
                # No repeated background downloads while the gallery is idle.
                _activity[name].clear()
                await asyncio.sleep(max(30, ALBUM_CACHE_TTL_SEC))
                await _activity[name].wait()
                continue
            delay = 10
        except Exception as exc:
            logging.warning("Album reconciliation failed (%s), retrying", type(exc).__name__)
            delay = 30
        await asyncio.sleep(delay)


async def get_album_asset_ids_cached(name: str, reuse: bool = False) -> Set[str]:
    _activity[name].set()
    while name not in _album_asset_cache:
        await refresh_album(name, False)
    return set(_album_asset_cache[name][0])


def record_membership(name, ids, add):
    _revision[name] += 1
    _activity[name].set()
    album = _album_id_cache.get(name, (None,))[0]
    if album and name not in _album_asset_cache:
        # An edit can precede the first filter request, even during warmup.
        _index.update(_slots[name], album, ids, add)
    elif album:
        if _source.get(name) != album:
            _index.replace(_slots[name], album, _album_asset_cache[name][0])
            _source[name] = album
        _index.update(_slots[name], album, ids, add)


async def get_all_album_asset_ids_cached(reuse: bool = False) -> Set[str]:
    global _all_album_asset_cache
    if _all_album_asset_cache and (reuse or _is_cache_valid(_all_album_asset_cache[1], ALL_ALBUM_CACHE_TTL_SEC)):
        return set(_all_album_asset_cache[0])
    ids = await immich_client.list_all_album_asset_ids()
    previous_ids = _all_album_asset_cache[0] if _all_album_asset_cache else None
    _all_album_asset_cache = (ids, time.monotonic())
    if previous_ids is not None and previous_ids != ids:
        _deferred_pages.pop("exclude-albums", None)
        seen_repo.clear_exhausted_pages("exclude-albums")
    return set(ids)

def cache_add_album_assets(name: str, ids: List[str]) -> None:
    global _all_album_asset_cache
    if not ids:
        return
    record_membership(name, ids, True)
    entry = _album_asset_cache.get(name)
    if entry:
        entry[0].update(ids)
        _album_asset_cache[name] = (entry[0], time.monotonic())
    if _all_album_asset_cache:
        _all_album_asset_cache[0].update(ids)
        _all_album_asset_cache = (_all_album_asset_cache[0], time.monotonic())

def cache_remove_album_assets(name: str, ids: List[str]) -> None:
    global _all_album_asset_cache
    if not ids:
        return
    record_membership(name, ids, False)
    entry = _album_asset_cache.get(name)
    if entry:
        entry[0].difference_update(ids)
        _album_asset_cache[name] = (entry[0], time.monotonic())
    if _all_album_asset_cache:
        _all_album_asset_cache[0].difference_update(ids)
        _all_album_asset_cache = (_all_album_asset_cache[0], time.monotonic())
    _deferred_pages.clear()
    if name in {SEEN_ALBUM_NAME, FAV_ALBUM_NAME}:
        seen_repo.clear_exhausted_pages("exclude-prescreen")
    seen_repo.clear_exhausted_pages("exclude-albums")

def clear_album_cache(name: str) -> None:
    global _all_album_asset_cache
    _revision[name] += 1
    _index.replace(_slots[name], None, ())
    _album_asset_cache.pop(name, None)
    _album_id_cache.pop(name, None)
    _all_album_asset_cache = None
    _deferred_pages.clear()
    if name in {SEEN_ALBUM_NAME, FAV_ALBUM_NAME}:
        seen_repo.clear_exhausted_pages("exclude-prescreen")
    seen_repo.clear_exhausted_pages("exclude-albums")


app = FastAPI(title="Immich Random Cleaner", version="0.7.43", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory="app/static"), name="static")
templates = Jinja2Templates(directory="app/templates")
_operation_lock = asyncio.Lock()
_action_jobs: dict[str, dict] = {}
_action_tasks: set[asyncio.Task] = set()


async def wait_for_actions() -> None:
    if _action_tasks:
        await asyncio.gather(*(asyncio.shield(task) for task in list(_action_tasks)))


def serialized_operation(func):
    """Serialize stateful UI operations across tabs in this single-worker app."""
    @wraps(func)
    async def wrapper(*args, **kwargs):
        async with _operation_lock:
            return await func(*args, **kwargs)

    return wrapper


def random_page_order(pages: Set[int]) -> List[int]:
    """Pick the first page uniformly, then randomize any overflow pages."""
    remaining = list(pages)
    if not remaining:
        return []
    first_page = random.choice(remaining)
    remaining.remove(first_page)
    random.shuffle(remaining)
    return [first_page, *remaining]


async def load_excluded_ids(filter_mode: str, reuse: bool = False) -> Set[str]:
    if filter_mode == "all":
        return set()
    if filter_mode == "exclude-prescreen":
        seen_ids, favorite_ids = await asyncio.gather(
            get_album_asset_ids_cached(SEEN_ALBUM_NAME, reuse),
            get_album_asset_ids_cached(FAV_ALBUM_NAME, reuse),
        )
        seen_ids.update(favorite_ids)
        return seen_ids
    if filter_mode == "exclude-albums":
        return await get_all_album_asset_ids_cached(reuse)
    raise HTTPException(status_code=400, detail="filter_mode 无效")


def normalize_asset(item: dict) -> Optional[AssetItem]:
    asset_id = item.get("id") or item.get("assetId")
    if not asset_id:
        return None

    file_name = (
        item.get("originalFileName")
        or item.get("fileName")
        or item.get("displayName")
    )
    mime_type = (
        item.get("originalMimeType")
        or item.get("mimeType")
        or (item.get("exifInfo") or {}).get("mimeType")
    )
    is_gif = (
        str(mime_type or "").lower().split(";")[0] == "image/gif"
        or (file_name or "").lower().endswith(".gif")
        or item.get("isGif") is True
    )

    return AssetItem(
        id=str(asset_id),
        fileName=file_name,
        createdAt=item.get("createdAt") or item.get("updatedAt"),
        type=item.get("type"),
        mimeType=mime_type,
        livePhotoVideoId=item.get("livePhotoVideoId") or None,
        isGif=is_gif,
    )


def build_round_snapshot(
    count: int, filter_mode: str, assets: List[RoundAsset]
) -> dict:
    safe_assets: List[dict] = []
    for asset in assets:
        try:
            parsed = RoundAsset(**asset) if isinstance(asset, dict) else asset
        except Exception:
            continue
        mark = parsed.mark if parsed.mark in {"delete", "album", "none"} else "none"
        safe_assets.append(
            {
                "id": parsed.id,
                "fileName": parsed.fileName,
                "createdAt": parsed.createdAt,
                "type": parsed.type,
                "mimeType": parsed.mimeType,
                "livePhotoVideoId": parsed.livePhotoVideoId,
                "isGif": bool(parsed.isGif),
                "mark": mark,
            }
        )
    return {
        "count": int(count),
        "filter_mode": filter_mode,
        "assets": safe_assets,
    }


def store_prev_round(
    count: int, filter_mode: str, assets: List[RoundAsset], ready: bool
) -> None:
    payload = build_round_snapshot(count, filter_mode, assets)
    seen_repo.set_prev_round(payload, ready=ready)


def store_current_round(
    count: int, filter_mode: str, assets: List[RoundAsset], ready: bool
) -> None:
    payload = build_round_snapshot(count, filter_mode, assets)
    seen_repo.set_current_round(payload, ready=ready)


def snapshot_assets_to_items(raw_assets: list) -> List[AssetItem]:
    assets: List[AssetItem] = []
    for item in raw_assets:
        try:
            assets.append(AssetItem(**item))
        except Exception:
            continue
    return assets


def snapshot_count(snapshot: dict, fallback: int) -> int:
    try:
        count_val = snapshot.get("count")
        if count_val is not None:
            return max(1, int(count_val))
    except Exception:
        pass
    try:
        rows = snapshot.get("rows")
        cols = snapshot.get("cols")
        if rows is not None and cols is not None:
            return max(1, int(rows) * int(cols))
    except Exception:
        pass
    return max(1, int(fallback))


def store_current_round_from_items(
    count: int, filter_mode: str, items: List[AssetItem]
) -> None:
    store_current_round(count, filter_mode, items, True)


def adjust_counter(key: str, delta: int) -> None:
    seen_repo.incr_counter(key, delta)


async def probe_last_page(
    page_size: int, pages: Dict[int, List[AssetItem]], hint: Optional[int]
) -> int:
    """Bracket the tail around a previous result, then bisect the gap."""
    first_ids = tuple(item.id for item in pages[1])
    if not first_ids:
        return 1

    async def occupied(page: int) -> bool:
        if page not in pages:
            items, _ = await immich_client.search_assets(page=page, size=page_size)
            parsed = [asset for item in items if (asset := normalize_asset(item)) is not None]
            if tuple(item.id for item in parsed) == first_ids:
                raise RuntimeError("Immich 分页响应重复第一页，无法安全探测总页数")
            pages[page] = parsed
        return bool(pages[page])

    # A saved page number is only a starting point, never proof of a boundary.
    start = hint if hint and 1 < hint <= PAGE_PROBE_LIMIT else 1
    step = 1
    # Without a hint, first bracket the common 2..2048 range. An occupied
    # upper endpoint continues outward, so this is not a library size cap.
    cold = start == 1 and PAGE_PROBE_LIMIT >= 2048
    if cold and len(first_ids) < page_size and not await occupied(2):
        return 1
    if cold:
        start = 2048
    if await occupied(start):
        low = start
        while True:
            if low >= PAGE_PROBE_LIMIT:
                raise RuntimeError(f"分页探测超过安全上限 {PAGE_PROBE_LIMIT}，请检查 Immich 分页响应")
            high = min(PAGE_PROBE_LIMIT, low + step)
            if not await occupied(high):
                break
            low = high
            step *= 2
    elif cold:
        low, high = 1, start
    else:
        high = start
        while True:
            low = max(1, high - step)
            if await occupied(low):
                break
            high = low
            step *= 2

    while high - low > 1:
        mid = (low + high) // 2
        if await occupied(mid):
            low = mid
        else:
            high = mid
    return low


async def check_tail(hint: int) -> int:
    """Only fetch the first ID of each logical page, not 200 full assets."""
    async def first_id(page: int):
        offset = (page - 1) * PAGE_SIZE
        items, _ = await immich_client.search_assets(page=offset + 1, size=1)
        if not items:
            return None
        return items[0].get("id") or items[0].get("assetId")

    if 1 < hint < PAGE_PROBE_LIMIT:
        try:
            first, tail, beyond = await asyncio.gather(
                first_id(1), first_id(hint), first_id(hint + 1)
            )
            if first and tail and first != tail and not beyond:
                return hint
        except (httpx.HTTPError, RuntimeError):
            # Older servers may reject large offsets. Verify with normal pages.
            pass
    items, _ = await immich_client.search_assets(page=1, size=PAGE_SIZE)
    pages = {1: [a for item in items if (a := normalize_asset(item)) is not None]}
    return await probe_last_page(PAGE_SIZE, pages, hint)


def schedule_tail_check(hint: int) -> None:
    """Coalesce reloads. An open document never waits on this network work."""
    global _tail_task
    if _tail_task and not _tail_task.done():
        return

    async def refresh():
        try:
            actual = await check_tail(hint)
            async with _operation_lock:
                entry = _page_cache.get(PAGE_SIZE)
                if entry and entry[0] == hint and actual != hint:
                    seen_repo.clear_exhausted_pages()
                    _deferred_pages.clear()
                    seen_repo.set_total_pages_record(actual)
                    _page_cache[PAGE_SIZE] = (actual, None, time.monotonic())
        except Exception:
            # Preserve the last usable boundary on transient upstream failures.
            logging.getLogger(__name__).warning("Background page validation failed", exc_info=True)

    _tail_task = asyncio.create_task(refresh())


async def fetch_random_assets(
    count: int,
    filter_mode: str = "all",
    force_validate_pages: bool = False,
    omit_ids: Optional[Set[str]] = None,
    view: Optional[str] = None,
) -> RandomResponse:
    validate_count(count)
    # Pending mutations must never reappear, even in the seen-image fallback.
    omit_ids = set(omit_ids or ())
    for job in _action_jobs.values():
        if not job["done"]:
            omit_ids.update(job["ids"])
    if filter_mode not in {"all", "exclude-prescreen", "exclude-albums"}:
        raise HTTPException(status_code=400, detail="filter_mode 无效")
    if not IMMICH_BASE_URL or not IMMICH_API_KEY:
        raise HTTPException(
            status_code=500,
            detail="IMMICH_BASE_URL 或 IMMICH_API_KEY 未配置",
        )

    page_size = PAGE_SIZE
    pages_used: List[int] = []
    total_pages_calculated: Optional[int] = None
    total_assets: Optional[int] = None
    stats_debug: Optional[str] = None
    message: Optional[str] = None
    time_start = datetime.now().isoformat()
    time_end: Optional[str] = None
    previous_available = seen_repo.is_prev_ready()

    pages_cache: Dict[int, List[AssetItem]] = {}
    try:
        lookup_start = time.monotonic()
        active = bool(view and view in _views)
        cache_entry = _page_cache.get(page_size)
        if (not force_validate_pages and cache_entry
                and (active or _is_cache_valid(cache_entry[2], PAGES_CACHE_TTL_SEC))):
            last_page, total_assets, _ = cache_entry
        else:
            recorded_total = seen_repo.get_total_pages_record()
            first_items, total_count = await immich_client.search_assets(page=1, size=page_size)
            pages_cache[1] = [
                asset for item in first_items if (asset := normalize_asset(item)) is not None
            ]
            del first_items
            if total_count is not None and total_count >= 0:
                total_assets = total_count
            reported = max(1, math.ceil(total_assets / page_size)) if total_assets is not None else None
            # Some servers report a per-page count. Never let it silently
            # collapse a previously verified multi-page library.
            ambiguous_total = (not recorded_total or recorded_total == 1) and total_assets == page_size
            if force_validate_pages or ambiguous_total or reported is None or (recorded_total and reported < recorded_total):
                hint = recorded_total or reported
                last_page = await probe_last_page(page_size, pages_cache, hint)
                if reported != last_page:
                    total_assets = None
            else:
                last_page = reported
            recorded_assets_raw = seen_repo.get_meta("total_assets")
            try:
                recorded_assets = int(recorded_assets_raw) if recorded_assets_raw is not None else None
            except Exception:
                recorded_assets = None
            library_changed = (
                (recorded_total is not None and recorded_total != last_page)
                or (
                    total_assets is not None
                    and recorded_assets is not None
                    and recorded_assets != total_assets
                )
            )
            if library_changed:
                _deferred_pages.clear()
                seen_repo.clear_exhausted_pages()
            if recorded_total != last_page:
                seen_repo.set_total_pages_record(last_page)
            if total_assets is not None and recorded_assets != total_assets:
                seen_repo.set_meta("total_assets", str(total_assets))

        # Keep the existing sliding TTL during an active review session.
        _page_cache[page_size] = (last_page, total_assets, time.monotonic())
        lookup_stats = (
            f"page_requests={len(pages_cache)}, "
            f"page_lookup_ms={round((time.monotonic() - lookup_start) * 1000)}"
        )
        remember_view(view)
        filter_start = time.monotonic()
        reuse = bool(view and filter_mode in _views[view])
        excluded_ids = await load_excluded_ids(filter_mode, reuse=reuse)
        if view:
            _views[view].add(filter_mode)
        lookup_stats += f", filter_ms={round((time.monotonic() - filter_start) * 1000)}"
        exhausted_pages = seen_repo.get_exhausted_pages(filter_mode)
        available_pages = set(range(1, last_page + 1)) - exhausted_pages
        total_pages_calculated = last_page

        if not available_pages:
            return RandomResponse(
                assets=[],
                used_seen_fallback=False,
                message="已结束所有图片筛选。",
                total_returned=0,
                requested=count,
                seen_count=seen_repo.get_counter("seen_count"),
                deleted_total=seen_repo.get_counter("deleted_count"),
                favorited_total=seen_repo.get_counter("favorited_count"),
                pages_used=None,
                total_pages_considered=last_page,
                total_assets=total_assets,
                stats_debug=f"scanned_pages=0, {lookup_stats}",
                previous_available=previous_available,
                is_previous=False,
                round_count=count,
                round_filter=filter_mode,
            )

        # Preserve the original two-stage random behavior: choose a page
        # uniformly first, then choose random assets within that page. Other
        # pages are visited in random order only when the first page cannot
        # fill the requested count after filtering.
        # A deletion shifts page boundaries. Recheck previously empty pages
        # only after fresh candidates, always before falling back to seen items.
        deferred = available_pages & _deferred_pages.get(filter_mode, set())
        page_order = random_page_order(available_pages - deferred)
        if deferred:
            page_order.extend(random_page_order(deferred))

        selected: List[AssetItem] = []
        selected_ids: Set[str] = set()
        fallback_reservoir: List[AssetItem] = []
        fallback_reservoir_ids: Set[str] = set()
        fallback_seen = 0
        pending_exhausted: Dict[int, Set[str]] = {}
        newly_exhausted: Set[int] = set()

        def consider_fallback(asset: AssetItem) -> None:
            nonlocal fallback_seen
            if (
                asset.id not in excluded_ids
                or asset.id in omit_ids
                or asset.id in selected_ids
                or asset.id in fallback_reservoir_ids
            ):
                return
            fallback_seen += 1
            if len(fallback_reservoir) < count:
                fallback_reservoir.append(asset)
                fallback_reservoir_ids.add(asset.id)
                return
            replacement = random.randrange(fallback_seen)
            if replacement < count:
                fallback_reservoir_ids.discard(fallback_reservoir[replacement].id)
                fallback_reservoir[replacement] = asset
                fallback_reservoir_ids.add(asset.id)

        for page in page_order:
            pages_used.append(page)
            if page in deferred:
                _deferred_pages.get(filter_mode, set()).discard(page)
            # The randomized page order visits each page only once.
            parsed = pages_cache.pop(page, None)
            if parsed is None:
                items, _ = await immich_client.search_assets(page=page, size=page_size)
                parsed = [asset for item in items if (asset := normalize_asset(item)) is not None]
                del items

            page_assets = list({asset.id: asset for asset in parsed}.values())
            if not page_assets:
                newly_exhausted.add(page)
                continue

            for asset in page_assets:
                consider_fallback(asset)

            eligible = [
                asset
                for asset in page_assets
                if asset.id not in excluded_ids and asset.id not in selected_ids
                and asset.id not in omit_ids
            ]
            if not eligible:
                if filter_mode != "all":
                    newly_exhausted.add(page)
                continue

            remaining = count - len(selected)
            chosen = random.sample(eligible, min(remaining, len(eligible)))
            selected.extend(chosen)
            selected_ids.update(asset.id for asset in chosen)
            if filter_mode != "all" and len(eligible) <= remaining:
                pending_exhausted[page] = {asset.id for asset in eligible}
            if len(selected) >= count:
                break

        used_seen_fallback = False
        if len(selected) < count and fallback_reservoir:
            remaining = count - len(selected)
            extras = random.sample(
                fallback_reservoir, min(remaining, len(fallback_reservoir))
            )
            selected.extend(extras)
            selected_ids.update(asset.id for asset in extras)
            used_seen_fallback = bool(extras)

        to_mark_seen = [
            asset.id
            for asset in selected
            if filter_mode == "all" or asset.id not in excluded_ids
        ]
        successful_seen_ids: Set[str] = set()
        if to_mark_seen:
            try:
                seen_album_id = await get_album_id_cached(
                    SEEN_ALBUM_NAME, create_if_missing=True
                )
                if not seen_album_id:
                    raise RuntimeError("预筛记录相册不可用")
                failed_seen, added_seen = await immich_client.add_assets_to_album(
                    seen_album_id, to_mark_seen
                )
                failed_seen_ids = set(failed_seen)
                successful_seen_ids = set(to_mark_seen) - failed_seen_ids
                if added_seen:
                    seen_repo.incr_counter("seen_count", len(set(added_seen)))
                if successful_seen_ids:
                    cache_add_album_assets(
                        SEEN_ALBUM_NAME, list(successful_seen_ids)
                    )
                if failed_seen_ids:
                    message = f"{len(failed_seen_ids)} 张图片未能写入预筛记录。"
            except Exception as exc:
                message = f"图片已返回，但预筛记录写入失败：{exc}"

        for page, required_ids in pending_exhausted.items():
            if required_ids.issubset(successful_seen_ids):
                newly_exhausted.add(page)

        seen_repo.mark_pages_exhausted(newly_exhausted, filter_mode)
        if used_seen_fallback:
            message = message or "已扫描全部候选页，未见图片不足，补充了部分已见图片。"
        elif len(selected) < count and selected:
            message = message or "符合当前过滤条件的图片不足，已返回全部可用图片。"

        stats_debug = f"scanned_pages={len(pages_used)}, {lookup_stats}"

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"从 Immich 获取资源失败: {exc}")

    if not selected:
        return RandomResponse(
            assets=[],
            used_seen_fallback=False,
            message="已结束所有图片筛选。",
            total_returned=0,
            requested=count,
            seen_count=seen_repo.get_counter("seen_count"),
            deleted_total=seen_repo.get_counter("deleted_count"),
            favorited_total=seen_repo.get_counter("favorited_count"),
            pages_used=list(dict.fromkeys(pages_used))[:100] or None,
            total_pages_considered=total_pages_calculated,
            total_assets=total_assets,
            stats_debug=stats_debug,
            previous_available=previous_available,
            is_previous=False,
            round_count=count,
            round_filter=filter_mode,
        )

    pages_used_dedup = list(dict.fromkeys(pages_used))[:100] if pages_used else None
    time_end = datetime.now().isoformat()

    return RandomResponse(
        assets=selected,
        used_seen_fallback=used_seen_fallback,
        message=message,
        total_returned=len(selected),
        requested=count,
        seen_count=seen_repo.get_counter("seen_count"),
        deleted_total=seen_repo.get_counter("deleted_count"),
        favorited_total=seen_repo.get_counter("favorited_count"),
        time_start=time_start,
        time_end=time_end,
        pages_used=pages_used_dedup,
        total_pages_considered=total_pages_calculated,
        total_assets=total_assets,
        stats_debug=stats_debug,
        previous_available=previous_available,
        is_previous=False,
        round_count=count,
        round_filter=filter_mode,
    )


@app.on_event("startup")
async def start_index():
    if IMMICH_BASE_URL and IMMICH_API_KEY:
        _workers.extend(asyncio.create_task(reconcile_album(name)) for name in _slots)


@app.on_event("shutdown")
async def shutdown_event() -> None:
    if _tail_task and not _tail_task.done():
        _tail_task.cancel()
        await asyncio.gather(_tail_task, return_exceptions=True)
    await wait_for_actions()
    for task in _workers:
        task.cancel()
    await asyncio.gather(*_workers, return_exceptions=True)
    _workers.clear()
    await immich_client.close()


@app.get("/", response_class=HTMLResponse)
async def index(request: Request) -> HTMLResponse:
    count, filter_mode, theme = load_ui_settings()
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "app_version": app.version,
            "saved_pages": seen_repo.get_total_pages_record(),
            "grid_count": count,
            "max_grid_count": MAX_GRID_COUNT,
            "filter_mode": filter_mode,
            "theme": theme,
            "debug_mode": DEBUG_MODE,
            "immich_base_url": IMMICH_BASE_URL,
            "api_key_configured": bool(IMMICH_API_KEY),
            "db_path": DB_PATH,
            "search_max_pages": SEARCH_MAX_PAGES,
        },
    )


@app.get("/api/random", response_model=RandomResponse)
@serialized_operation
async def api_random(
    count: int = Query(None),
    filter_mode: str = Query(DEFAULT_FILTER_MODE),
    view: Optional[str] = None,
) -> RandomResponse:
    default_count, _, current_theme = load_ui_settings()
    target = count or default_count
    validate_count(target)
    seen_repo.set_ui_settings(target, filter_mode, current_theme)
    for event in _activity.values():
        event.set()
    if seen_repo.is_current_ready():
        snapshot = seen_repo.get_current_round()
        if snapshot:
            snap_count = snapshot_count(snapshot, target)
            snap_filter = snapshot.get("filter_mode") or filter_mode
            snap_assets_raw = snapshot.get("assets") or []
            snap_assets = snapshot_assets_to_items(snap_assets_raw)
            if PAGE_SIZE not in _page_cache:
                recorded_total = seen_repo.get_total_pages_record()
                if recorded_total:
                    _page_cache[PAGE_SIZE] = (recorded_total, None, time.monotonic())
            if view and view not in _views and PAGE_SIZE in _page_cache:
                remember_view(view)
                schedule_tail_check(_page_cache[PAGE_SIZE][0])
            elif not view:
                seen_repo.set_meta("current_restored", "1")
            return RandomResponse(
                assets=snap_assets,
                used_seen_fallback=False,
                message="已恢复当前缓存。",
                total_returned=len(snap_assets),
                requested=snap_count,
                seen_count=seen_repo.get_counter("seen_count"),
                deleted_total=seen_repo.get_counter("deleted_count"),
                favorited_total=seen_repo.get_counter("favorited_count"),
                pages_used=None,
                total_pages_considered=_page_cache[PAGE_SIZE][0] if PAGE_SIZE in _page_cache else None,
                total_assets=None,
                stats_debug=None,
                previous_available=seen_repo.is_prev_ready(),
                is_previous=False,
                round_count=snap_count,
                round_filter=snap_filter,
            )
        seen_repo.clear_current_round()
    result = await fetch_random_assets(target, filter_mode, view=view)
    store_current_round_from_items(target, filter_mode, result.assets)
    seen_repo.set_meta("current_restored", "0")
    return result


@app.post("/api/refresh", response_model=RandomResponse)
@serialized_operation
async def api_refresh(
    count: int = Query(None),
    filter_mode: str = Query(DEFAULT_FILTER_MODE),
    view: Optional[str] = None,
) -> RandomResponse:
    default_count, _, current_theme = load_ui_settings()
    target = count or default_count
    validate_count(target)
    seen_repo.set_ui_settings(target, filter_mode, current_theme)

    snapshot = seen_repo.get_current_round() if seen_repo.is_current_ready() else None
    snapshot_filter = (snapshot or {}).get("filter_mode") or filter_mode
    if snapshot and snapshot_filter != "all":
        ids = [item.get("id") for item in (snapshot.get("assets") or []) if item.get("id")]
        if ids:
            try:
                album_id = await get_album_id_cached(SEEN_ALBUM_NAME, create_if_missing=False)
                if album_id:
                    failed_ids = await immich_client.remove_assets_from_album(album_id, ids)
                    removed_ids = [x for x in ids if x not in (failed_ids or [])]
                    if removed_ids:
                        adjust_counter("seen_count", -len(removed_ids))
                        cache_remove_album_assets(SEEN_ALBUM_NAME, removed_ids)
            except Exception:
                pass

    seen_repo.clear_current_round()
    seen_repo.clear_prev_round()
    seen_repo.clear_forward_round()
    seen_repo.set_meta("current_restored", "0")

    result = await fetch_random_assets(target, filter_mode, view=view)
    store_current_round_from_items(target, filter_mode, result.assets)
    seen_repo.set_meta("current_restored", "0")
    return result


@app.post("/api/ui-settings")
async def api_ui_settings(payload: UISettingsRequest) -> dict:
    count = int(payload.count)
    filter_mode = payload.filter_mode or DEFAULT_FILTER_MODE
    theme = (payload.theme or DEFAULT_THEME).strip()
    validate_count(count)
    if filter_mode not in {"all", "exclude-prescreen", "exclude-albums"}:
        raise HTTPException(status_code=400, detail="filter_mode æ æ")
    if theme not in THEME_OPTIONS:
        raise HTTPException(status_code=400, detail="theme æ æ")
    seen_repo.set_ui_settings(count, filter_mode, theme)
    return {"success": True}


@app.post("/api/remember-forward")
@serialized_operation
async def api_remember_forward(payload: RoundSnapshotRequest) -> dict:
    count = int(payload.count)
    filter_mode = payload.filter_mode or DEFAULT_FILTER_MODE
    validate_count(count)
    if filter_mode not in {"all", "exclude-prescreen", "exclude-albums"}:
        raise HTTPException(status_code=400, detail="filter_mode æ æ")
    payload_dict = build_round_snapshot(count, filter_mode, payload.assets)
    seen_repo.set_forward_round(payload_dict, state=1)
    return {"success": True}

@app.post("/api/remember-round")
@serialized_operation
async def api_remember_round(payload: RoundSnapshotRequest) -> dict:
    count = int(payload.count)
    filter_mode = payload.filter_mode or DEFAULT_FILTER_MODE
    validate_count(count)
    if filter_mode not in {"all", "exclude-prescreen", "exclude-albums"}:
        raise HTTPException(status_code=400, detail="filter_mode æ æ")
    store_prev_round(count, filter_mode, payload.assets, True)
    return {"success": True}


@app.post("/api/delete", response_model=DeleteResponse)
@serialized_operation
async def api_delete(payload: DeleteRequest) -> DeleteResponse:
    if not payload.ids:
        return DeleteResponse(success=True, deleted=0, failed=[], detail="空列表，无需删除")
    try:
        result = await immich_client.delete_assets(payload.ids)
        failed_ids = (result.get("failedIds") or []) if isinstance(result, dict) else []
        removed = [i for i in payload.ids if i not in failed_ids]
        if removed:
            for name in _slots:
                cache_remove_album_assets(name, removed)
            _page_cache.clear()
            seen_repo.clear_exhausted_pages()
        return DeleteResponse(success=not failed_ids, deleted=len(removed), failed=failed_ids,
                              detail="部分删除失败" if failed_ids else None)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/next", response_model=NextResponse)
@serialized_operation
async def api_next(payload: NextRequest, view: Optional[str] = None) -> NextResponse:
    default_count, _, current_theme = load_ui_settings()
    count = payload.count or default_count
    filter_mode = payload.filter_mode or DEFAULT_FILTER_MODE
    validate_count(count)
    seen_repo.set_ui_settings(count, filter_mode, current_theme)

    forward_state = seen_repo.get_forward_state()
    if forward_state == 1:
        snapshot = seen_repo.get_forward_round()
        seen_repo.set_forward_state(2)
        if snapshot:
            snap_count = snapshot_count(snapshot, count)
            snap_filter = snapshot.get("filter_mode") or filter_mode
            snap_assets_raw = snapshot.get("assets") or []
            snap_assets = snapshot_assets_to_items(snap_assets_raw)
            if snap_assets:
                store_current_round_from_items(snap_count, snap_filter, snap_assets)
            return NextResponse(
                assets=snap_assets,
                used_seen_fallback=False,
                message="已返回到上一轮的下一页。",
                total_returned=len(snap_assets),
                requested=snap_count,
                seen_count=seen_repo.get_counter("seen_count"),
                deleted_total=seen_repo.get_counter("deleted_count"),
                favorited_total=seen_repo.get_counter("favorited_count"),
                pages_used=None,
                total_pages_considered=None,
                total_assets=None,
                stats_debug=None,
                previous_available=False,
                is_previous=False,
                round_count=snap_count,
                round_filter=snap_filter,
                deleted=0,
                album_added=0,
                failed_delete=[],
                failed_album=[],
                album_error=None,
            )
        # if snapshot missing, fall through to normal behavior
    elif forward_state == 2:
        seen_repo.clear_forward_round()
        forward_state = 0

    snapshot_count_val = payload.current_count or count
    snapshot_filter = payload.current_filter or filter_mode
    if payload.current_assets and forward_state == 0:
        store_prev_round(
            snapshot_count_val, snapshot_filter, payload.current_assets, True
        )

    async def execute_album_action() -> Tuple[int, List[str], Optional[str], List[str]]:
        if not payload.album_ids:
            return 0, [], None, []
        try:
            album_id = await get_album_id_cached(
                FAV_ALBUM_NAME, create_if_missing=True
            )
            if not album_id:
                return 0, list(payload.album_ids), "相册不可用", []
            failed, added = await immich_client.add_assets_to_album(
                album_id, payload.album_ids
            )
            failed_set = set(failed)
            successful = [
                asset_id for asset_id in payload.album_ids if asset_id not in failed_set
            ]
            return len(set(added)), list(failed), None, successful
        except Exception as exc:
            return 0, list(payload.album_ids), str(exc), []

    async def execute_delete_action() -> Tuple[int, List[str], Optional[str]]:
        if not payload.delete_ids:
            return 0, [], None
        try:
            result = await immich_client.delete_assets(payload.delete_ids)
            failed = []
            if isinstance(result, dict) and "failedIds" in result:
                failed = [str(item) for item in (result.get("failedIds") or [])]
            failed_set = set(failed)
            deleted = sum(1 for asset_id in payload.delete_ids if asset_id not in failed_set)
            return deleted, failed, None
        except Exception as exc:
            return 0, list(payload.delete_ids), str(exc)

    force_validate = not view and seen_repo.get_meta("current_restored") == "1"
    if force_validate:
        seen_repo.set_meta("current_restored", "0")
    random_result = await fetch_random_assets(
        count, filter_mode, force_validate_pages=force_validate, view=view,
        omit_ids=set(payload.delete_ids) | set(payload.album_ids),
    )
    store_current_round_from_items(count, filter_mode, random_result.assets)

    job_id = None
    if payload.album_ids or payload.delete_ids:
        # Sample first so writes cannot hold up this round's image requests.
        # Keep task references until completion, including when the browser closes.
        job_id = uuid4().hex
        job = {"done": False, "ids": list(set(payload.delete_ids + payload.album_ids))}
        _action_jobs[job_id] = job
        # Completed results are retained for polling, with bounded memory usage.
        for old_id in list(_action_jobs):
            if len(_action_jobs) <= 100:
                break
            if _action_jobs[old_id]["done"]:
                del _action_jobs[old_id]

        async def run_actions():
            try:
                album_result, delete_result = await asyncio.gather(
                    execute_album_action(), execute_delete_action()
                )
                added, failed_album, album_error, successful_ids = album_result
                deleted, failed_delete, delete_error = delete_result
                if added:
                    seen_repo.incr_counter("favorited_count", added)
                if successful_ids:
                    cache_add_album_assets(FAV_ALBUM_NAME, successful_ids)
                if deleted:
                    seen_repo.incr_counter("deleted_count", deleted)
                    removed = [i for i in payload.delete_ids if i not in failed_delete]
                    for name in _slots:
                        cache_remove_album_assets(name, removed)
                    # Page boundaries may shift. Retain hints, not hard exclusions.
                    for mode in ("exclude-prescreen", "exclude-albums"):
                        _deferred_pages.setdefault(mode, set()).update(
                            seen_repo.get_exhausted_pages(mode)
                        )
                    seen_repo.clear_exhausted_pages()
                job.update(
                    deleted=deleted, album_added=added,
                    failed_delete=failed_delete, failed_album=failed_album,
                    error=album_error or delete_error,
                )
            except Exception as exc:
                job.update(error=str(exc), failed_delete=payload.delete_ids,
                           failed_album=payload.album_ids)
            finally:
                job["done"] = True

        task = asyncio.create_task(run_actions())
        _action_tasks.add(task)
        task.add_done_callback(_action_tasks.discard)

    return NextResponse(
        **random_result.dict(),
        action_job_id=job_id,
    )


@app.get("/api/action-jobs/{job_id}")
async def action_job_status(job_id: str) -> dict:
    job = _action_jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="后台任务记录已失效，请检查调试日志")
    return {key: value for key, value in job.items() if key != "ids"}


@app.get("/api/previous", response_model=RandomResponse)
@serialized_operation
async def api_previous() -> RandomResponse:
    # Finish the original mutation before trying to undo it.
    await wait_for_actions()
    if not seen_repo.is_prev_ready():
        raise HTTPException(status_code=404, detail="暂无上一轮记录")
    snapshot = seen_repo.get_prev_round()
    if not snapshot:
        seen_repo.set_prev_ready(False)
        raise HTTPException(status_code=404, detail="暂无上一轮记录")
    count = snapshot_count(snapshot, DEFAULT_GRID_COUNT)
    filter_mode = snapshot.get("filter_mode") or DEFAULT_FILTER_MODE
    raw_assets = snapshot.get("assets") or []
    assets: List[AssetItem] = []
    restore_ids: List[str] = []
    album_ids: List[str] = []
    for item in raw_assets:
        try:
            parsed = RoundAsset(**item)
        except Exception:
            continue
        if parsed.mark == "delete":
            restore_ids.append(parsed.id)
        if parsed.mark == "album":
            album_ids.append(parsed.id)

    if restore_ids:
        try:
            restored_count, failed_ids = await immich_client.restore_assets(restore_ids)
            if restored_count:
                adjust_counter("deleted_count", -restored_count)
                cache_add_album_assets(SEEN_ALBUM_NAME, [i for i in restore_ids if i not in (failed_ids or [])])
                _deferred_pages.clear()
                seen_repo.clear_exhausted_pages()
        except Exception:
            pass

    if album_ids:
        try:
            album_id = await immich_client.find_album_by_name(FAV_ALBUM_NAME)
            if album_id:
                failed_ids = await immich_client.remove_assets_from_album(
                    album_id, album_ids
                )
                removed_ids = [x for x in album_ids if x not in (failed_ids or [])]
                removed_count = len(removed_ids)
                if removed_count:
                    adjust_counter("favorited_count", -removed_count)
                    cache_remove_album_assets(FAV_ALBUM_NAME, removed_ids)
        except Exception:
            pass

    assets = snapshot_assets_to_items(raw_assets)
    if assets:
        store_current_round_from_items(count, filter_mode, assets)
    seen_repo.set_prev_ready(False)
    return RandomResponse(
        assets=assets,
        used_seen_fallback=False,
        message=None,
        total_returned=len(assets),
        requested=count,
        seen_count=seen_repo.get_counter("seen_count"),
        deleted_total=seen_repo.get_counter("deleted_count"),
        favorited_total=seen_repo.get_counter("favorited_count"),
        pages_used=None,
        total_pages_considered=None,
        total_assets=None,
        stats_debug=None,
        previous_available=False,
        is_previous=True,
        round_count=count,
        round_filter=filter_mode,
    )


@app.post("/api/reset-seen")
@serialized_operation
async def api_reset_seen() -> dict:
    await wait_for_actions()
    # Delete seen album (do not delete assets) and reset local counters
    try:
        await immich_client.delete_album_by_name(SEEN_ALBUM_NAME)
    except Exception as exc:
        raise HTTPException(502, "重置已看相册失败") from exc
    clear_album_cache(SEEN_ALBUM_NAME)
    seen_repo.clear_current_round()
    seen_repo.clear_prev_round()
    seen_repo.clear_forward_round()
    _page_cache.clear()
    if _tail_task:
        _tail_task.cancel()
    _views.clear()
    _deferred_pages.clear()
    global _all_album_asset_cache
    _all_album_asset_cache = None
    seen_repo.reset_tracking()
    seen_repo.set_prev_ready(False)
    if hasattr(fetch_random_assets, "_last_page_cache"):
        setattr(fetch_random_assets, "_last_page_cache", None)
    return {"success": True}


@app.get("/thumb/{asset_id}")
async def thumb(asset_id: str):
    try:
        resp = await immich_client.stream_thumbnail(asset_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return MediaStream(resp)


class MediaStream(StreamingResponse):
    """Release the upstream stream even when the player disconnects early."""

    def __init__(self, upstream: httpx.Response):
        self.upstream = upstream
        headers = {
            name: upstream.headers[name]
            for name in ("content-type", "content-length", "content-range", "accept-ranges",
                         "content-encoding", "etag", "last-modified")
            if name in upstream.headers
        }
        super().__init__(upstream.aiter_raw(), status_code=upstream.status_code, headers=headers)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.upstream.aclose()


@app.get("/video/{asset_id}")
async def video(asset_id: str, request: Request):
    headers = {key: request.headers[key] for key in ("range", "if-range") if key in request.headers}
    try:
        resp = await immich_client.stream_video(asset_id, headers=headers)
    except httpx.RequestError as exc:
        raise HTTPException(status_code=502, detail="视频服务不可用") from exc
    return MediaStream(resp)


@app.get("/media/{asset_id}")
async def media(asset_id: str, request: Request):
    """Use the original animated GIF, falling back to its still preview."""
    try:
        headers = {"Range": request.headers["range"]} if "range" in request.headers else {}
        resp = await immich_client.stream_original(asset_id, headers=headers)
    except (httpx.RequestError, RuntimeError):
        return await thumb(asset_id)
    return MediaStream(resp)


@app.get("/api/debug/status", response_model=DebugStatus)
async def debug_status() -> DebugStatus:
    count, _, theme = load_ui_settings()
    if not IMMICH_BASE_URL:
        return DebugStatus(
            immich_base_url="(未配置)",
            api_key_configured=bool(IMMICH_API_KEY),
            grid_count=count,
            db_path=DB_PATH,
            ok=False,
            http_status=None,
            error="IMMICH_BASE_URL 未配置",
        )
    ok, status, error = await immich_client.get_server_info()
    return DebugStatus(
        immich_base_url=IMMICH_BASE_URL or "(未配置)",
        api_key_configured=bool(IMMICH_API_KEY),
        grid_count=count,
        db_path=DB_PATH,
        ok=ok,
        http_status=status,
        error=error,
    )


@app.get("/api/debug/logs", response_model=DebugLogResponse)
async def debug_logs() -> DebugLogResponse:
    logs = [
        DebugLogEntry(
            timestamp=log.timestamp,
            method=log.method,
            path=log.path,
            status=log.status,
            error=log.error,
            correlation_id=log.correlation_id,
            raw_error=log.raw_error,
        )
        for log in list(immich_client.logs)[::-1]
    ]
    return DebugLogResponse(logs=logs)


@app.get("/api/debug/db", response_model=DebugDBInfo)
async def debug_db() -> DebugDBInfo:
    err: Optional[str] = None
    try:
        path = ACTIVE_DB_PATH
        exists_active = os.path.exists(path)
        size = os.path.getsize(path) if exists_active else None
        mtime = (
            datetime.fromtimestamp(os.path.getmtime(path)).isoformat()
            if exists_active
            else None
        )
    except Exception as exc:
        exists_active = False
        size = None
        mtime = None
        err = str(exc)
    config_exists = os.path.exists(DB_PATH)
    return DebugDBInfo(
        db_path=DB_PATH,
        active_db_path=ACTIVE_DB_PATH,
        exists_active=exists_active,
        exists_config=config_exists,
        size_bytes=size,
        mtime=mtime,
        error=err,
    )


@app.post("/api/debug/fix-db")
async def debug_fix_db() -> dict:
    """
    Try to create/touch DB file and init schema.
    """
    try:
        Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
        Path(DB_PATH).touch(exist_ok=True)
        _repo = SeenRepository(DB_PATH)
        _repo.get_counter("seen_count")
        return {"success": True, "db_path": DB_PATH}
    except Exception as exc:
        return JSONResponse(
            status_code=500,
            content={"success": False, "error": str(exc), "db_path": DB_PATH},
        )
