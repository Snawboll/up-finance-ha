"""up_finance_transaction events: fired once per new or changed transaction."""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from app.events import EVENT_TYPE, LOOKBACK_DAYS, announce, pending  # noqa: E402
from test_all import TODAY, TZ, setup_db  # noqa: E402


class EventTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db, self.client = setup_db(self.tmp.name)
        self.fired: list[tuple[str, dict]] = []

    def tearDown(self):
        self.tmp.cleanup()

    def fire(self, event_type, data):
        self.fired.append((event_type, data))
        return True

    def test_recent_purchases_fire_once(self):
        n = announce(self.db, TZ, self.fire, today=TODAY)
        self.assertGreater(n, 0)
        self.assertEqual({t for t, _ in self.fired}, {EVENT_TYPE})
        for _, d in self.fired:
            self.assertNotEqual(d["kind"], "transfer")  # covers and top-ups are not purchases
            self.assertIn("merchant", d)
            self.assertIsInstance(d["amount"], float)
            self.assertFalse(d["update"])
            self.assertNotIn("amount_cents", d)
        # Nothing new: nothing fires.
        self.assertEqual(announce(self.db, TZ, self.fire, today=TODAY), 0)

    def test_only_the_last_few_days(self):
        announce(self.db, TZ, self.fire, today=TODAY)
        cutoff = (TODAY - timedelta(days=LOOKBACK_DAYS)).isoformat()
        self.assertTrue(all(d["date"] >= cutoff for _, d in self.fired))

    def test_settled_purchase_fires_again_as_update(self):
        announce(self.db, TZ, self.fire, today=TODAY)
        held = [d for _, d in self.fired if d["status"] == "HELD"]
        self.assertTrue(held, "fake data has a pending Bunnings purchase")
        with self.db.writer() as conn:
            conn.execute("UPDATE transactions SET status='SETTLED', amount_cents=-9000 WHERE id=?", (held[0]["id"],))
        self.fired.clear()
        self.assertEqual(announce(self.db, TZ, self.fire, today=TODAY), 1)
        event = self.fired[0][1]
        self.assertTrue(event["update"])
        self.assertEqual((event["status"], event["amount"]), ("SETTLED", -90.0))

    def test_failed_fire_is_retried(self):
        calls = []

        def down(event_type, data):
            calls.append(data["id"])
            return False

        self.assertEqual(announce(self.db, TZ, down, today=TODAY), 0)
        self.assertEqual(len(calls), 1)  # stops at the first failure
        self.assertGreater(len(pending(self.db, TZ, TODAY)), 0)
        self.assertGreater(announce(self.db, TZ, self.fire, today=TODAY), 0)
        self.assertEqual(pending(self.db, TZ, TODAY), [])


if __name__ == "__main__":
    unittest.main()
