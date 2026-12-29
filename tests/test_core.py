import asyncio
import os
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx


_IMPORT_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("DB_PATH", str(Path(_IMPORT_TMP.name) / "import.db"))
os.environ.setdefault("IMMICH_BASE_URL", "http://immich.test")
os.environ.setdefault("IMMICH_API_KEY", "test-key")

from app import main
from app.immich_client import ImmichClient
from app.models import SeenRepository


def asset(asset_id: str) -> dict:
    return {
        "id": asset_id,
        "originalFileName": f"{asset_id}.jpg",
        "originalMimeType": "image/jpeg",
        "type": "IMAGE",
    }


class FakeImmichClient:
    def __init__(self, pages: dict[int, list[dict]], total: int | None) -> None:
        self.pages = pages
        self.total = total
        self.search_calls: list[int] = []
        self.seen_additions: list[str] = []

    async def search_assets(self, page: int = 1, size: int = 200):
        self.search_calls.append(page)
        return list(self.pages.get(page, [])), self.total

    async def add_assets_to_album(self, album_id: str, ids: list[str]):
        self.seen_additions.extend(ids)
        return [], list(ids)


class RepositoryTests(unittest.TestCase):
    def test_exhaustion_is_isolated_by_filter_and_counter_is_clamped(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = SeenRepository(str(Path(tmp) / "state.db"))
            repo.mark_page_exhausted(7, "exclude-prescreen")

            self.assertEqual(repo.get_exhausted_pages("exclude-prescreen"), {7})
            self.assertEqual(repo.get_exhausted_pages("exclude-albums"), set())
            self.assertEqual(repo.incr_counter("seen_count", 5), 5)
            self.assertEqual(repo.incr_counter("seen_count", -9), 0)


class SamplingTests(unittest.IsolatedAsyncioTestCase):
    async def test_count_larger_than_page_size_is_filled_across_pages(self):
        fake = FakeImmichClient(
            {
                1: [asset("a1"), asset("a2")],
                2: [asset("b1"), asset("b2")],
            },
            total=4,
        )
        with tempfile.TemporaryDirectory() as tmp:
            repo = SeenRepository(str(Path(tmp) / "state.db"))
            main._page_cache.clear()
            with (
                patch.object(main, "PAGE_SIZE", 2),
                patch.object(main, "seen_repo", repo),
                patch.object(main, "immich_client", fake),
                patch.object(
                    main,
                    "get_album_id_cached",
                    AsyncMock(return_value="seen-album"),
                ),
            ):
                result = await main.fetch_random_assets(3, "all")

        self.assertEqual(result.total_returned, 3)
        self.assertEqual(len({item.id for item in result.assets}), 3)
        self.assertGreaterEqual(len(set(fake.search_calls)), 2)
        self.assertFalse(result.used_seen_fallback)

    async def test_excluded_page_does_not_trigger_early_seen_fallback(self):
        fake = FakeImmichClient(
            {
                1: [asset("seen-1"), asset("seen-2")],
                2: [asset("new-1"), asset("new-2")],
            },
            total=4,
        )
        with tempfile.TemporaryDirectory() as tmp:
            repo = SeenRepository(str(Path(tmp) / "state.db"))
            main._page_cache.clear()
            with (
                patch.object(main, "PAGE_SIZE", 2),
                patch.object(main, "seen_repo", repo),
                patch.object(main, "immich_client", fake),
                patch.object(
                    main,
                    "load_excluded_ids",
                    AsyncMock(return_value={"seen-1", "seen-2"}),
                ),
                patch.object(main, "random_page_order", return_value=[1, 2]),
                patch.object(
                    main,
                    "get_album_id_cached",
                    AsyncMock(return_value="seen-album"),
                ),
            ):
                result = await main.fetch_random_assets(2, "exclude-prescreen")

        self.assertEqual({item.id for item in result.assets}, {"new-1", "new-2"})
        self.assertFalse(result.used_seen_fallback)

    async def test_page_probe_can_detect_more_than_1024_pages(self):
        fake = FakeImmichClient(
            {page: [asset(f"asset-{page}")] for page in range(1, 1101)},
            total=None,
        )
        with tempfile.TemporaryDirectory() as tmp:
            repo = SeenRepository(str(Path(tmp) / "state.db"))
            main._page_cache.clear()
            with (
                patch.object(main, "PAGE_SIZE", 1),
                patch.object(main, "seen_repo", repo),
                patch.object(main, "immich_client", fake),
                patch.object(
                    main,
                    "get_album_id_cached",
                    AsyncMock(return_value="seen-album"),
                ),
            ):
                result = await main.fetch_random_assets(1, "all")

        self.assertEqual(result.total_pages_considered, 1100)
        self.assertEqual(result.total_returned, 1)

    async def test_tail_probe_uses_previous_boundary_in_both_directions(self):
        for actual in (494, 493, 495, 1, 301, 1100):
            with self.subTest(actual=actual):
                fake = FakeImmichClient(
                    {n: [asset(str(n))] for n in range(1, actual + 1)}, total=None
                )
                pages = {1: [main.normalize_asset(asset("1"))]}
                with patch.object(main, "immich_client", fake):
                    result = await main.probe_last_page(1, pages, 494)
                self.assertEqual(result, actual)
                self.assertEqual(len(fake.search_calls), len(set(fake.search_calls)))
                if actual == 494:
                    self.assertEqual(fake.search_calls, [494, 495])
                elif abs(actual - 494) == 1:
                    self.assertLessEqual(len(fake.search_calls), 4)

    async def test_tail_probe_rejects_repeated_first_page_and_respects_limit(self):
        pages = {1: [main.normalize_asset(asset("1"))]}
        fake = FakeImmichClient({2: [asset("2")], 3: [asset("1")]}, total=None)
        with patch.object(main, "immich_client", fake), patch.object(main, "PAGE_PROBE_LIMIT", 3):
            with self.assertRaisesRegex(RuntimeError, "重复第一页"):
                await main.probe_last_page(1, pages, 3)
            fake.pages[3] = [asset("3")]
            with self.assertRaisesRegex(RuntimeError, "安全上限"):
                await main.probe_last_page(1, pages, 2)
        self.assertLessEqual(max(fake.search_calls), 3)

    async def test_cold_window_is_not_a_cap(self):
        for last in (714, 2048, 2049):
            with self.subTest(last=last):
                fake = FakeImmichClient({n: [asset(str(n))] for n in range(1, last + 1)}, None)
                with patch.object(main, "immich_client", fake):
                    pages = {1: [main.normalize_asset(asset("1"))]}
                    self.assertEqual(await main.probe_last_page(1, pages, None), last)
                self.assertLessEqual(len(fake.search_calls), 12)

    async def test_shifted_pages_are_rechecked_before_seen_fallback(self):
        fake = FakeImmichClient({1: [asset("seen")], 2: [asset("fresh")]}, 2)
        with tempfile.TemporaryDirectory() as tmp:
            repo = SeenRepository(str(Path(tmp) / "state.db"))
            with (
                patch.object(main, "PAGE_SIZE", 1),
                patch.object(main, "seen_repo", repo),
                patch.object(main, "immich_client", fake),
                patch.object(main, "_page_cache", {}),
                patch.object(main, "_deferred_pages", {"exclude-prescreen": {2}}),
                patch.object(main, "load_excluded_ids", AsyncMock(return_value={"seen"})),
                patch.object(main, "get_album_id_cached", AsyncMock(return_value="album")),
            ):
                result = await main.fetch_random_assets(1, "exclude-prescreen")
                self.assertEqual(result.pages_used, [1, 2])
                self.assertEqual(result.assets[0].id, "fresh")
                self.assertFalse(result.used_seen_fallback)
                self.assertEqual(repo.get_exhausted_pages("exclude-prescreen"), {1, 2})

    async def test_document_reuses_tail_and_filters_after_idle(self):
        for last in (714, 2048):
            with self.subTest(last=last), tempfile.TemporaryDirectory() as tmp:
                repo = SeenRepository(str(Path(tmp) / "state.db"))
                repo.set_total_pages_record(last)
                fake = FakeImmichClient({2: [asset("one"), asset("two")]}, total=None)
                fake.list_album_asset_ids = AsyncMock(return_value=[])
                with (
                    patch.object(main, "immich_client", fake),
                    patch.object(main, "seen_repo", repo),
                    patch.object(main, "_views", main.OrderedDict()),
                    patch.object(main, "_page_cache", {200: (last, None, -10000)}),
                    patch.object(main, "_album_asset_cache", {}),
                    patch.object(main, "_all_album_asset_cache", None),
                    patch.object(main, "get_album_id_cached", AsyncMock(return_value="album")),
                    patch.object(main, "random_page_order", return_value=[2]),
                ):
                    main.remember_view("a")
                    first = await main.fetch_random_assets(1, "exclude-prescreen", view="a")
                    self.assertEqual(fake.list_album_asset_ids.await_count, 2)
                    with patch.object(main, "_is_cache_valid", return_value=False):
                        result = await main.fetch_random_assets(1, "exclude-prescreen", view="a")
                    self.assertEqual(result.total_pages_considered, last)
                    self.assertIn("page_requests=0,", result.stats_debug)
                    self.assertEqual(fake.search_calls, [2, 2])
                    self.assertEqual(fake.list_album_asset_ids.await_count, 2)
                    self.assertNotEqual(first.assets[0].id, result.assets[0].id)

    async def test_reload_starts_one_nonblocking_tail_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = SeenRepository(str(Path(tmp) / "state.db"))
            repo.set_total_pages_record(714)
            gate = asyncio.Event()
            async def verify(hint):
                await gate.wait()
                return hint + 1
            with (
                patch.object(main, "seen_repo", repo),
                patch.object(main, "_views", main.OrderedDict()),
                patch.object(main, "_page_cache", {}),
                patch.object(main, "_tail_task", None),
                patch.object(main, "check_tail", AsyncMock(side_effect=verify)) as check,
            ):
                main.store_current_round_from_items(1, "all", [main.AssetItem(id="a")])
                restored = await main.api_random(1, "all", view="a")
                self.assertEqual(restored.total_pages_considered, 714)
                await main.api_random(1, "all", view="b")
                gate.set()
                await main._tail_task
                await main.api_random(1, "all", view="a")
                check.assert_awaited_once_with(714)
                self.assertEqual(repo.get_total_pages_record(), 715)

    async def test_sparse_tail_reads_one_asset_per_offset(self):
        for last in (714, 2048):
            client = AsyncMock()
            async def search(page, size):
                self.assertEqual(size, 1)
                return ([asset(str(page))] if page <= last * 200 else []), None
            client.search_assets.side_effect = search
            with patch.object(main, "immich_client", client):
                self.assertEqual(await main.check_tail(last), last)
            self.assertEqual(client.search_assets.await_count, 3)

    async def test_validated_page_cache_wins_over_incorrect_server_count(self):
        fake = FakeImmichClient(
            {
                1: [asset("a1"), asset("a2")],
                2: [asset("b1"), asset("b2")],
                3: [asset("c1")],
            },
            # Reproduces Immich's per-page `count` being misread as a total.
            total=1,
        )
        with tempfile.TemporaryDirectory() as tmp:
            repo = SeenRepository(str(Path(tmp) / "state.db"))
            main._page_cache.clear()
            with (
                patch.object(main, "PAGE_SIZE", 2),
                patch.object(main, "seen_repo", repo),
                patch.object(main, "immich_client", fake),
                patch.object(
                    main,
                    "get_album_id_cached",
                    AsyncMock(return_value="seen-album"),
                ),
            ):
                first = await main.fetch_random_assets(
                    1, "all", force_validate_pages=True
                )
                second = await main.fetch_random_assets(1, "all")

        self.assertEqual(first.total_pages_considered, 3)
        self.assertEqual(second.total_pages_considered, 3)
        self.assertIn("page_requests=0,", second.stats_debug)

    async def test_recorded_pages_block_second_round_collapse_after_cache_clear(self):
        fake = FakeImmichClient(
            {
                1: [asset("a1"), asset("a2")],
                2: [asset("b1"), asset("b2")],
                3: [asset("c1")],
            },
            total=1,
        )
        with tempfile.TemporaryDirectory() as tmp:
            repo = SeenRepository(str(Path(tmp) / "state.db"))
            repo.set_total_pages_record(3)
            repo.set_meta("total_assets", "5")
            main._page_cache.clear()
            with (
                patch.object(main, "PAGE_SIZE", 2),
                patch.object(main, "seen_repo", repo),
                patch.object(main, "immich_client", fake),
                patch.object(
                    main,
                    "get_album_id_cached",
                    AsyncMock(return_value="seen-album"),
                ),
            ):
                result = await main.fetch_random_assets(1, "all")
                cached_pages, cached_total, _ = main._page_cache[2]

        self.assertEqual(result.total_pages_considered, 3)
        self.assertIsNone(result.total_assets)
        self.assertIn("page_requests=3,", result.stats_debug)
        self.assertEqual(cached_pages, 3)
        self.assertIsNone(cached_total)

    async def test_filter_lookup_failure_is_not_silently_ignored(self):
        fake = FakeImmichClient({1: [asset("a1")]}, total=1)
        with tempfile.TemporaryDirectory() as tmp:
            repo = SeenRepository(str(Path(tmp) / "state.db"))
            main._page_cache.clear()
            with (
                patch.object(main, "seen_repo", repo),
                patch.object(main, "immich_client", fake),
                patch.object(
                    main,
                    "load_excluded_ids",
                    AsyncMock(side_effect=RuntimeError("album unavailable")),
                ),
            ):
                with self.assertRaises(main.HTTPException) as raised:
                    await main.fetch_random_assets(1, "exclude-prescreen")

        self.assertEqual(raised.exception.status_code, 502)
        self.assertIn("album unavailable", raised.exception.detail)

    def test_first_page_is_chosen_uniformly_without_tail_weighting(self):
        random.seed(20260807)
        last_page_first = 0
        trials = 10_000
        for _ in range(trials):
            order = main.random_page_order({1, 2})
            last_page_first += order[0] == 2

        ratio = last_page_first / trials
        self.assertGreater(ratio, 0.48)
        self.assertLess(ratio, 0.52)


class BackgroundActionTests(unittest.IsolatedAsyncioTestCase):
    async def test_pending_images_are_omitted_from_seen_fallback(self):
        fake = FakeImmichClient({1: [asset("pending"), asset("seen")]}, total=2)
        with tempfile.TemporaryDirectory() as tmp:
            repo = SeenRepository(str(Path(tmp) / "state.db"))
            main._page_cache.clear()
            with (
                patch.object(main, "PAGE_SIZE", 2),
                patch.object(main, "seen_repo", repo),
                patch.object(main, "immich_client", fake),
                patch.object(main, "_action_jobs", {"job": {"done": False, "ids": ["pending"]}}),
                patch.object(main, "load_excluded_ids", AsyncMock(return_value={"pending", "seen"})),
            ):
                result = await main.fetch_random_assets(2, "exclude-prescreen")
        self.assertEqual([item.id for item in result.assets], ["seen"])

    async def test_next_returns_before_actions_and_previous_waits_before_undo(self):
        gate = asyncio.Event()

        async def slow_delete(ids):
            await gate.wait()
            return {}

        client = AsyncMock()
        client.delete_assets.side_effect = slow_delete
        client.restore_assets.return_value = (1, [])
        random_result = main.RandomResponse(
            assets=[main.AssetItem(id="next")], total_returned=1,
            requested=1, seen_count=2,
        )
        with tempfile.TemporaryDirectory() as tmp:
            repo = SeenRepository(str(Path(tmp) / "state.db"))
            with (
                patch.object(main, "seen_repo", repo),
                patch.object(main, "immich_client", client),
                patch.object(main, "_action_jobs", {}),
                patch.object(main, "_action_tasks", set()),
                patch.object(main, "fetch_random_assets", AsyncMock(return_value=random_result)) as sample,
            ):
                result = await asyncio.wait_for(main.api_next(main.NextRequest(
                    count=1, filter_mode="all", delete_ids=["old"],
                    current_assets=[main.RoundAsset(id="old", mark="delete")],
                )), timeout=1)
                self.assertEqual(result.assets[0].id, "next")
                self.assertEqual(sample.await_args.kwargs["omit_ids"], {"old"})
                self.assertFalse((await main.action_job_status(result.action_job_id))["done"])
                previous = asyncio.create_task(main.api_previous())
                await asyncio.sleep(0)
                self.assertFalse(previous.done())
                client.restore_assets.assert_not_awaited()
                gate.set()
                restored = await asyncio.wait_for(previous, timeout=1)
                self.assertEqual(restored.assets[0].id, "old")
                client.restore_assets.assert_awaited_once_with(["old"])
                self.assertEqual(repo.get_counter("deleted_count"), 0)
                self.assertTrue((await main.action_job_status(result.action_job_id))["done"])

    async def test_background_failure_remains_visible_in_job_result(self):
        client = AsyncMock()
        client.delete_assets.side_effect = RuntimeError("offline")
        random_result = main.RandomResponse(
            assets=[], total_returned=0, requested=1, seen_count=0,
        )
        with tempfile.TemporaryDirectory() as tmp:
            with (
                patch.object(main, "seen_repo", SeenRepository(str(Path(tmp) / "state.db"))),
                patch.object(main, "immich_client", client),
                patch.object(main, "_action_jobs", {}),
                patch.object(main, "_action_tasks", set()),
                patch.object(main, "fetch_random_assets", AsyncMock(return_value=random_result)),
            ):
                result = await main.api_next(main.NextRequest(count=1, delete_ids=["old"]))
                await main.wait_for_actions()
                job = await main.action_job_status(result.action_job_id)
                self.assertTrue(job["done"])
                self.assertEqual(job["failed_delete"], ["old"])
                self.assertEqual(job["error"], "offline")


class MediaTests(unittest.IsolatedAsyncioTestCase):
    def test_live_photo_preserves_both_ids_through_history(self):
        photo = main.normalize_asset({**asset("still"), "livePhotoVideoId": "clip"})
        photo.mark = "album"
        snapshot = main.build_round_snapshot(1, "all", [photo])
        restored, legacy = main.snapshot_assets_to_items(snapshot["assets"] + [{"id": "old"}])
        self.assertEqual((restored.id, restored.livePhotoVideoId, restored.mark),
                         ("still", "clip", "album"))
        self.assertIsNone(legacy.livePhotoVideoId)

    async def test_player_ranges_and_gif_are_streamed(self):
        def upstream(request):
            self.assertEqual(request.headers["x-api-key"], "test-key")
            if request.url.path == "/api/assets/cover/thumbnail":
                return httpx.Response(200, headers={"Content-Type": "image/jpeg"},
                                      stream=httpx.ByteStream(b"thumbnail"))
            if request.url.path == "/api/assets/animation/original":
                return httpx.Response(200, headers={"Content-Type": "image/gif"},
                                      stream=httpx.ByteStream(b"GIF89a"))
            self.assertEqual(request.url.path, "/api/assets/clip/video/playback")
            if request.headers["range"] == "bytes=99-":
                return httpx.Response(416, headers={"Content-Range": "bytes */6"},
                                      stream=httpx.ByteStream(b""))
            self.assertEqual(request.headers["range"], "bytes=2-4")
            self.assertEqual(request.headers["if-range"], '"clip"')
            return httpx.Response(
                206, stream=httpx.ByteStream(b"cde"),
                headers={"Content-Type": "video/mp4", "Content-Range": "bytes 2-4/6",
                         "Content-Length": "3", "Accept-Ranges": "bytes"},
            )

        client = ImmichClient("http://immich.test", "test-key")
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as mock:
            client._client = mock
            with patch.object(main, "immich_client", client):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=main.app), base_url="http://test"
                ) as browser:
                    video = await browser.get("/video/clip", headers={
                        "Range": "bytes=2-4", "If-Range": '"clip"'
                    })
                    self.assertEqual((video.status_code, video.content), (206, b"cde"))
                    self.assertEqual(video.headers["content-range"], "bytes 2-4/6")
                    self.assertEqual(video.headers["content-type"], "video/mp4")
                    invalid = await browser.get("/video/clip", headers={"Range": "bytes=99-"})
                    self.assertEqual(invalid.status_code, 416)
                    self.assertEqual(invalid.headers["content-range"], "bytes */6")
                    cover = await browser.get("/thumb/cover")
                    self.assertEqual(cover.content, b"thumbnail")
                    self.assertEqual(cover.headers["content-type"], "image/jpeg")
                    gif = await browser.get("/media/animation")
                    self.assertEqual(gif.content, b"GIF89a")


class ClientConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_stream_album_ids_without_loading_metadata(self):
        client = ImmichClient("http://immich.test", "test-key")
        stream = httpx.ByteStream(
            b'{"id":"album","assets":[{"id":"one","exif":{"id":"ignored","text":"'
            + b"x" * 65536
            + b'"}},{"asset":{"id":"two"}},{"id":"three","asset":{"id":"nested"}}]}'
        )
        response = httpx.Response(200, stream=stream, request=httpx.Request("GET", "http://immich.test"))
        client._request = AsyncMock(return_value=response)
        self.assertEqual(await client.list_album_asset_ids("album"), ["one", "two", "three"])
        self.assertTrue(response.is_closed)
        self.assertTrue(client._request.await_args.kwargs["stream"])

    async def test_album_without_embedded_assets_falls_back_to_search(self):
        client = ImmichClient("http://immich.test", "test-key")
        album_response = httpx.Response(
            200,
            json={"id": "album", "albumName": "A", "assetCount": 2},
            request=httpx.Request("GET", "http://immich.test/api/albums/album"),
        )
        search_response = httpx.Response(
            200,
            json={
                "assets": {
                    "items": [asset("one"), asset("two")],
                    "count": 2,
                    "total": 2,
                    "nextPage": None,
                }
            },
            request=httpx.Request("POST", "http://immich.test/api/search/metadata"),
        )
        client._request = AsyncMock(side_effect=[album_response, search_response])

        ids = await client.list_album_asset_ids("album")

        self.assertEqual(ids, ["one", "two"])
        search_call = client._request.await_args_list[1]
        self.assertEqual(search_call.kwargs["json"]["albumIds"], ["album"])

    async def test_nested_search_response_uses_server_total(self):
        client = ImmichClient("http://immich.test", "test-key")
        response = httpx.Response(
            200,
            json={
                "assets": {
                    "items": [asset("one")],
                    "count": 1,
                    "total": 123,
                    "nextPage": "2",
                }
            },
            request=httpx.Request("POST", "http://immich.test/api/search/metadata"),
        )
        client._request = AsyncMock(return_value=response)

        items, total = await client.search_assets(page=1, size=20)

        self.assertEqual([item["id"] for item in items], ["one"])
        self.assertEqual(total, 123)

    async def test_nested_search_count_is_not_treated_as_total(self):
        client = ImmichClient("http://immich.test", "test-key")
        response = httpx.Response(
            200,
            json={
                "assets": {
                    "items": [asset("one")],
                    "count": 1,
                    "nextPage": "2",
                }
            },
            request=httpx.Request("POST", "http://immich.test/api/search/metadata"),
        )
        client._request = AsyncMock(return_value=response)

        items, total = await client.search_assets(page=1, size=20)

        self.assertEqual([item["id"] for item in items], ["one"])
        self.assertIsNone(total)

    async def test_duplicate_album_membership_is_not_reported_as_failure(self):
        client = ImmichClient("http://immich.test", "test-key")
        response = httpx.Response(
            200,
            json=[
                {"id": "existing", "success": False, "error": "duplicate"},
                {"id": "new", "success": True},
            ],
            request=httpx.Request("PUT", "http://immich.test/api/albums/1/assets"),
        )
        client._request = AsyncMock(return_value=response)

        failed, added = await client.add_assets_to_album(
            "album", ["existing", "new"]
        )

        self.assertEqual(failed, [])
        self.assertEqual(added, ["new"])

    async def test_album_assets_are_loaded_concurrently(self):
        client = ImmichClient("http://immich.test", "test-key", max_concurrency=3)
        active = 0
        peak = 0

        async def list_albums():
            return [{"id": str(index)} for index in range(4)]

        async def list_ids(album_id: str):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1
            return [f"asset-{album_id}"]

        client.list_albums = list_albums
        client.list_album_asset_ids = list_ids
        ids = await client.list_all_album_asset_ids()

        self.assertEqual(set(ids), {f"asset-{index}" for index in range(4)})
        self.assertGreater(peak, 1)


if __name__ == "__main__":
    unittest.main()
