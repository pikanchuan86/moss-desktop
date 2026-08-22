from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

CHASSIS_DIR = Path(__file__).resolve().parents[1]
if str(CHASSIS_DIR) not in sys.path:
    sys.path.insert(0, str(CHASSIS_DIR))

import store


class HarnessThreadStoreTests(unittest.TestCase):
    def test_mapping_lifecycle_follows_session(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            store, "DB_PATH", Path(tmp) / "moss.db"
        ):
            store.init_db()
            session = store.create_session("test")
            store.upsert_harness_thread(session["id"], "codex-harness", "thread-1")
            self.assertEqual(
                store.get_harness_thread(session["id"], "codex-harness"),
                "thread-1",
            )
            store.upsert_harness_thread(session["id"], "codex-harness", "thread-2")
            self.assertEqual(
                store.get_harness_thread(session["id"], "codex-harness"),
                "thread-2",
            )
            store.delete_session(session["id"])
            self.assertIsNone(store.get_harness_thread(session["id"], "codex-harness"))


if __name__ == "__main__":
    unittest.main()
