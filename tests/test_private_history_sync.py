"""Kiểm thử giao thức lịch sử riêng, reconnect và khôi phục database qua TCP."""

import json
from pathlib import Path
from types import SimpleNamespace
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch

from lan_chat.app import ChatApp
from lan_chat.chat.chat_manager import ChatManager
from lan_chat.config import MAX_FRAME_SIZE
from lan_chat.chat.private_history import PrivateHistorySync
from lan_chat.protocol import (TYPE_CHAT_ACCEPT, TYPE_CHAT_HISTORY, TYPE_CHAT_OPEN,
                      build_chat_control, build_private_history_chunks, recv_frame,
                      send_frame, validate_private_history, validate_tcp_message)
from tests.test_private_chat import wait_until


def wire_record(msg_id="old-message", sender="a", recipient="b", content="Chào bạn!"):
    return {"msg_id": msg_id, "sender_id": sender, "recipient_id": recipient,
            "sender_name": sender, "content": content, "timestamp": 1700000000, "kind": "text"}


class PrivateHistoryProtocolTests(unittest.TestCase):
    def test_long_unicode_history_is_split_into_valid_frames(self):
        records = [wire_record(content='Hôm nay khỏe không? "Khỏe!"\n' * 50000)]
        frames = list(build_private_history_chunks("a", "b", "sync", records))
        self.assertGreater(len(frames), 64)
        for sequence, frame in enumerate(frames):
            self.assertEqual(validate_tcp_message(frame)["sequence"], sequence)
            self.assertLessEqual(len(json.dumps(frame, ensure_ascii=False).encode()), MAX_FRAME_SIZE)
        self.assertEqual(json.loads("".join(frame["data"] for frame in frames)), records)
        self.assertTrue(frames[-1]["final"])

    def test_bad_records_are_rejected_and_local_flags_are_removed(self):
        for field, value in (("sender_id", "third-peer"), ("sender_id", []),
                             ("recipient_id", "a"), ("msg_id", None), ("timestamp", True),
                             ("timestamp", float("nan")), ("timestamp", 10 ** 400),
                             ("kind", "system"), ("group_id", "group"), ("file_metadata", {})):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                validate_private_history([dict(wire_record(), **{field: value})], "a", "b")
        clean = validate_private_history([dict(wire_record(), tx_state="sent", is_me=True)], "a", "b")[0]
        self.assertNotIn("tx_state", clean)
        self.assertNotIn("is_me", clean)

    def test_invalid_chunks_and_size_limit_are_rejected(self):
        frame = next(build_private_history_chunks("a", "b", "sync", []))
        for update in ({"sequence": True}, {"final": 1}, {"data": ""}, {"data": "ế"},
                       {"error": 5}, {"error": "error", "final": False}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                validate_tcp_message(dict(frame, **update))
        with patch("lan_chat.protocol.MAX_PRIVATE_HISTORY_SIZE", 10), self.assertRaises(ValueError):
            list(build_private_history_chunks("a", "b", "sync", [wire_record()]))


class PrivateHistoryMergeTests(unittest.TestCase):
    def setUp(self):
        self.manager = ChatManager("b", "Bình")
        self.events = []
        self.session = SimpleNamespace(peer_id="a", closed=threading.Event())
        self.sync = PrivateHistorySync(self.manager, self.session, None, threading.Event(),
                                      lambda *args, **kwargs: self.events.append((args, kwargs)))

    def test_receiver_validates_all_chunks_before_mutating_history(self):
        frame = next(build_private_history_chunks("a", "b", "sync", [wire_record()]))
        partial = dict(frame, data="[", final=False)
        self.sync.receive(partial)
        self.assertEqual(self.manager.get_history("a"), [])
        for bad in (dict(frame, sequence=2), dict(frame, sequence=1, sync_id="other"),
                    dict(frame, peer_id="third"), dict(frame, recipient_id="third"),
                    dict(frame, sequence=1, data="invalid]")):
            with self.assertRaises(ValueError):
                self.sync.receive(bad)
        self.assertEqual(self.manager.get_history("a"), [])
        self.sync.cancel()
        self.assertEqual(self.sync._parts, [])

    def test_merge_deduplicates_preserves_local_records_and_unread(self):
        packet = {"type": "CHAT", "sender_id": "a", "content": "Bản cục bộ",
                  "msg_id": "old-message", "timestamp": 1700000000}
        self.manager.on_message_received(packet)
        count = self.manager.merge_private_history("a", [wire_record(), wire_record("missing")])
        self.assertEqual(count, 1)
        self.assertEqual(self.manager.get_unread_count("a"), 1)
        self.assertEqual(self.manager.merge_private_history("a", [wire_record("missing")]), 0)
        local = next(r for r in self.manager.get_history("a") if r["msg_id"] == "old-message")
        self.assertEqual(local["content"], "Bản cục bộ")
        queued = self.manager.prepare_outgoing_message("a", "Đang chờ")
        self.manager.set_message_state("a", queued["msg_id"], "failed", "TX Queue đầy")
        self.assertNotIn(queued["msg_id"], {r["msg_id"] for r in self.manager.export_private_history("a")})

    def test_aborted_or_oversized_snapshot_does_not_replace_history(self):
        frame = next(build_private_history_chunks("a", "b", "sync", []))
        with patch("lan_chat.chat.private_history.MAX_PRIVATE_HISTORY_SIZE", 1), self.assertRaises(ValueError):
            self.sync.receive(frame)
        self.assertEqual(self.manager.get_history("a"), [])
        self.sync.receive(dict(frame, error="Lỗi đọc lịch sử"))
        self.assertEqual(self.sync._parts, [])
        self.assertEqual(self.events[-1][0], ("failed",))

    def test_file_summary_and_own_messages_are_normalized_without_transfer_events(self):
        import queue

        self.manager.ui_queue = queue.Queue()
        record = dict(wire_record("file:a:file-one"), kind="file", transfer_id="file-one")
        mine = wire_record("my-old-message", sender="b", recipient="a")
        self.assertEqual(self.manager.merge_private_history("a", [record, mine]), 2)
        history = self.manager.get_history("a")
        self.assertEqual(history[0]["transfer_id"], "file-one")
        self.assertTrue(history[1]["is_me"])
        self.assertNotIn("tx_state", history[1])
        self.assertTrue(self.manager.ui_queue.empty())
        self.assertEqual(self.manager.get_unread_count("a"), 0)


class PrivateHistoryIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.a = self.peer("An", "a")
        self.b = self.peer("Bình", "b")

    def peer(self, name, profile):
        app = ChatApp(name, profile_dir=self.root / profile)
        self.addCleanup(app.stop)
        app.chat_manager.open_history(app._history_path)
        return app

    def connect(self):
        left, right = socket.socketpair()
        self.a.registry.upsert_peer(self.b.peer_id, self.b.name, "127.0.0.1", 5002)
        self.b.registry.upsert_peer(self.a.peer_id, self.a.name, "127.0.0.1", 5001)
        def connection(*args):
            self.b._on_connection(right, ("127.0.0.1", 5001))
            return left
        with patch("lan_chat.app.connect_to_peer", side_effect=connection):
            self.a.select_peer(self.b.peer_id)

    def text(self, app, peer_id):
        return [row for row in app.chat_manager.get_history(peer_id) if row["kind"] == "text"]

    def synced(self, app):
        with app.ui_queue.mutex:
            return sum(e["event"] == "PRIVATE_HISTORY_SYNC" and e["action"] == "synced"
                       for e in app.ui_queue.queue)

    def seed(self, app, peer, content):
        packet = app.chat_manager.prepare_outgoing_message(peer.peer_id, content)
        app.chat_manager.set_message_state(peer.peer_id, packet["msg_id"], "sent")
        return packet

    def test_bidirectional_recovery_persists_in_sqlite_and_reconnect_does_not_duplicate(self):
        self.seed(self.a, self.b, "Tin cũ từ An")
        self.seed(self.b, self.a, "Tin cũ từ Bình")
        self.seed(self.a, SimpleNamespace(peer_id="third-peer"), "Tin riêng của người khác")
        self.connect()
        wait_until(lambda: self.synced(self.a) == self.synced(self.b) == 1)
        self.assertEqual(len(self.text(self.a, self.b.peer_id)), 2)
        self.assertEqual(len(self.text(self.b, self.a.peer_id)), 2)
        self.assertEqual(self.b.chat_manager.get_unread_count(self.a.peer_id), 0)
        self.assertTrue(any(r["is_me"] for r in self.text(self.b, self.a.peer_id)))
        self.a._on_close(self.a._sessions[self.b.peer_id])
        wait_until(lambda: not self.b.connected_peer_ids())
        self.connect()
        wait_until(lambda: self.synced(self.a) == self.synced(self.b) == 2)
        self.assertEqual(len(self.text(self.b, self.a.peer_id)), 2)
        identity = self.b.peer_id
        self.b.stop()
        wait_until(lambda: not self.a.connected_peer_ids())
        self.b = self.peer("Bình mới", "b")
        self.assertEqual(self.b.peer_id, identity)
        self.assertEqual(len(self.text(self.b, self.a.peer_id)), 2)
        self.b.stop()
        self.b._history_path.unlink()
        self.b = self.peer("Bình mới", "b")
        self.assertEqual(self.text(self.b, self.a.peer_id), [])
        self.connect()
        wait_until(lambda: len(self.text(self.b, self.a.peer_id)) == 2)
        self.b.stop()
        self.b = self.peer("Bình mới", "b")
        self.assertEqual(len(self.text(self.b, self.a.peer_id)), 2)

    def test_live_chat_during_large_history_with_small_tx_queue(self):
        self.seed(self.a, self.b, "Lịch sử dài " * 30000)
        entered, release = threading.Event(), threading.Event()
        original = PrivateHistorySync._write
        def slow(sync, frame):
            if sync.session.peer_id == self.b.peer_id and frame["sequence"] == 0:
                entered.set()
                if not release.wait(3):
                    raise TimeoutError("Test chưa giải phóng đồng bộ")
            return original(sync, frame)
        with patch("lan_chat.network.tcp_transport.TX_QUEUE_LIMIT", 2), patch.object(PrivateHistorySync, "_write", slow):
            try:
                self.connect()
                self.assertTrue(entered.wait(2))
                self.a.send_chat("Tin mới trong lúc đồng bộ")
                wait_until(lambda: len(self.text(self.b, self.a.peer_id)) == 1)
                release.set()
                wait_until(lambda: self.synced(self.b) == 1, timeout=10)
            finally:
                release.set()
        self.assertEqual(len(self.text(self.b, self.a.peer_id)), 2)
        self.assertEqual(self.b.chat_manager.get_unread_count(self.a.peer_id), 1)
        self.assertIn(self.b.peer_id, self.a.connected_peer_ids())

    def test_legacy_handshake_keeps_chat_without_history_frames(self):
        left, right = socket.socketpair()
        self.addCleanup(left.close)
        self.b._on_connection(right, ("127.0.0.1", 5001))
        send_frame(left, build_chat_control(TYPE_CHAT_OPEN, self.a.peer_id))
        reply = recv_frame(left)
        self.assertEqual(reply["type"], TYPE_CHAT_ACCEPT)
        self.assertNotIn("history_version", reply)
        wait_until(lambda: self.a.peer_id in self.b.connected_peer_ids())
        self.assertIsNone(self.b._sessions[self.a.peer_id].history_sync)
        send_frame(left, {"type": "CHAT", "sender_id": self.a.peer_id, "content": "Peer cũ vẫn chat"})
        wait_until(lambda: bool(self.text(self.b, self.a.peer_id)))

    def test_disconnect_mid_snapshot_keeps_local_history_and_retries_on_reconnect(self):
        self.seed(self.a, self.b, "Tin cũ rất dài " * 25000)
        entered, release = threading.Event(), threading.Event()
        original = PrivateHistorySync._write
        def pause(sync, frame):
            if sync.session.peer_id == self.b.peer_id and frame["sequence"] == 1:
                entered.set()
                if not release.wait(3):
                    raise TimeoutError("Test chưa giải phóng chunk")
            return original(sync, frame)
        with patch.object(PrivateHistorySync, "_write", pause):
            try:
                self.connect()
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.text(self.b, self.a.peer_id), [])
                self.b._on_close(self.b._sessions[self.a.peer_id])
                wait_until(lambda: not self.a.connected_peer_ids())
            finally:
                release.set()
        self.assertEqual(self.text(self.b, self.a.peer_id), [])
        self.connect()
        wait_until(lambda: self.synced(self.b) == 1, timeout=10)
        self.assertEqual(len(self.text(self.b, self.a.peer_id)), 1)


if __name__ == "__main__":
    unittest.main()
