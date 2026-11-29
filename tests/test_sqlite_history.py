"""Kiểm thử khôi phục lịch sử và ghi SQLite từ nhiều receiver."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import queue
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from lan_chat.app import ChatApp
from lan_chat.chat.chat_manager import ChatManager


class SQLiteHistoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "history.db"

    def manager(self, path=None):
        manager = ChatManager("local", "Khang", ui_queue=queue.Queue())
        manager.open_history(path or self.path)
        self.addCleanup(manager.close)
        return manager

    @staticmethod
    def incoming(index=0, peer="remote"):
        return {"type": "CHAT", "sender_id": peer, "sender_name": "Huy",
                "msg_id": f"incoming-{index}", "content": f"Chào Khang! {index} 🐍",
                "timestamp": 1700000000 + index}

    def test_reopen_preserves_text_files_system_unread_and_identity(self):
        manager = self.manager()
        manager.remember_peer("remote", "Huy")
        sent = manager.prepare_outgoing_message("remote", "Xin chào\nHuy!")
        manager.set_message_state("remote", sent["msg_id"], "sent")
        manager.on_message_received(self.incoming())
        manager.record_private_file("remote", {"sender_id": "remote", "transfer_id": "file-one",
                                    "file_name": "ảnh.png", "file_size": 123}, "Huy")
        manager.add_system_notice("remote", "Peer đã ngắt kết nối.")
        expected = manager.get_history("remote")
        manager.close()
        restored = self.manager()
        self.assertEqual(restored.get_history("remote"), expected)
        self.assertEqual(restored.get_unread_count("remote"), 2)
        self.assertEqual(restored.get_known_peers()["remote"]["status"], "offline")
        self.assertIsNone(restored.on_message_received(self.incoming()))
        self.assertFalse(any(e["event"] == "NEW_MESSAGE" for e in restored.ui_queue.queue))

    def test_pending_is_interrupted_and_failed_state_is_retained(self):
        manager = self.manager()
        pending = manager.prepare_outgoing_message("remote", "Đang chờ")
        failed = manager.prepare_outgoing_message("remote", "Gửi lỗi")
        manager.set_message_state("remote", failed["msg_id"], "failed", "TX Queue đầy")
        manager.close()
        history = self.manager().get_history("remote")
        self.assertEqual(history[0]["msg_id"], pending["msg_id"])
        self.assertEqual(history[0]["tx_state"], "failed")
        self.assertIn("gián đoạn", history[0]["tx_reason"])
        self.assertEqual(history[1]["tx_reason"], "TX Queue đầy")

    def test_read_and_delete_survive_reopen_and_profiles_are_isolated(self):
        manager = self.manager()
        manager.on_message_received(self.incoming())
        manager.on_message_received(self.incoming(1, "other"))
        manager.open_conversation("remote", include_history=False)
        manager.clear_conversation("other")
        manager.close()
        restored = self.manager()
        self.assertEqual(restored.get_unread_count("remote"), 0)
        self.assertEqual(len(restored.get_history("remote")), 1)
        self.assertEqual(restored.get_history("other"), [])
        self.assertEqual(self.manager(self.path.with_name("another.db")).get_history("remote"), [])

    def test_concurrent_messages_flush_without_loss_or_duplicates(self):
        manager = self.manager()
        with ThreadPoolExecutor(max_workers=8) as workers:
            list(workers.map(lambda n: manager.on_message_received(self.incoming(n % 120)), range(480)))
        manager.close()
        restored = self.manager()
        self.assertEqual(len(restored.get_history("remote")), 120)
        self.assertEqual(restored.get_unread_count("remote"), 120)
        with sqlite3.connect(self.path) as conn:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_write_failure_is_reported_and_database_worker_recovers(self):
        manager = self.manager()
        # Worker thực hiện transaction lỗi, sau đó vẫn ghi được tin tiếp theo.
        manager._store._submit(lambda conn: conn.execute("INSERT INTO missing_table VALUES (1)"))
        manager.on_message_received(self.incoming())
        manager.close()
        self.assertTrue(any(e["event"] == "HISTORY_ERROR" for e in manager.ui_queue.queue))
        self.assertEqual(len(self.manager().get_history("remote")), 1)

    def test_corrupt_database_is_reported_without_replacing_it(self):
        self.path.write_bytes(b"invalid database")
        with self.assertRaisesRegex(OSError, "SQLite"):
            self.manager()
        self.assertEqual(self.path.read_bytes(), b"invalid database")

    def test_chatapp_start_and_shutdown_restore_with_same_profile_new_name_and_port(self):
        profile = Path(self.directory.name) / "profile"

        def start(app):
            with patch("lan_chat.app.create_tcp_listener"), patch.object(app.discovery, "start"), \
                    patch.object(app, "_start_worker"):
                app.start()

        first = ChatApp("Khang", 5001, profile_dir=profile)
        self.addCleanup(first.stop)
        start(first)
        first.chat_manager.on_message_received(self.incoming())
        first.stop()
        second = ChatApp("Khang mới", 5050, profile_dir=profile)
        self.addCleanup(second.stop)
        start(second)
        self.assertEqual(second.peer_id, first.peer_id)
        self.assertEqual(len(second.chat_manager.get_history("remote")), 1)
        self.assertEqual(second.registry.get_online_peers(), [])
        self.assertTrue((profile / "history.db").exists())


if __name__ == "__main__":
    unittest.main()
