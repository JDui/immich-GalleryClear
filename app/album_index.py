"""Disposable membership index. The history database is never size-limited here."""
import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import UUID

log = logging.getLogger(__name__)


class AlbumIndex:
    def __init__(self, path):
        self.path = path
        self.disabled = False

    def _run(self, operation):
        if self.disabled:
            return
        try:
            with closing(sqlite3.connect(self.path, timeout=0.25)) as db:
                db.execute("PRAGMA page_size=4096")
                db.execute("PRAGMA auto_vacuum=FULL")
                db.execute("PRAGMA max_page_count=4096")  # 16 MiB at 4096 bytes/page
                db.execute("PRAGMA journal_mode=DELETE")
                with db:
                    db.execute("CREATE TABLE IF NOT EXISTS albums(slot INTEGER PRIMARY KEY, id TEXT)")
                    db.execute("CREATE TABLE IF NOT EXISTS members(slot INTEGER, asset BLOB, "
                               "PRIMARY KEY(slot, asset)) WITHOUT ROWID")
                    return operation(db)
        except (sqlite3.Error, ValueError, OSError):
            # Never serve a previous snapshot after a failed transaction.
            self.disabled = True
            # This file contains no history. Prevent reuse of stale rows on restart.
            try:
                Path(self.path).unlink(missing_ok=True)
            except OSError:
                log.warning("Could not discard stale album index")
            log.warning("Album index unavailable, continuing in memory", exc_info=True)

    def load(self, slot, album):
        def read(db):
            if db.execute("SELECT id FROM albums WHERE slot=?", (slot,)).fetchone() != (album,):
                return None
            return {str(UUID(bytes=row[0])) for row in db.execute(
                "SELECT asset FROM members WHERE slot=?", (slot,))}
        return self._run(read)

    def replace(self, slot, album, ids):
        def write(db):
            db.execute("DELETE FROM members WHERE slot=?", (slot,))
            db.execute("DELETE FROM albums WHERE slot=?", (slot,))
            if album:
                db.execute("INSERT INTO albums VALUES (?,?)", (slot, album))
                db.executemany("INSERT INTO members VALUES (?,?)",
                               ((slot, UUID(i).bytes) for i in ids))
        self._run(write)

    def update(self, slot, album, ids, add):
        def write(db):
            if db.execute("SELECT id FROM albums WHERE slot=?", (slot,)).fetchone() == (album,):
                sql = ("INSERT OR IGNORE INTO members VALUES (?,?)" if add else
                       "DELETE FROM members WHERE slot=? AND asset=?")
                db.executemany(sql, ((slot, UUID(i).bytes) for i in ids))
        self._run(write)
