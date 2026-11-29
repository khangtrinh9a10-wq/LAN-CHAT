"""Kiểm thử phòng chat hai chiều mà không cần mở cổng mạng thật."""

import socket
import threading
import time
import unittest
from unittest.mock import patch

from lan_chat.app import ChatApp


class MemorySocket:
    """Socket giả lập truyền bytes theo từng phần nhỏ giữa hai peer."""

    def __init__(self) -> None:
        self.peer = None
        self.data = bytearray()
        self.condition = threading.Condition()
        self.timeout = None
        self.closed = False
        self.remote_closed = False

    def settimeout(self, timeout) -> None:
        self.timeout = timeout

    def sendall(self, data: bytes) -> None:
        if self.closed or self.peer.closed:
            raise OSError("Socket đã đóng")
        with self.peer.condition:
            self.peer.data.extend(data)
            self.peer.condition.notify_all()

    def recv(self, count: int) -> bytes:
        deadline = None if self.timeout is None else time.monotonic() + self.timeout
        with self.condition:
            while not self.data and not self.closed and not self.remote_closed:
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    raise socket.timeout()
                self.condition.wait(remaining)
            if not self.data:
                return b""
            size = min(count, 3, len(self.data))
            chunk = bytes(self.data[:size])
            del self.data[:size]
            return chunk

    def shutdown(self, how: int) -> None:
        self.close()

    def close(self) -> None:
        with self.condition:
            self.closed = True
            self.condition.notify_all()
        with self.peer.condition:
            self.peer.remote_closed = True
            self.peer.condition.notify_all()


def socket_pair() -> tuple[MemorySocket, MemorySocket]:
    """Tạo hai đầu của cùng một kết nối giả lập."""
    left, right = MemorySocket(), MemorySocket()
    left.peer, right.peer = right, left
    return left, right


def wait_until(predicate, timeout: float = 2.0) -> None:
    """Chờ callback của receiver thread cập nhật kết quả."""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("Hết thời gian chờ receiver thread")
        time.sleep(0.01)


class PrivateChatTests(unittest.TestCase):
    def setUp(self) -> None:
        self.a = ChatApp("An", 5001)
        self.b = ChatApp("Bình", 5002)
        self.a.registry.upsert_peer(self.b.peer_id, "Bình", "127.0.0.1", 5002)
        self.b.registry.upsert_peer(self.a.peer_id, "An", "127.0.0.1", 5001)

    def tearDown(self) -> None:
        self.a.stop()
        self.b.stop()

    def test_chat_both_directions_on_one_connection(self) -> None:
        left, right = socket_pair()
        received_a, received_b = [], []
        self.a.on_message = lambda session, message: received_a.append(message)
        self.b.on_message = lambda session, message: received_b.append(message)

        def connect(ip, port):
            self.b._on_connection(right, ("127.0.0.1", 5001))
            return left

        with patch("lan_chat.app.connect_to_peer", side_effect=connect):
            self.a.select_peer(self.b.peer_id)

        wait_until(lambda: self.b._active_session is not None)
        self.assertIs(self.a._active_session.conn, left)
        self.assertIs(self.b._active_session.conn, right)
        self.a.send_chat("Chào Bình!")
        self.b.send_chat("Chào An!")
        wait_until(lambda: len(received_a) == len(received_b) == 1)
        self.assertEqual(received_a[0]["content"], "Chào An!")
        self.assertEqual(received_b[0]["content"], "Chào Bình!")

        self.a.leave()
        wait_until(lambda: self.b._active_session is None)
        self.assertTrue(left.closed)
        self.assertTrue(right.closed)

    def test_active_peer_accepts_second_chat_in_background(self) -> None:
        left, right = socket_pair()

        def connect_a(ip, port):
            self.b._on_connection(right, ("127.0.0.1", 5001))
            return left

        with patch("lan_chat.app.connect_to_peer", side_effect=connect_a):
            self.a.select_peer(self.b.peer_id)
        wait_until(lambda: self.b._active_session is not None)

        c = ChatApp("Chi", 5003)
        try:
            c.registry.upsert_peer(self.b.peer_id, "Bình", "127.0.0.1", 5002)
            third, fourth = socket_pair()

            def connect_c(ip, port):
                self.b._on_connection(fourth, ("127.0.0.1", 5003))
                return third

            with patch("lan_chat.app.connect_to_peer", side_effect=connect_c):
                c.select_peer(self.b.peer_id)
            wait_until(lambda: len(self.b.connected_peer_ids()) == 2)
            self.assertEqual(c._active_session.peer_id, self.b.peer_id)
            self.assertEqual(self.b._active_session.peer_id, self.a.peer_id)
            c.send_chat("Tin nền từ Chi")
            wait_until(lambda: self.b.chat_manager.get_unread_count(c.peer_id) == 1)
            self.b.select_peer(c.peer_id)
            self.b.send_chat("Chào Chi")
            wait_until(lambda: any(m["content"] == "Chào Chi"
                                   for m in c.chat_manager.get_history(self.b.peer_id)))
            self.assertEqual(self.b.chat_manager.get_unread_count(c.peer_id), 0)
            self.assertEqual(len(self.b.connected_peer_ids()), 2)
        finally:
            c.stop()

    def test_simultaneous_open_keeps_one_connection(self) -> None:
        a_to_b, b_from_a = socket_pair()
        b_to_a, a_from_b = socket_pair()
        errors = []
        both_connecting = threading.Barrier(2)

        def connect(ip, port):
            both_connecting.wait(timeout=2)
            if port == 5002:
                self.b._on_connection(b_from_a, ("127.0.0.1", 5001))
                return a_to_b
            self.a._on_connection(a_from_b, ("127.0.0.1", 5002))
            return b_to_a

        def open_chat(app, peer_id):
            try:
                app.select_peer(peer_id)
            except Exception as exc:
                errors.append(exc)

        with patch("lan_chat.app.connect_to_peer", side_effect=connect):
            first = threading.Thread(target=open_chat, args=(self.a, self.b.peer_id))
            second = threading.Thread(target=open_chat, args=(self.b, self.a.peer_id))
            first.start()
            second.start()
            first.join(2)
            second.join(2)

        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertEqual(errors, [])
        wait_until(lambda: self.a._active_session is not None
                   and self.b._active_session is not None)
        if self.a.peer_id < self.b.peer_id:
            self.assertIs(self.a._active_session.conn, a_to_b)
            self.assertIs(self.b._active_session.conn, b_from_a)
        else:
            self.assertIs(self.a._active_session.conn, a_from_b)
            self.assertIs(self.b._active_session.conn, b_to_a)


if __name__ == "__main__":
    unittest.main()
