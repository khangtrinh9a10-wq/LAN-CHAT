import threading
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lan_chat.app import ChatApp
from lan_chat.chat.group_chat import GroupLink, GroupRoom
from lan_chat.network.tcp_transport import ChatSession, TX_QUEUE_LIMIT
from tests.test_private_chat import socket_pair, wait_until


class ProfileTests(unittest.TestCase):
    def test_profile_is_stable_and_reserved_for_one_instance(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            first = ChatApp("Bình", 5001, profile_dir=folder / "one")
            try:
                with self.assertRaisesRegex(OSError, "Profile"):
                    ChatApp("Tên khác", 5002, profile_dir=folder / "one")
                another = ChatApp("Bình", 5002, profile_dir=folder / "two")
                try:
                    self.assertNotEqual(first.peer_id, another.peer_id)
                finally:
                    another.stop()
            finally:
                first.stop()
            second = ChatApp("Tên mới", 5050, profile_dir=folder / "one")
            try:
                self.assertEqual(first.peer_id, second.peer_id)
                self.assertEqual(second.discovery.peer_id, first.peer_id)
            finally:
                second.stop()


class MessageResultTests(unittest.TestCase):
    @staticmethod
    def events(app):
        with app.ui_queue.mutex:
            return [e for e in app.ui_queue.queue if e["event"] == "MESSAGE_TX"]

    def test_message_is_queued_until_written_and_full_queue_reports_failure(self):
        app = ChatApp("An")
        left, _ = socket_pair()
        session = ChatSession("peer", left, "outgoing")
        app._sessions["peer"] = app._active_session = session
        app._senders["peer"] = writer = app._make_sender(session)
        self.addCleanup(app.stop)
        ready, release = threading.Event(), threading.Event()

        def delayed_write(_):
            ready.set()
            if not release.wait(3):
                raise OSError("Test bị timeout")

        writer._send = delayed_write
        try:
            app.send_chat("đang ghi")
            self.assertTrue(ready.wait(1))
            self.assertEqual(len(self.events(app)), 1)
            self.assertEqual(self.events(app)[0]["targets"], ["peer"])
            for index in range(TX_QUEUE_LIMIT):
                app.send_chat(f"đang chờ {index}")
            app.send_chat("vượt giới hạn")
            failure = self.events(app)[-1]
            self.assertIn("đầy", failure["reason"])
            queued_id = self.events(app)[1]["msg_id"]
            writer.stop()
            self.assertTrue(any(e["msg_id"] == queued_id and e.get("reason")
                                for e in self.events(app)))
        finally:
            release.set()
        writer.thread.join(2)
        self.assertTrue(any("reason" in e and e["reason"] is None for e in self.events(app)))

    def test_group_reports_partial_send_per_peer(self):
        app = ChatApp("An")
        self.addCleanup(app.stop)
        manager = app.group_manager
        room = GroupRoom("room", "Nhóm", app.peer_id, app.peer_id)
        manager._rooms[room.group_id] = room
        room.roster["a" * 32] = "offline"
        links = []
        for peer in ("ok", "bad"):
            left, right = socket_pair()
            self.addCleanup(right.close)
            link = GroupLink(peer, left)
            room.links[peer] = link
            room.members.add(peer)
            links.append(link)
        with patch.object(links[1], "send", side_effect=ValueError("Frame không hợp lệ")):
            for link in links:
                manager._attach_io(room, link)
            message = manager.send_chat(room.group_id, "Gửi riêng từng link")
            wait_until(lambda: len(self.events(app)) == 4)
        events = self.events(app)
        self.assertTrue(all(event["msg_id"] == message["msg_id"] for event in events))
        self.assertEqual(set(events[0]["targets"]), {"ok", "bad", "offline"})
        outcomes = {e["peer_id"]: e["reason"] for e in events[1:]}
        self.assertIsNone(outcomes["ok"])
        self.assertIn("không hợp lệ", outcomes["bad"])
        self.assertIn("chưa kết nối", outcomes["offline"])


if __name__ == "__main__":
    unittest.main()
