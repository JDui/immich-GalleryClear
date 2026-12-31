import asyncio
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID


_IMPORT_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("DB_PATH", str(Path(_IMPORT_TMP.name) / "import.db"))
os.environ.setdefault("IMMICH_BASE_URL", "http://immich.test")
os.environ.setdefault("IMMICH_API_KEY", "test-key")

from app import main
from app.album_index import AlbumIndex
from app.immich_client import ImmichClient


ASSET_A, ASSET_B, ASSET_C = (str(UUID(int=n)) for n in range(1, 4))


class AlbumIndexTests(unittest.TestCase):
    def test_membership_persists_across_reopen_and_album_replacement(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "albums.sqlite"
            index = AlbumIndex(path)
            index.replace(0, "old-album", {ASSET_A, ASSET_B})
            index.replace(1, "favorite-album", {ASSET_A})
            index.update(0, "old-album", [ASSET_C, ASSET_C], True)
            index.update(0, "old-album", [ASSET_A], False)

            reopened = AlbumIndex(path)
            self.assertEqual(reopened.load(0, "old-album"), {ASSET_B, ASSET_C})
            with closing(sqlite3.connect(path)) as connection:
                storage = connection.execute(
                    "SELECT DISTINCT typeof(asset), length(asset) FROM members"
                ).fetchall()
                self.assertEqual(storage, [("blob", 16)])

            reopened.replace(0, "new-album", {ASSET_A})
            reopened.update(0, "old-album", [ASSET_B], True)
            self.assertIsNone(reopened.load(0, "old-album"))
            self.assertEqual(AlbumIndex(path).load(0, "new-album"), {ASSET_A})
            self.assertEqual(reopened.load(1, "favorite-album"), {ASSET_A})

    def test_full_index_falls_back_to_memory_and_discards_the_stale_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "albums.sqlite"
            index = AlbumIndex(path)
            index.replace(0, "seen-album", {ASSET_A})

            with self.assertLogs("app.album_index", level="WARNING") as logs:
                index._run(lambda db: db.execute(
                    "INSERT INTO members VALUES (0, zeroblob(17 * 1024 * 1024))"
                ))

            self.assertEqual(logs.records[0].exc_info[1].sqlite_errorcode, sqlite3.SQLITE_FULL)
            self.assertIsNone(index.load(0, "seen-album"))
            self.assertFalse(path.exists())
            self.assertIsNone(AlbumIndex(path).load(0, "seen-album"))


class AlbumRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def test_confirmed_edits_survive_an_in_flight_background_scan(self):
        scan_started = asyncio.Event()
        release_scan = asyncio.Event()

        async def scan(album_id):
            self.assertEqual(album_id, "seen-album")
            scan_started.set()
            await release_scan.wait()
            return [ASSET_A, ASSET_C]

        client = Mock(
            find_album_by_name=AsyncMock(return_value="seen-album"),
            list_album_asset_ids=AsyncMock(side_effect=scan),
        )
        name = main.SEEN_ALBUM_NAME
        slot = main._slots[name]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "albums.sqlite"
            index = AlbumIndex(path)
            index.replace(slot, "seen-album", {ASSET_A})
            with patch.multiple(
                main,
                immich_client=client,
                seen_repo=Mock(),
                _index=index,
                _album_asset_cache={},
                _album_id_cache={},
                _all_album_asset_cache=None,
                _source={},
                _revision={name: 0},
                _locks={name: asyncio.Lock()},
                _deferred_pages={},
            ):
                task = asyncio.create_task(main.refresh_album(name, background=True))
                try:
                    await asyncio.wait_for(scan_started.wait(), timeout=2)
                    cached = await asyncio.wait_for(main.get_album_asset_ids_cached(name), timeout=2)
                    self.assertEqual(cached, {ASSET_A})
                    main.cache_add_album_assets(name, [ASSET_B])
                    main.cache_remove_album_assets(name, [ASSET_A])
                    release_scan.set()
                    self.assertFalse(await asyncio.wait_for(task, timeout=2))
                    self.assertEqual(await main.get_album_asset_ids_cached(name), {ASSET_B})
                    self.assertEqual(AlbumIndex(path).load(slot, "seen-album"), {ASSET_B})
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)


class AlbumPaginationTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_overlaps_requests_and_uses_the_first_short_page(self):
        client = ImmichClient("http://immich.test", "test-key", max_concurrency=3)
        third_page_started = asyncio.Event()
        calls = []

        async def search(page, size, album_ids):
            self.assertEqual(size, 200)
            self.assertEqual(album_ids, ["album"])
            calls.append(page)
            if page == 2:
                await third_page_started.wait()
            if page == 3:
                third_page_started.set()
            if page > 3:
                raise RuntimeError("Speculative request beyond the final page")
            count = 200 if page < 3 else 1
            return [{"id": f"{page}-{n}"} for n in range(count)], count

        client.search_assets = search
        ids = await asyncio.wait_for(client._search_album_asset_ids("album"), timeout=2)

        self.assertEqual(calls[0], 1)
        self.assertEqual(sorted(calls), [1, 2, 3, 4])
        self.assertEqual(ids, [f"{page}-{n}" for page in (1, 2) for n in range(200)] + ["3-0"])
