"""Kiểm tra hồi quy cho vòng đời TCP và luồng gửi nền."""

import json
from pathlib import Path
import struct
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from lan_chat.app import ChatApp
from lan_chat.chat.group_chat import GroupLink, GroupRoom
from lan_chat.protocol import TYPE_TCP_PING, TYPE_TCP_PONG, recv_frame, send_frame
from tests.test_private_chat import socket_pair, wait_until


class TCPErrorHandlingTests(unittest.TestCase):
    def setUp(self):
        self.a = ChatApp("An", 5001)
        self.b = ChatApp("Bình", 5002)
        self.addCleanup(self.a.stop)
        self.addCleanup(self.b.stop)
        for node, peer in ((self.a, self.b), (self.b, self.a)):
            node.registry.upsert_peer(peer.peer_id, peer.name, "127.0.0.1", peer.port)

    def connect_private(self):
        def connect(_ip, _port):
            left, right = socket_pair()
            self.b._on_connection(right, ("127.0.0.1", 5001))
            return left

        with patch("lan_chat.app.connect_to_peer", side_effect=connect):
            self.a.select_peer(self.b.peer_id)
        wait_until(lambda: self.b._sessions[self.a.peer_id].heartbeat is not None)
        return self.a._sessions[self.b.peer_id]

    def udp_offline(self):
        expired = self.a.registry.remove_expired_peers(-1)
        self.assertEqual([peer["peer_id"] for peer in expired], [self.b.peer_id])
        self.a._on_peer_event("offline", expired[0])

    def test_write_reset_discards_pending_messages_and_does_not_break_reconnect(self):
        session = self.connect_private()
        writer = self.a._senders[self.b.peer_id]
        blocked = threading.Event()
        release = threading.Event()

        def broken_write(_frame):
            blocked.set()
            if not release.wait(2):
                raise TimeoutError("Test chờ frame thứ hai")
            raise ConnectionResetError("peer reset")

        with patch.object(session.conn, "sendall", side_effect=broken_write):
            self.a.send_chat("Tin đang gửi")
            try:
                self.assertTrue(blocked.wait(2))
                self.a.send_chat("Tin còn trong queue")
            finally:
                release.set()
            writer.thread.join(2)
            self.assertFalse(writer.thread.is_alive())
        self.assertNotIn(self.b.peer_id, self.a._sessions)
        self.assertNotIn(self.b.peer_id, self.a._senders)
        self.assertTrue(session.closed.is_set())
        history = self.a.chat_manager.get_history(self.b.peer_id)
        self.assertEqual(sum("Gửi thất bại 2 tin" in rec["content"] for rec in history), 1)
        wait_until(lambda: self.a.peer_id not in self.b._sessions)
        replacement = self.connect_private()
        self.a._on_close(session)
        self.assertIs(self.a._sessions[self.b.peer_id], replacement)
        self.a.send_chat("Gửi lại trên phiên mới")
        wait_until(lambda: any(rec["content"] == "Gửi lại trên phiên mới"
                               for rec in self.b.chat_manager.get_history(self.a.peer_id)))

    def test_udp_offline_probes_tcp_and_preserves_responsive_session(self):
        session = self.connect_private()
        remote = self.b._sessions[self.a.peer_id].heartbeat
        sent = threading.Event()
        original = remote._send

        def watch_pong(message):
            original(message)
            if message["type"] == TYPE_TCP_PONG:
                sent.set()

        with patch.object(remote, "_send", side_effect=watch_pong):
            self.udp_offline()
            self.assertTrue(sent.wait(2))
            wait_until(lambda: session.heartbeat._pending is None)
        self.a.back()
        self.a.select_peer(self.b.peer_id)
        self.assertIs(self.a._active_session, session)
        self.assertFalse(session.closed.is_set())
        self.assertFalse(any(rec["kind"] == "system"
                             for rec in self.a.chat_manager.get_history(self.b.peer_id)))

    def test_udp_offline_cleans_up_when_tcp_ignores_ping(self):
        session = self.connect_private()
        remote = self.b._sessions[self.a.peer_id].heartbeat
        with patch("lan_chat.network.tcp_transport.TCP_HEARTBEAT_TIMEOUT", 0.15), patch.object(
            remote, "handle", side_effect=lambda message: message["type"] == TYPE_TCP_PING
        ):
            self.udp_offline()
            wait_until(session.closed.is_set)
            wait_until(lambda: bool(self.a.chat_manager.get_history(self.b.peer_id)))
        self.assertNotIn(self.b.peer_id, self.a._sessions)
        self.assertIn("không phản hồi heartbeat",
                      self.a.chat_manager.get_history(self.b.peer_id)[-1]["content"])

    def test_periodic_heartbeat_detects_silence_without_udp_event(self):
        with patch("lan_chat.network.tcp_transport.TCP_HEARTBEAT_INTERVAL", 0.2), patch(
            "lan_chat.network.tcp_transport.TCP_HEARTBEAT_TIMEOUT", 0.12
        ):
            session = self.connect_private()
            remote = self.b._sessions[self.a.peer_id].heartbeat
            original = remote.handle
            with patch.object(remote, "handle",
                              side_effect=lambda msg: msg["type"] == TYPE_TCP_PING or original(msg)):
                wait_until(session.closed.is_set)
                wait_until(lambda: bool(self.a.chat_manager.get_history(self.b.peer_id)))
        self.assertIsNotNone(self.a.registry.get_peer(self.b.peer_id))
        self.assertIn("không phản hồi heartbeat",
                      self.a.chat_manager.get_history(self.b.peer_id)[-1]["content"])

    def test_file_server_reports_failed_upload_on_sender(self):
        server = self.a.file_manager.server
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "file.txt")
            path.write_bytes(b"file bytes")
            meta = server.register_file(str(path), self.a.peer_id, "127.0.0.1")
            request = json.dumps({"action": "PULL", "transfer_id": meta.transfer_id}).encode()
            conn = Mock()
            conn.recv.side_effect = [struct.pack("!I", len(request)), request]
            conn.sendall.side_effect = [None, BrokenPipeError("receiver dropped")]
            server._active_connections.add(conn)
            server._handle_client(conn, ("127.0.0.1", 12345))
            conn.close.assert_called_once()
            self.assertNotIn(conn, server._active_connections)
        event = self.a.ui_queue.get_nowait()
        self.assertEqual(event["event"], "FILE_UPLOAD_ERROR")
        self.assertIn("file.txt", event["text"])
        self.assertIn("receiver dropped", event["text"])

    def test_group_slow_socket_does_not_block_the_other_member(self):
        manager = self.a.group_manager
        room = GroupRoom("room", "Nhóm A", self.a.peer_id, self.a.peer_id)
        manager._rooms[room.group_id] = room
        slow_conn, _ = socket_pair()
        fast_conn, fast_remote = socket_pair()
        slow, fast = GroupLink("slow", slow_conn), GroupLink("fast", fast_conn)
        blocked = threading.Event()
        release = threading.Event()

        def slow_send(_frame):
            blocked.set()
            release.wait(3)
            raise ConnectionResetError("slow link closed")

        with patch("lan_chat.network.tcp_transport.TX_QUEUE_LIMIT", 2), patch.object(
            slow, "send", side_effect=slow_send
        ):
            for link in (slow, fast):
                room.links[link.peer_id] = link
                manager._attach_io(room, link)
            room.members.update((self.a.peer_id, slow.peer_id, fast.peer_id))
            fast_remote.settimeout(1)
            try:
                for i in range(4):
                    manager.send_chat(room.group_id, f"Tin thứ {i}")
                    self.assertTrue(blocked.wait(1))
                    self.assertEqual(recv_frame(fast_remote)["content"], f"Tin thứ {i}")
                self.assertTrue(slow.closed.is_set())
                self.assertFalse(fast.closed.is_set())
                self.assertNotIn("slow", room.snapshot()["members"])
            finally:
                release.set()
                fast_remote.close()

    def test_group_link_checks_tcp_when_udp_expires(self):
        manager = self.a.group_manager
        room = GroupRoom("room", "Nhóm A", self.a.peer_id, self.a.peer_id)
        manager._rooms[room.group_id] = room
        conn, remote = socket_pair()
        link = GroupLink(self.b.peer_id, conn)
        room.links[link.peer_id] = link
        room.members.update((self.a.peer_id, link.peer_id))
        manager._attach_io(room, link)
        manager._start_receiver(room, link)
        remote.settimeout(1)
        self.addCleanup(remote.close)
        self.udp_offline()
        ping = recv_frame(remote)
        self.assertEqual(ping["type"], TYPE_TCP_PING)
        send_frame(remote, {"type": TYPE_TCP_PONG, "token": ping["token"]})
        wait_until(lambda: link.heartbeat._pending is None)
        self.assertFalse(link.closed.is_set())
        with patch("lan_chat.network.tcp_transport.TCP_HEARTBEAT_TIMEOUT", 0.15):
            manager.probe_peer(link.peer_id)
            self.assertEqual(recv_frame(remote)["type"], TYPE_TCP_PING)
            wait_until(link.closed.is_set)
        self.assertNotIn(link.peer_id, room.snapshot()["members"])
