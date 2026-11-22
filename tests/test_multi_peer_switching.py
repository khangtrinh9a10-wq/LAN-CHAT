"""Kiểm thử tính năng chuyển đổi nhiều phòng chat (Multi-peer switching)
và duy trì kết nối nền (background TCP connection) sau khi dùng /back.
"""

import os
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app import ChatApp
from test_private_chat import MemorySocket, socket_pair, wait_until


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

        with patch("app.connect_to_peer", side_effect=mock_connect):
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

        with patch("app.connect_to_peer", side_effect=mock_connect):
            self.alice.select_peer(self.khang.peer_id)
            self.assertEqual(self.alice._active_session.peer_id, self.khang.peer_id)

            # Không cần /back, gõ luôn /chat Lam
            self.alice.select_peer(self.lam.peer_id)
            self.assertEqual(self.alice._active_session.peer_id, self.lam.peer_id)
            self.assertIn(self.khang.peer_id, self.alice._sessions)
            self.assertIn(self.lam.peer_id, self.alice._sessions)


if __name__ == "__main__":
    unittest.main()
