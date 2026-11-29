"""Kiểm thử tính năng chuyển đổi nhiều phòng chat (Multi-peer switching)
và duy trì kết nối nền (background TCP connection) sau khi dùng /back.
"""

import os
import sys
import time
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from lan_chat.app import ChatApp
from tests.test_private_chat import MemorySocket, socket_pair, wait_until


class MultiPeerSwitchingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.alice = ChatApp("Alice", 6001)
        self.khang = ChatApp("Khang", 6002)
        self.lam = ChatApp("Lam", 6003)

        self.alice.registry.upsert_peer(self.khang.peer_id, "Khang", "127.0.0.1", 6002)
        self.khang.registry.upsert_peer(self.alice.peer_id, "Alice", "127.0.0.1", 6001)

        self.alice.registry.upsert_peer(self.lam.peer_id, "Lam", "127.0.0.1", 6003)
        self.lam.registry.upsert_peer(self.alice.peer_id, "Alice", "127.0.0.1", 6001)

    def tearDown(self) -> None:
        self.alice.stop()
        self.khang.stop()
        self.lam.stop()

    def test_back_and_switch_peer(self) -> None:
        """1. Kết nối Khang -> 2. /back ra sảnh -> 3. Kết nối Lam -> 4. Khang nhắn ngầm -> 5. Quay lại Khang."""
        a_k_left, a_k_right = socket_pair()
        a_l_left, a_l_right = socket_pair()

        def mock_connect(ip, port):
            if port == 6002:
                self.khang._on_connection(a_k_right, ("127.0.0.1", 6001))
                return a_k_left
            elif port == 6003:
                self.lam._on_connection(a_l_right, ("127.0.0.1", 6001))
                return a_l_left
            raise ValueError(f"Port lạ: {port}")

        with patch("lan_chat.app.connect_to_peer", side_effect=mock_connect):
            # Bước 1: Alice kết nối tới Khang
            self.alice.select_peer(self.khang.peer_id)
            wait_until(lambda: self.khang._active_session is not None)
            self.assertEqual(self.alice._active_session.peer_id, self.khang.peer_id)

            # Alice gửi tin nhắn cho Khang
            self.alice.send_chat("Chào Khang!")
            time.sleep(0.05)

            # Bước 2: Alice dùng /back để về sảnh ngoài
            prev_id = self.alice.back()
            self.assertEqual(prev_id, self.khang.peer_id)
            self.assertIsNone(self.alice._active_session)
            self.assertIsNone(self.alice.chat_manager.get_active_conversation())

            # Socket với Khang vẫn sống trong _sessions
            self.assertIn(self.khang.peer_id, self.alice._sessions)
            self.assertFalse(self.alice._sessions[self.khang.peer_id].closed.is_set())

            # Bước 3: Alice ở sảnh ngoài kết nối tới Lâm (/chat Lam)
            # Trước đây bước này bị lỗi [LỖI] Đang có phòng chat; dùng /leave hoặc /back trước
            self.alice.select_peer(self.lam.peer_id)
            wait_until(lambda: self.lam._active_session is not None)
            self.assertEqual(self.alice._active_session.peer_id, self.lam.peer_id)
            self.assertEqual(self.alice.chat_manager.get_active_conversation(), self.lam.peer_id)

            # Alice gửi tin nhắn cho Lâm
            self.alice.send_chat("Chào Lâm!")
            time.sleep(0.05)

            # Cả hai session (Khang & Lam) đều đang mở song song trong Alice
            self.assertEqual(len(self.alice._sessions), 2)

            # Bước 4: Khang gửi tin nhắn cho Alice khi Alice đang trong phòng Lâm
            self.khang.send_chat("Khang nhắn cho Alice khi Alice đang chat với Lâm nè!")
            time.sleep(0.05)

            # Tin nhắn của Khang phải được lưu vào history của Khang và unread count = 1
            unread_khang = self.alice.chat_manager.get_unread_count(self.khang.peer_id)
            self.assertEqual(unread_khang, 1)

            # Bước 5: Alice dùng /back hoặc switch trực tiếp về Khang
            self.alice.select_peer(self.khang.peer_id)
            # Không tạo socket mới, tái sử dụng kết nối cũ!
            self.assertEqual(self.alice._active_session.peer_id, self.khang.peer_id)
            self.assertEqual(self.alice.chat_manager.get_active_conversation(), self.khang.peer_id)
            # Unread count đã được reset về 0 khi mở lại phòng
            self.assertEqual(self.alice.chat_manager.get_unread_count(self.khang.peer_id), 0)

            # Kiểm tra lịch sử với Khang có đủ 2 tin (Chào Khang + Khang nhắn)
            hist = self.alice.chat_manager.get_history(self.khang.peer_id)
            self.assertEqual(len(hist), 2)
            self.assertEqual(hist[0]["content"], "Chào Khang!")
            self.assertEqual(hist[1]["content"], "Khang nhắn cho Alice khi Alice đang chat với Lâm nè!")

    def test_direct_switch_peer_without_manual_back(self) -> None:
        """Kiểm thử khi đang ở trong phòng Khang, gõ trực tiếp /chat Lam sẽ tự background Khang và vào Lam."""
        a_k_left, a_k_right = socket_pair()
        a_l_left, a_l_right = socket_pair()

        def mock_connect(ip, port):
            if port == 6002:
                self.khang._on_connection(a_k_right, ("127.0.0.1", 6001))
                return a_k_left
            elif port == 6003:
                self.lam._on_connection(a_l_right, ("127.0.0.1", 6001))
                return a_l_left
            raise ValueError(f"Port lạ: {port}")

        with patch("lan_chat.app.connect_to_peer", side_effect=mock_connect):
            self.alice.select_peer(self.khang.peer_id)
            self.assertEqual(self.alice._active_session.peer_id, self.khang.peer_id)

            # Không cần /back, gõ luôn /chat Lam
            self.alice.select_peer(self.lam.peer_id)
            self.assertEqual(self.alice._active_session.peer_id, self.lam.peer_id)
            self.assertIn(self.khang.peer_id, self.alice._sessions)
            self.assertIn(self.lam.peer_id, self.alice._sessions)

    def test_parallel_incoming_sessions_keep_the_view_and_unread_separate(self):
        """Hai peer bắt tay cùng lúc; chỉ hội thoại đang xem được đánh dấu đã đọc."""
        from lan_chat.protocol import TYPE_CHAT_ACCEPT
        from lan_chat.network.tcp_transport import send_message

        self.alice.focus_private(self.khang.peer_id)
        accepts = threading.Barrier(2)
        errors = []

        def connect(_ip, _port):
            left, right = socket_pair()
            self.alice._on_connection(right, ("127.0.0.1", 0))
            return left

        def send(conn, message):
            if message["type"] == TYPE_CHAT_ACCEPT:
                accepts.wait(2)
            send_message(conn, message)

        def open_chat(peer):
            try:
                peer.select_peer(self.alice.peer_id)
            except Exception as exc:
                errors.append(exc)

        with patch("lan_chat.app.connect_to_peer", side_effect=connect), patch("lan_chat.app.send_message", side_effect=send):
            workers = [threading.Thread(target=open_chat, args=(peer,)) for peer in (self.khang, self.lam)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(3)
            self.assertFalse(any(worker.is_alive() for worker in workers))
        self.assertEqual(errors, [])
        self.assertEqual(self.alice.connected_peer_ids(), {self.khang.peer_id, self.lam.peer_id})
        self.assertEqual(self.alice.chat_manager.get_active_conversation(), self.khang.peer_id)
        self.assertEqual(self.alice._active_session.peer_id, self.khang.peer_id)
        self.khang.send_chat("Tin đang xem")
        self.lam.send_chat("Tin nền")
        wait_until(lambda: self.alice.chat_manager.get_history(self.khang.peer_id)
                   and self.alice.chat_manager.get_history(self.lam.peer_id))
        self.assertEqual(self.alice.chat_manager.get_unread_count(self.khang.peer_id), 0)
        self.assertEqual(self.alice.chat_manager.get_unread_count(self.lam.peer_id), 1)

    def test_incoming_other_peer_is_accepted_while_outgoing_is_pending(self):
        """Bắt tay tới Lâm không chặn Khang kết nối vào Alice."""
        waiting, release = threading.Event(), threading.Event()
        errors = []

        def connect(_ip, port):
            left, right = socket_pair()
            if port == self.lam.port:
                waiting.set()
                if not release.wait(2):
                    raise TimeoutError("Chờ Khang kết nối")
                self.lam._on_connection(right, ("127.0.0.1", self.alice.port))
            else:
                self.alice._on_connection(right, ("127.0.0.1", self.khang.port))
            return left

        def outgoing():
            try:
                self.alice.select_peer(self.lam.peer_id)
            except Exception as exc:
                errors.append(exc)

        with patch("lan_chat.app.connect_to_peer", side_effect=connect):
            worker = threading.Thread(target=outgoing)
            worker.start()
            try:
                self.assertTrue(waiting.wait(2))
                self.khang.select_peer(self.alice.peer_id)
            finally:
                release.set()
                worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(self.alice.connected_peer_ids(), {self.khang.peer_id, self.lam.peer_id})
        self.assertEqual(self.alice.chat_manager.get_active_conversation(), self.lam.peer_id)


if __name__ == "__main__":
    unittest.main()
