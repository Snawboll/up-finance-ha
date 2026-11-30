"""Up's per-transaction deepLinkURL: parsed, stored, migrated, backfilled and surfaced."""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from app.db import Database  # noqa: E402
from app.events import announce  # noqa: E402
from app.ha import reconcile_sensors  # noqa: E402
from app.metrics import Metrics  # noqa: E402
from app.reconcile import Reconciler  # noqa: E402
from app.sync import BACKFILL_DAYS, SHORT_WINDOW_DAYS, Syncer, parse_transaction  # noqa: E402
from fake_up import FakeUpClient, make_txn  # noqa: E402
import test_reconcile  # noqa: E402

TZ = test_reconcile.TZ
TODAY = datetime.now(TZ).date()
WHEN = datetime(2026, 11, 20, 12, 0, tzinfo=TZ)


def link_of(db: Database, tid: str):
    conn = db.connect()
    try:
        return conn.execute("SELECT deep_link_url FROM transactions WHERE id=?", (tid,)).fetchone()[0]
    finally:
        conn.close()


class ParseTests(unittest.TestCase):
    def test_present(self):
        raw = make_txn("abc", WHEN, "Woolworths", -1234, category="groceries")
        raw["attributes"]["deepLinkURL"] = "up://transaction/abc?x=1&y=2"
        row, _ = parse_transaction(raw, TZ)
        self.assertEqual(row["deep_link_url"], "up://transaction/abc?x=1&y=2")  # exactly as returned

    def test_missing_or_null(self):
        row, _ = parse_transaction(make_txn("abc", WHEN, "Woolworths", -1234, deep_link=False), TZ)
        self.assertIsNone(row["deep_link_url"])
        raw = make_txn("abc", WHEN, "Woolworths", -1234)
        raw["attributes"]["deepLinkURL"] = None
        self.assertIsNone(parse_transaction(raw, TZ)[0]["deep_link_url"])


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "d.db"

    def tearDown(self):
        self.tmp.cleanup()

    def test_migrates_an_old_database(self):
        """A database from before deep links gets the column, and keeps its data."""
        conn = sqlite3.connect(self.path)
        conn.execute("""CREATE TABLE transactions (id TEXT PRIMARY KEY, account_id TEXT NOT NULL, status TEXT,
            description TEXT, raw_text TEXT, message TEXT, amount_cents INTEGER NOT NULL, currency TEXT,
            foreign_amount_cents INTEGER, foreign_currency TEXT, round_up_cents INTEGER, cashback_cents INTEGER,
            category_id TEXT, parent_category_id TEXT, transfer_account_id TEXT, created_at TEXT NOT NULL,
            settled_at TEXT, local_date TEXT NOT NULL, month TEXT NOT NULL, card_method TEXT, txn_type TEXT,
            note TEXT, updated_at TEXT)""")
        conn.execute("INSERT INTO transactions(id, account_id, amount_cents, created_at, local_date, month) "
                     "VALUES ('old', 'acc', -500, '2026-01-01T10:00:00+11:00', '2026-01-01', '2026-01')")
        conn.commit()
        conn.close()
        db = Database(self.path)
        self.assertIsNone(link_of(db, "old"))
        conn = db.connect()
        cols = {r[1] for r in conn.execute("PRAGMA table_info(transactions)")}
        view_cols = {d[0] for d in conn.execute("SELECT * FROM flows LIMIT 0").description}
        conn.close()
        self.assertIn("deep_link_url", cols)
        self.assertIn("deep_link_url", view_cols)
        Database(self.path)  # opening again is a no-op

    def test_sync_stores_and_keeps_links(self):
        db = Database(self.path)
        client = FakeUpClient(TODAY)
        Syncer(db, client, TZ, scope="joint").sync()
        tid = client.txns[0]["id"]
        self.assertEqual(link_of(db, tid), f"up://transaction/{tid}")
        # A later fetch without the field doesn't wipe the stored link.
        client.txns[0]["attributes"].pop("deepLinkURL")
        Syncer(db, client, TZ, scope="joint").sync()
        self.assertEqual(link_of(db, tid), f"up://transaction/{tid}")

    def test_backfill_on_next_sync(self):
        """Upgrading from a version without deep links: the next sync re-fetches the last
        BACKFILL_DAYS once and fills them in, with no full resync."""
        db = Database(self.path)
        client = FakeUpClient(TODAY)
        Syncer(db, client, TZ, scope="joint").sync()
        # Make it look like data stored by the previous version.
        with db.writer() as conn:
            conn.execute("UPDATE transactions SET deep_link_url = NULL")
            conn.execute("DELETE FROM sync_state WHERE key = 'deep_links_backfilled'")
        client.calls.clear()
        Syncer(db, client, TZ, scope="joint").sync()
        since = datetime.fromisoformat(client.calls[0])
        self.assertAlmostEqual((datetime.now(timezone.utc) - since).days, BACKFILL_DAYS, delta=1)
        conn = db.connect()
        cutoff = (TODAY - timedelta(days=BACKFILL_DAYS - 1)).isoformat()
        recent_missing = conn.execute(
            "SELECT COUNT(*) FROM transactions WHERE local_date >= ? AND deep_link_url IS NULL", (cutoff,)
        ).fetchone()[0]
        old_missing = conn.execute(
            "SELECT COUNT(*) FROM transactions WHERE local_date < ? AND deep_link_url IS NULL",
            ((TODAY - timedelta(days=BACKFILL_DAYS + 1)).isoformat(),)).fetchone()[0]
        conn.close()
        self.assertEqual(recent_missing, 0)
        self.assertGreater(old_missing, 0)  # older history waits for a full resync
        # Only once: the sync after that is back to the usual short window.
        client.calls.clear()
        Syncer(db, client, TZ, scope="joint").sync()
        since = datetime.fromisoformat(client.calls[0])
        self.assertLessEqual((datetime.now(timezone.utc) - since).days, SHORT_WINDOW_DAYS + 1)


class SurfacedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = test_reconcile.build(self.tmp.name)
        with self.db.writer() as conn:
            conn.execute("UPDATE transactions SET deep_link_url = 'up://transaction/' || id "
                         "WHERE description != 'Coles'")  # one purchase without a link
        self.rec = Reconciler(self.db, TZ, 1000, "2up spending", reserve_saver="Savings",
                              today=test_reconcile.TODAY)

    def tearDown(self):
        self.tmp.cleanup()

    def test_reconcile_items_carry_links(self):
        items = self.rec.report()["items"]
        dental = next(i for i in items if i["payee"] == "Queanbeyan Dental")
        self.assertTrue(dental["deep_link_url"].startswith("up://transaction/t"))
        self.assertEqual(link_of(self.db, dental["id"]), dental["deep_link_url"])
        missed = next(i for i in items if i["action"] == "transfer")
        self.assertIsNone(missed["deep_link_url"])  # no transaction of its own
        coles = [i for i in items if i["payee"] == "Coles"]
        self.assertTrue(all(i["deep_link_url"] is None for i in coles))

    def test_sensor_includes_links_and_stays_small(self):
        attrs = reconcile_sensors(self.rec)["sensor.up_reconcile"][1]
        self.assertIn("deep_link_url", attrs["items"][0])
        self.assertLess(len(json.dumps(attrs, default=str)), 16384)

    def test_sensor_trims_a_long_list_under_16kb(self):
        class Big:
            def report(_self):
                r = self.rec.report()
                item = {"id": "x", "date": "2026-11-20", "payee": "A merchant with a long name " * 2,
                        "amount": 123.45, "effect": 123.45, "action": "cover", "suggested": "Daily Expenses",
                        "status": "SETTLED", "category": "groceries", "note": "Bought on the shared card " * 2,
                        "deep_link_url": "up://transaction/" + "f" * 100}
                return {**r, "items": [dict(item, id=str(n)) for n in range(60)], "count": 60,
                        "items_truncated": False}

        attrs = reconcile_sensors(Big())["sensor.up_reconcile"][1]
        self.assertLess(len(json.dumps(attrs, default=str)), 16384)
        self.assertTrue(attrs["items_truncated"])
        self.assertLess(attrs["items_shown"], 60)
        self.assertEqual(attrs["items_shown"], len(attrs["items"]))

    def test_transactions_api_and_events(self):
        rows = Metrics(self.db, TZ, today=test_reconcile.TODAY).transactions(q="Dental")
        self.assertTrue(rows[0]["deep_link_url"].startswith("up://transaction/"))
        fired = []
        # Events look back 3 days: 10-13 Nov has Coles (no link), 16-19 Nov has the GP.
        for day in ("2026-11-13", "2026-11-19"):
            announce(self.db, TZ, lambda e, d: fired.append(d) or True,
                     today=datetime.fromisoformat(day).date())
        by_merchant = {d["merchant"]: d for d in fired}
        self.assertTrue(by_merchant["Brindabella GP"]["deep_link_url"].startswith("up://transaction/"))
        self.assertIsNone(by_merchant["Coles"]["deep_link_url"])


if __name__ == "__main__":
    unittest.main()


class FullResyncTests(unittest.TestCase):
    """POST /api/sync {"full": true}: re-downloads everything (e.g. to fill in deep links)."""

    def setUp(self):
        import threading
        import urllib.error
        import urllib.request

        from app.web import App, serve

        self.urllib = urllib
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "f.db")
        self.calls: list[dict] = []
        self.done = threading.Event()

        def trigger(full: bool = False) -> dict:
            self.calls.append({"full": full})
            self.done.set()
            return {"ok": True}

        app = App(self.db, Metrics(self.db, TZ), "k" * 24, trigger)
        self.dev = serve(app, 0, "dev", host="127.0.0.1")
        self.lan = serve(app, 0, "lan", host="127.0.0.1")

    def tearDown(self):
        self.dev.shutdown()
        self.lan.shutdown()
        self.tmp.cleanup()

    def post(self, server, body: bytes, headers=None):
        url = f"http://127.0.0.1:{server.server_address[1]}/api/sync"
        req = self.urllib.request.Request(url, data=body, headers={"Content-Type": "application/json",
                                                                   **(headers or {})})
        try:
            with self.urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except self.urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_full_resync_runs_in_background(self):
        code, body = self.post(self.dev, b'{"full": true}')
        self.assertEqual((code, body), (202, {"started": True, "full": True}))
        self.assertTrue(self.done.wait(5))
        self.assertEqual(self.calls, [{"full": True}])

    def test_normal_sync_unchanged(self):
        code, body = self.post(self.dev, b"{}")
        self.assertEqual((code, body), (200, {"ok": True}))
        self.assertEqual(self.calls, [{"full": False}])

    def test_not_from_the_lan_api(self):
        code, _ = self.post(self.lan, b'{"full": true}', {"Authorization": "Bearer " + "k" * 24})
        self.assertEqual(code, 403)
        self.assertEqual(self.calls, [])
