"""Bộ Unit Test độc lập và toàn diện cho ChatManager.

Hỗ trợ cả pytest lẫn chạy trực tiếp bằng lệnh:
    python tests/test_chat_manager.py
"""

from collections import deque
from pathlib import Path
import queue
import sys
import threading
import time
import unittest

# Đảm bảo đường dẫn thư mục gốc dự án luôn có trong sys.path
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from lan_chat.chat.chat_manager import ChatManager
from lan_chat.protocol import validate_chat_message


def drain_queue(q: queue.Queue) -> list[dict]:
    """Hút toàn bộ sự kiện hiện có trong hàng đợi ra một danh sách."""
    items = []
    while not q.empty():
        try:
            items.append(q.get_nowait())
        except queue.Empty:
            break
    return items


class TestChatManager(unittest.TestCase):
    """Kiểm thử toàn diện 5 kịch bản cốt lõi của ChatManager."""

    def setUp(self) -> None:
        """Khởi tạo môi trường độc lập cho từng ca kiểm thử."""
        self.ui_queue: queue.Queue = queue.Queue()
        self.mgr = ChatManager(
            self_peer_id="peer_me",
            self_name="Huy",
            ui_queue=self.ui_queue,
        )

    def test_case_1_send_message_one_to_one(self) -> None:
        """Case 1 (Gửi tin 1-1):
        
        Gọi send_message(), xác nhận payload đẩy qua callback gửi TCP hợp lệ
        khi kiểm tra bằng protocol.validate_chat_message(), và lịch sử lưu
        đúng tin nhắn của bản thân (is_me=True).
        """
        captured_payloads: list[dict] = []

        def mock_tcp_sender(payload: dict) -> None:
            captured_payloads.append(payload)

        packet = self.mgr.send_message(
            conversation_id="peer_a",
            content="Xin chào Peer A!",
            send_callback=mock_tcp_sender,
        )

        # 1. Xác nhận callback TCP đã nhận đúng 1 payload
        self.assertEqual(len(captured_payloads), 1)
        sent_packet = captured_payloads[0]
        self.assertEqual(sent_packet, packet)

        # 2. Kiểm tra tính hợp lệ qua protocol.validate_chat_message()
        validated = validate_chat_message(sent_packet)
        self.assertEqual(validated["type"], "CHAT")
        self.assertEqual(validated["sender_id"], "peer_me")
        self.assertEqual(validated["content"], "Xin chào Peer A!")
        self.assertIn("msg_id", validated)
        self.assertIn("timestamp", validated)

        # 3. Lịch sử lưu đúng tin nhắn bản thân với is_me=True và is_self=True
        history = self.mgr.get_history("peer_a")
        self.assertEqual(len(history), 1)
        record = history[0]
        self.assertTrue(record.get("is_me"))
        self.assertTrue(record.get("is_self"))
        self.assertEqual(record["content"], "Xin chào Peer A!")
        self.assertEqual(record["kind"], "text")
        self.assertEqual(record["conversation_id"], "peer_a")

    def test_case_2_conversation_isolation_and_unread(self) -> None:
        """Case 2 (Cách ly hội thoại & Unread):
        
        Đang mở chat với Peer A, nhận 2 tin từ Peer B -> lịch sử Peer A không
        bị lẫn tin của B, unread của B tăng lên 2, và ui_queue nhận đúng event
        thông báo unread.
        """
        # Mở hội thoại với Peer A
        self.mgr.open_conversation("peer_a")
        self.assertEqual(self.mgr.get_active_conversation(), "peer_a")
        drain_queue(self.ui_queue)

        # Nhận tin 1 từ Peer B
        msg_b1 = {
            "type": "CHAT",
            "sender_id": "peer_b",
            "sender_name": "Bob",
            "content": "Alo Huy ơi, tin 1 nè",
            "msg_id": "b_msg_001",
            "timestamp": time.time(),
        }
        res1 = self.mgr.on_message_received(msg_b1, source_peer_id="peer_b")
        self.assertIsNotNone(res1)

        # Nhận tin 2 từ Peer B
        msg_b2 = {
            "type": "CHAT",
            "sender_id": "peer_b",
            "sender_name": "Bob",
            "content": "Alo Huy ơi, tin 2 nè",
            "msg_id": "b_msg_002",
            "timestamp": time.time(),
        }
        res2 = self.mgr.on_message_received(msg_b2, source_peer_id="peer_b")
        self.assertIsNotNone(res2)

        # 1. Kiểm tra cách ly: Lịch sử Peer A hoàn toàn trống, không lẫn tin của B
        history_a = self.mgr.get_history("peer_a")
        self.assertEqual(len(history_a), 0)

        # 2. Số lượng unread của Peer B tăng lên 2
        self.assertEqual(self.mgr.get_unread_count("peer_b"), 2)

        # 3. ui_queue nhận đúng các event UNREAD_UPDATED cho Peer B
        events = drain_queue(self.ui_queue)
        unread_events = [e for e in events if e.get("event") == "UNREAD_UPDATED" and e.get("conversation_id") == "peer_b"]
        self.assertEqual(len(unread_events), 2)
        self.assertEqual(unread_events[0]["unread_count"], 1)
        self.assertEqual(unread_events[1]["unread_count"], 2)

    def test_case_3_open_conversation_and_reset_unread(self) -> None:
        """Case 3 (Mở hội thoại & Reset Unread):
        
        Gọi open_conversation() sang Peer B -> trả về đầy đủ 2 tin nhắn cũ
        theo đúng thứ tự và unread của B reset về 0.
        """
        # Giả lập nhận 2 tin nhắn cũ từ Peer B khi đang ở màn hình ngoài
        msg_1 = {
            "type": "CHAT",
            "sender_id": "peer_b",
            "content": "Nội dung số 1",
            "msg_id": "b_seq_001",
            "timestamp": 1000.0,
        }
        msg_2 = {
            "type": "CHAT",
            "sender_id": "peer_b",
            "content": "Nội dung số 2",
            "msg_id": "b_seq_002",
            "timestamp": 1001.0,
        }
        self.mgr.on_message_received(msg_1, source_peer_id="peer_b")
        self.mgr.on_message_received(msg_2, source_peer_id="peer_b")
        self.assertEqual(self.mgr.get_unread_count("peer_b"), 2)
        drain_queue(self.ui_queue)

        # Mở hội thoại Peer B
        history_b = self.mgr.open_conversation("peer_b")

        # 1. Trả về đúng 2 tin nhắn cũ theo đúng thứ tự
        self.assertEqual(len(history_b), 2)
        self.assertEqual(history_b[0]["content"], "Nội dung số 1")
        self.assertEqual(history_b[1]["content"], "Nội dung số 2")

        # 2. Unread của B được reset về 0
        self.assertEqual(self.mgr.get_unread_count("peer_b"), 0)

        # 3. ui_queue nhận event UNREAD_UPDATED với unread_count=0
        events = drain_queue(self.ui_queue)
        reset_events = [e for e in events if e.get("event") == "UNREAD_UPDATED" and e.get("conversation_id") == "peer_b"]
        self.assertTrue(len(reset_events) >= 1)
        self.assertEqual(reset_events[-1]["unread_count"], 0)

    def test_case_4_leave_conversation_and_peer_disconnected(self) -> None:
        """Case 4 (Rời phòng & Mất kết nối):
        
        Kiểm tra leave_conversation() đặt active peer về None, và
        on_peer_disconnected() ghi nhận tin nhắn hệ thống vào lịch sử
        + đẩy event lên ui_queue.
        """
        # Mở phòng rồi rời phòng
        self.mgr.open_conversation("peer_c")
        self.assertEqual(self.mgr.get_active_conversation(), "peer_c")

        self.mgr.leave_conversation()
        # 1. Kiểm tra active peer về None
        self.assertIsNone(self.mgr.get_active_conversation())
        drain_queue(self.ui_queue)

        # 2. Xử lý khi peer ngắt kết nối
        notice = self.mgr.on_peer_disconnected("peer_c", "Peer C timeout 10 giây")
        self.assertEqual(notice["kind"], "system")
        self.assertEqual(notice["sender_id"], "system")
        self.assertIn("timeout", notice["content"])

        # Kiểm tra lịch sử của peer_c có chứa tin nhắn hệ thống
        hist = self.mgr.get_history("peer_c")
        self.assertTrue(any(m["kind"] == "system" for m in hist))

        # 3. ui_queue nhận được event ngắt kết nối
        events = drain_queue(self.ui_queue)
        disc_events = [e for e in events if e.get("event") == "PEER_DISCONNECTED" and e.get("peer_id") == "peer_c"]
        self.assertEqual(len(disc_events), 1)
        self.assertEqual(disc_events[0]["reason"], "Peer C timeout 10 giây")

    def test_case_5_deduplication_and_multithreading(self) -> None:
        """Case 5 (Chống trùng lặp & Đa luồng):
        
        Gửi 2 gói tin trùng msg_id chỉ lưu 1 lần; dùng threading.Thread giả lập
        2 peer bắn 50 tin nhắn đồng thời vào ChatManager không gây lỗi RuntimeError
        hay mất dữ liệu.
        """
        # 1. Kiểm tra chống trùng lặp (Idempotency)
        dup_packet = {
            "type": "CHAT",
            "sender_id": "peer_d",
            "content": "Tin nhắn gốc",
            "msg_id": "dup_unique_999",
            "timestamp": time.time(),
        }
        res_first = self.mgr.on_message_received(dup_packet, source_peer_id="peer_d")
        self.assertIsNotNone(res_first)

        res_second = self.mgr.on_message_received(dup_packet, source_peer_id="peer_d")
        self.assertIsNone(res_second, "Gói tin trùng msg_id phải bị lọc bỏ và trả về None")

        history_d = self.mgr.get_history("peer_d")
        self.assertEqual(len(history_d), 1, "Lịch sử không được nhân bản gói tin trùng")

        # 2. Kiểm thử đa luồng: 2 peer bắn đồng thời 50 tin nhắn mỗi peer
        msg_count_per_peer = 50
        errors: list[Exception] = []

        def worker_peer(peer_prefix: str) -> None:
            try:
                for i in range(msg_count_per_peer):
                    pkt = {
                        "type": "CHAT",
                        "sender_id": peer_prefix,
                        "content": f"Message {i} from {peer_prefix}",
                        "msg_id": f"{peer_prefix}_msg_{i}",
                        "timestamp": time.time(),
                    }
                    self.mgr.on_message_received(pkt, source_peer_id=peer_prefix)
            except Exception as exc:
                errors.append(exc)

        def worker_reader() -> None:
            try:
                for _ in range(msg_count_per_peer):
                    self.mgr.get_history("peer_x")
                    self.mgr.get_history("peer_y")
                    self.mgr.get_all_unread_counts()
                    time.sleep(0.001)
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=worker_peer, args=("peer_x",), name="Worker-Peer-X")
        t2 = threading.Thread(target=worker_peer, args=("peer_y",), name="Worker-Peer-Y")
        t3 = threading.Thread(target=worker_reader, name="Worker-Reader")

        t1.start()
        t2.start()
        t3.start()

        t1.join(timeout=5.0)
        t2.join(timeout=5.0)
        t3.join(timeout=5.0)

        # Đảm bảo không luồng nào bị dính exception (RuntimeError dictionary modified during iteration...)
        self.assertEqual(len(errors), 0, f"Có ngoại lệ phát sinh trong quá trình đa luồng: {errors}")

        # Đảm bảo không mất dữ liệu: đúng 50 tin nhắn mỗi peer
        hist_x = self.mgr.get_history("peer_x")
        hist_y = self.mgr.get_history("peer_y")
        self.assertEqual(len(hist_x), msg_count_per_peer)
        self.assertEqual(len(hist_y), msg_count_per_peer)


if __name__ == "__main__":
    print("=" * 70)
    print("CHẠY BỘ UNIT TEST TOÀN DIỆN CHO ChatManager (Huy - Chat Core)")
    print("=" * 70)
    unittest.main(verbosity=2)
