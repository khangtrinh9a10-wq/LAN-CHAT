"""Quản lý trạng thái tin nhắn, lịch sử trò chuyện và sự kiện UI cho LAN Chat."""

from collections import deque
import queue
import threading
import time
from typing import Any, Callable
import uuid

from lan_chat.storage.history_store import HistoryStore
from lan_chat.protocol import describe_file, validate_chat_message, validate_private_history


class ChatManager:
    """Quản lý hội thoại P2P và Group Chat, thread-safe với threading.RLock.
    
    Tách biệt hoàn toàn tầng Network/Transport và tầng UI thông qua hàng đợi
    sự kiện (Producer-Consumer pattern), sẵn sàng mở rộng cho Group Chat và GUI.
    """

    def __init__(
        self,
        self_peer_id: str,
        self_name: str,
        event_queue: queue.Queue | None = None,
        ui_queue: queue.Queue | None = None,
        tcp_sender: Callable[[dict], None] | Callable[[str, dict], None] | None = None,
    ) -> None:
        """Khởi tạo ChatManager với ID, tên của peer cục bộ và hàng đợi sự kiện UI."""
        if not isinstance(self_peer_id, str) or not self_peer_id:
            raise ValueError("self_peer_id phải là chuỗi không rỗng")
        if not isinstance(self_name, str) or not self_name:
            raise ValueError("self_name phải là chuỗi không rỗng")

        self.self_peer_id = self_peer_id
        self.self_name = self_name
        self._event_queue: queue.Queue | None = ui_queue if ui_queue is not None else event_queue
        self._tcp_sender = tcp_sender
        self._store: HistoryStore | None = None
        self._stored_ids: set[tuple[str, str]] = set()
        self._known_peers: dict[str, dict] = {}

        # Trạng thái tin nhắn và hội thoại
        self._histories: dict[str, list[dict]] = {}
        self._unread_counts: dict[str, int] = {}
        self._file_statuses: dict[tuple[str, str], str] = {}
        self._active_conversation_id: str | None = None

        # Chống lặp tin nhắn (Idempotency) - lưu tối đa 1000 msg_id gần nhất
        self._seen_msg_ids: deque = deque(maxlen=1000)
        self._seen_msg_set: set[str] = set()

        # Khóa RLock bảo vệ toàn bộ dữ liệu nội bộ đa luồng
        self._lock = threading.RLock()

    def open_history(self, path) -> None:
        """Cả hai: khôi phục lịch sử trước khi mở mạng, gọi từ startup worker."""
        with self._lock:
            if self._store is not None:
                return
            store = HistoryStore(path, self._history_error)
            self._histories = store.initial["histories"]
            self._unread_counts = store.initial["unread"]
            self._known_peers = store.initial["peers"]
            self._stored_ids = {(peer_id, row["msg_id"])
                                for peer_id, rows in self._histories.items() for row in rows}
            for peer_id, rows in self._histories.items():
                remote = next((row for row in reversed(rows)
                               if row["sender_id"] == peer_id), {})
                self._known_peers.setdefault(peer_id, {"peer_id": peer_id,
                    "name": remote.get("sender_name", peer_id[:8]), "status": "offline"})
            self._store = store

    def _history_error(self, reason: str) -> None:
        """Cả hai: thông báo lỗi ghi ổ đĩa cho CLI và GUI qua hàng đợi."""
        self._push_event({"event": "HISTORY_ERROR", "reason": reason, "text": reason})

    def close(self) -> None:
        """Cả hai: chờ các bản ghi đang chờ được lưu khi thoát ứng dụng."""
        with self._lock:
            store, self._store = self._store, None
        if store is not None:
            store.close()

    def remember_peer(self, peer_id: str, name: str) -> None:
        """Cả hai: giữ tên peer đã biết theo ID để hiển thị khi offline."""
        with self._lock:
            previous = self._known_peers.get(peer_id)
            if previous is not None and previous["name"] == name:
                return
            self._known_peers[peer_id] = {"peer_id": peer_id, "name": name, "status": "offline"}
            if self._store is not None:
                self._store.save_peer(peer_id, name)

    def get_known_peers(self) -> dict[str, dict]:
        """Cả hai: trả bản sao peer đã biết, không dùng làm địa chỉ kết nối."""
        with self._lock:
            return {key: dict(value) for key, value in self._known_peers.items()}

    def _persist_record(self, record: dict) -> None:
        """Cả hai: xếp bản sao lịch sử riêng lên worker SQLite trong thứ tự lock."""
        if self._store is not None and "group_id" not in record:
            peer_id = record["conversation_id"]
            self._stored_ids.add((peer_id, record["msg_id"]))
            self._store.save_message(record, self._unread_counts.get(peer_id, 0))

    def set_message_state(self, peer_id: str, msg_id: str, state: str, reason=None) -> None:
        """Client: lưu kết quả TCPWriter theo msg_id, gồm queued/sent/failed."""
        with self._lock:
            record = next((row for row in reversed(self._histories.get(peer_id, []))
                           if row["msg_id"] == msg_id), None)
            if record is not None:
                record.update(tx_state=state, tx_reason=reason)
                self._persist_record(record)

    def record_read_receipt(self, peer_id: str, msg_ids: list[str]) -> list[str]:
        """Client: lưu ACK thật cho tin do mình gửi, bỏ qua msg_id lạ."""
        with self._lock:
            accepted = []
            wanted = set(msg_ids)
            for row in self._histories.get(peer_id, []):
                if (row["msg_id"] in wanted and row["sender_id"] == self.self_peer_id
                        and row.get("kind") == "text" and peer_id not in row.get("read_by", [])):
                    row["read_by"] = sorted(set(row.get("read_by", [])) | {peer_id})
                    self._persist_record(row)
                    accepted.append(row["msg_id"])
            return accepted

    def export_private_history(self, peer_id: str) -> list[dict]:
        """Cả hai: xuất đúng hội thoại riêng, giữ nội dung và định danh lịch sử."""
        with self._lock:
            records = []
            for row in self._histories.get(peer_id, []):
                if (row.get("kind") not in ("text", "file") or "group_id" in row
                        or row.get("tx_state") in ("queued", "failed")):
                    continue
                recipient = peer_id if row["sender_id"] == self.self_peer_id else self.self_peer_id
                records.append(dict(row, recipient_id=recipient))
            return validate_private_history(records, self.self_peer_id, peer_id)

    def merge_private_history(self, peer_id: str, history: list[dict]) -> int:
        """Cả hai: ghép tin thiếu, giữ bản cục bộ và unread, lưu SQLite nguyên tử."""
        validated = validate_private_history(history, self.self_peer_id, peer_id)
        with self._lock:
            records = {row["msg_id"]: dict(row) for row in self._histories.get(peer_id, [])}
            added = 0
            for item in validated:
                if item["msg_id"] in records:
                    continue
                mine = item["sender_id"] == self.self_peer_id
                record = {key: value for key, value in item.items() if key != "recipient_id"}
                record.update(conversation_id=peer_id, is_self=mine, is_me=mine)
                records[record["msg_id"]] = record
                self._record_seen_msg_id(record["msg_id"])
                if not mine:
                    self.remember_peer(peer_id, record["sender_name"])
                added += 1
            if added:
                ordered = sorted(records.values(), key=lambda row: (row["timestamp"], row["msg_id"]))
                self._histories[peer_id] = ordered
                if self._store is not None:
                    self._stored_ids.update((peer_id, row["msg_id"]) for row in ordered)
                    self._store.replace_history(peer_id, ordered, self._unread_counts.get(peer_id, 0))
            return added

    @property
    def event_queue(self) -> queue.Queue | None:
        """Lấy queue sự kiện hiện tại."""
        return self._event_queue

    @event_queue.setter
    def event_queue(self, q: queue.Queue | None) -> None:
        """Gán hoặc thay đổi queue sự kiện."""
        with self._lock:
            self._event_queue = q

    @property
    def ui_queue(self) -> queue.Queue | None:
        """Alias truy cập hàng đợi giao diện (tương đương event_queue)."""
        return self._event_queue

    @ui_queue.setter
    def ui_queue(self, q: queue.Queue | None) -> None:
        """Gán hàng đợi giao diện UI."""
        with self._lock:
            self._event_queue = q

    def _push_event(self, event: dict[str, Any]) -> None:
        """Đẩy một sự kiện sang hàng đợi cho tầng UI xử lý (nếu có queue)."""
        if self._event_queue is not None:
            self._event_queue.put(event)

    def _record_seen_msg_id(self, msg_id: str) -> None:
        """Ghi nhận msg_id đã thấy, đồng bộ giữa deque và set O(1).
        
        Phương thức này phải được gọi bên trong khối 'with self._lock:'.
        """
        if len(self._seen_msg_ids) == self._seen_msg_ids.maxlen:
            oldest = self._seen_msg_ids.popleft()
            if oldest not in self._seen_msg_ids:
                self._seen_msg_set.discard(oldest)
        self._seen_msg_ids.append(msg_id)
        self._seen_msg_set.add(msg_id)

    def open_conversation(self, conversation_id: str, *, include_history: bool = True) -> list[dict]:
        """Đặt hội thoại đang mở, reset unread về 0 và trả về bản sao lịch sử.
        
        Đẩy 2 sự kiện CONVERSATION_OPENED và UNREAD_UPDATED vào event_queue.
        """
        if not isinstance(conversation_id, str) or not conversation_id.strip():
            raise ValueError("conversation_id phải là chuỗi không rỗng")

        with self._lock:
            self._active_conversation_id = conversation_id
            self._unread_counts[conversation_id] = 0
            if self._store is not None:
                self._store.set_unread(conversation_id, 0)
            # GUI chỉ đổi trạng thái đọc; lịch sử được lấy trên snapshot worker.
            history_copy = ([dict(m) for m in self._histories.get(conversation_id, [])]
                            if include_history else [])

            self._push_event({
                "event": "CONVERSATION_OPENED",
                "conversation_id": conversation_id,
            })
            self._push_event({
                "event": "UNREAD_UPDATED",
                "conversation_id": conversation_id,
                "unread_count": 0,
            })

            return history_copy

    def leave_conversation(self) -> None:
        """Rời hội thoại hiện tại, chuyển về trạng thái màn hình chính (active = None)."""
        with self._lock:
            self._active_conversation_id = None

    def get_active_conversation(self) -> str | None:
        """Trả về ID cuộc trò chuyện đang được mở trên màn hình hoặc None."""
        with self._lock:
            return self._active_conversation_id

    def prepare_outgoing_message(
        self,
        conversation_id: str,
        content: str,
        is_group: bool = False,
    ) -> dict:
        """Chuẩn bị và lưu tin nhắn gửi đi, trả về gói tin mạng để TCP gửi qua send_frame.
        
        - Kiểm tra content không rỗng.
        - Đóng gói chuẩn tương thích protocol.validate_chat_message.
        - Lưu vào lịch sử với is_self=True, is_me=True, ghi nhận msg_id và đẩy event NEW_MESSAGE.
        """
        if not isinstance(conversation_id, str) or not conversation_id.strip():
            raise ValueError("conversation_id phải là chuỗi không rỗng")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Nội dung tin nhắn không được để trống")

        msg_id = uuid.uuid4().hex[:12]
        timestamp = time.time()

        # Gói tin TCP gửi qua mạng
        packet: dict[str, Any] = {
            "type": "CHAT",
            "sender_id": self.self_peer_id,
            "sender_name": self.self_name,
            "content": content,
            "msg_id": msg_id,
            "timestamp": timestamp,
        }
        if is_group:
            packet["group_id"] = conversation_id

        # Đảm bảo tương thích hoàn toàn với protocol.validate_chat_message
        validate_chat_message(packet)

        # Bản ghi chuẩn lưu vào lịch sử hội thoại (hỗ trợ cả is_self và is_me)
        record: dict[str, Any] = {
            "msg_id": msg_id,
            "conversation_id": conversation_id,
            "sender_id": self.self_peer_id,
            "sender_name": self.self_name,
            "content": content,
            "timestamp": timestamp,
            "is_self": True,
            "is_me": True,
            "kind": "text",
        }

        if is_group:
            record["group_id"] = conversation_id
        record["tx_state"] = "queued"
        with self._lock:
            self._record_seen_msg_id(msg_id)
            self._histories.setdefault(conversation_id, []).append(record)
            self._persist_record(record)
            is_active = (conversation_id == self._active_conversation_id)

            self._push_event({
                "event": "NEW_MESSAGE",
                "conversation_id": conversation_id,
                "message": dict(record),
                "is_active": is_active,
            })

        return packet

    def prepare_file_message(
        self,
        conversation_id: str,
        file_name: str,
        file_size: int,
        is_group: bool = False,
    ) -> dict:
        """Chuẩn bị và lưu tin nhắn thông báo tệp tin (kind='file').
        
        Trả về gói tin CHAT tương thích protocol để gửi thông báo tệp qua TCP.
        """
        if not isinstance(file_name, str) or not file_name.strip():
            raise ValueError("file_name phải là chuỗi không rỗng")
        if not isinstance(file_size, int) or file_size < 0:
            raise ValueError("file_size phải là số nguyên không âm")

        content = f"[Tệp tin] {file_name} ({file_size:,} bytes)"
        packet = self.prepare_outgoing_message(conversation_id, content, is_group=is_group)
        packet["kind"] = "file"
        packet["file_name"] = file_name
        packet["file_size"] = file_size

        with self._lock:
            hist = self._histories.get(conversation_id, [])
            if hist:
                hist[-1]["kind"] = "file"
                hist[-1]["file_name"] = file_name
                hist[-1]["file_size"] = file_size
                self._persist_record(hist[-1])

        return packet

    def send_message(
        self,
        conversation_id: str,
        content: str,
        is_group: bool = False,
        send_callback: Callable[[dict], None] | Callable[[str, dict], None] | None = None,
    ) -> dict:
        """Gửi tin nhắn: đóng gói, lưu lịch sử và gọi callback gửi TCP nếu có."""
        packet = self.prepare_outgoing_message(conversation_id, content, is_group=is_group)
        callback = send_callback or self._tcp_sender
        if callback is not None:
            try:
                callback(packet)
            except TypeError:
                callback(conversation_id, packet)
        return packet

    def on_message_received(
        self,
        raw_message: dict,
        source_peer_id: str | None = None,
        sender_name: str | None = None,
    ) -> dict | None:
        """Xử lý tin nhắn nhận được từ mạng TCP (Thread Receiver gọi).
        
        - Validate cấu trúc CHAT qua protocol.validate_chat_message.
        - Xác định conversation_id: ưu tiên group_id -> source_peer_id -> sender_id.
        - Kiểm tra trùng lặp qua msg_id (Idempotency).
        - Atomic Check-Then-Act trong self._lock: lưu lịch sử, cập nhật unread_count,
          đẩy sự kiện NEW_MESSAGE và UNREAD_UPDATED tương ứng.
        - Trả về dict bản ghi tin nhắn nếu hợp lệ, trả về None nếu bị trùng lặp.
        """
        validated = validate_chat_message(raw_message)

        # Xác định conversation_id: ưu tiên group_id nếu là Group Chat
        conversation_id = (
            validated.get("group_id")
            or source_peer_id
            or validated["sender_id"]
        )

        # Lấy hoặc tạo fallback msg_id nếu gói tin từ peer phiên bản cũ chưa có
        msg_id = validated.get("msg_id")
        if not msg_id or not isinstance(msg_id, str):
            msg_id = uuid.uuid4().hex[:12]

        resolved_sender_name = (
            sender_name
            or validated.get("sender_name")
            or validated["sender_id"]
        )
        timestamp = float(validated.get("timestamp") or time.time())
        kind = validated.get("kind", "text")

        record: dict[str, Any] = {
            "msg_id": msg_id,
            "conversation_id": conversation_id,
            "sender_id": validated["sender_id"],
            "sender_name": resolved_sender_name,
            "content": validated["content"],
            "timestamp": timestamp,
            "is_self": False,
            "is_me": False,
            "kind": kind,
        }
        if validated.get("group_id"):
            record["group_id"] = validated["group_id"]
        return self._record_incoming(conversation_id, record)

    def _record_incoming(self, conversation_id: str, record: dict) -> dict | None:
        """Lưu nội dung nhận đến và cập nhật unread trong cùng một lock."""
        msg_id = record["msg_id"]
        with self._lock:
            # Atomic Check-Then-Act: chống lặp tin nhắn
            if (msg_id in self._seen_msg_set
                    or (conversation_id, msg_id) in self._stored_ids):
                return None
            self._record_seen_msg_id(msg_id)
            if record["sender_id"] == conversation_id:
                self.remember_peer(conversation_id, record["sender_name"])

            self._histories.setdefault(conversation_id, []).append(record)
            is_active = (conversation_id == self._active_conversation_id)

            if is_active:
                self._unread_counts[conversation_id] = 0
                self._push_event({
                    "event": "NEW_MESSAGE",
                    "conversation_id": conversation_id,
                    "message": dict(record),
                    "is_active": True,
                })
            else:
                current_unread = self._unread_counts.get(conversation_id, 0) + 1
                self._unread_counts[conversation_id] = current_unread

                self._push_event({
                    "event": "NEW_MESSAGE",
                    "conversation_id": conversation_id,
                    "message": dict(record),
                    "is_active": False,
                })
                self._push_event({
                    "event": "UNREAD_UPDATED",
                    "conversation_id": conversation_id,
                    "unread_count": current_unread,
                })

            self._persist_record(record)
            return dict(record)

    def record_private_file(self, peer_id: str, metadata: dict, sender_name: str,
                            *, outgoing: bool = False) -> bool:
        """Lưu một thông báo tệp riêng và tính unread như tin nhắn nhận đến."""
        key = (metadata["sender_id"], metadata["transfer_id"])
        record = {"msg_id": f"file:{key[0]}:{key[1]}", "conversation_id": peer_id,
                  "sender_id": key[0], "transfer_id": key[1], "sender_name": sender_name,
                  "content": describe_file(metadata), "timestamp": time.time(), "kind": "file",
                  "is_self": outgoing, "is_me": outgoing}
        if not outgoing:
            return self._record_incoming(peer_id, record) is not None
        with self._lock:
            if (peer_id, record["msg_id"]) in self._stored_ids:
                return False
            self._histories.setdefault(peer_id, []).append(record)
            self._persist_record(record)
        return True

    def set_file_status(self, key: tuple[str, str], status: str) -> None:
        """Lưu trạng thái tệp để lịch sử riêng và nhóm cùng hiển thị."""
        with self._lock:
            self._file_statuses[key] = status

    def begin_file_download(self, key: tuple[str, str], *, retry: bool = False) -> bool:
        """Chỉ nhận một lượt tải cho mỗi người gửi và ID tệp."""
        with self._lock:
            if key in self._file_statuses and not (retry and self._file_statuses[key] == "Tải lỗi"):
                return False
            self._file_statuses[key] = "Đang tải"
            return True

    def history_content(self, record: dict) -> str:
        """Thêm trạng thái nếu bản ghi lịch sử tương ứng với một tệp."""
        key = (record["sender_id"], record.get("transfer_id"))
        with self._lock:
            status = self._file_statuses.get(key)
        return f"{record['content']} [{status}]" if status else record["content"]

    def add_system_notice(self, conversation_id: str, text: str) -> dict:
        """Chèn thông báo hệ thống (peer ngắt kết nối, offline, thay đổi mạng) vào hội thoại.
        
        Đẩy sự kiện SYSTEM_NOTICE nếu cuộc hội thoại đó đang được active.
        """
        if not isinstance(conversation_id, str) or not conversation_id.strip():
            raise ValueError("conversation_id phải là chuỗi không rỗng")
        if not isinstance(text, str):
            raise ValueError("text phải là chuỗi")

        msg_id = uuid.uuid4().hex[:12]
        timestamp = time.time()

        record: dict[str, Any] = {
            "msg_id": msg_id,
            "conversation_id": conversation_id,
            "sender_id": "system",
            "sender_name": "System",
            "content": text,
            "timestamp": timestamp,
            "is_self": False,
            "is_me": False,
            "kind": "system",
        }

        with self._lock:
            self._record_seen_msg_id(msg_id)
            self._histories.setdefault(conversation_id, []).append(record)
            self._persist_record(record)

            if self._active_conversation_id == conversation_id:
                self._push_event({
                    "event": "SYSTEM_NOTICE",
                    "conversation_id": conversation_id,
                    "message": dict(record),
                    "content": text,
                })

        return dict(record)

    def on_peer_disconnected(self, peer_id: str, reason: str = "Peer đã ngắt kết nối.") -> dict:
        """Xử lý khi một peer bị ngắt kết nối hoặc timeout offline.
        
        Lưu thông báo hệ thống vào lịch sử và phát sự kiện PEER_DISCONNECTED lên UI queue.
        """
        record = self.add_system_notice(peer_id, reason)
        self._push_event({
            "event": "PEER_DISCONNECTED",
            "peer_id": peer_id,
            "conversation_id": peer_id,
            "reason": reason,
            "message": dict(record),
        })
        return record

    def get_previews(self) -> dict[str, dict]:
        """Lấy tin gần nhất để dựng danh sách hội thoại."""
        with self._lock:
            previews = {}
            for peer_id, history in self._histories.items():
                last_message = next((item for item in reversed(history) if item.get("kind") != "system"), None)
                if last_message is not None:
                    previews[peer_id] = dict(last_message)
            return previews

    def get_history(self, conversation_id: str) -> list[dict]:
        """Trả về bản sao danh sách tin nhắn của một hội thoại để UI đọc an toàn."""
        with self._lock:
            history = self._histories.get(conversation_id, [])
            return [dict(m) for m in history]

    def get_unread_count(self, conversation_id: str) -> int:
        """Trả về số lượng tin nhắn chưa đọc của một cuộc hội thoại cụ thể."""
        with self._lock:
            return self._unread_counts.get(conversation_id, 0)

    def get_all_unread_counts(self) -> dict[str, int]:
        """Trả về bản sao từ điển đếm tin chưa đọc của tất cả hội thoại."""
        with self._lock:
            return dict(self._unread_counts)

    def clear_conversation(self, conversation_id: str) -> None:
        """Xóa toàn bộ lịch sử và reset bộ đếm chưa đọc của một hội thoại."""
        with self._lock:
            self._histories.pop(conversation_id, None)
            self._unread_counts.pop(conversation_id, None)
            self._stored_ids = {key for key in self._stored_ids if key[0] != conversation_id}
            if self._store is not None:
                self._store.clear_conversation(conversation_id)
            self._push_event({
                "event": "UNREAD_UPDATED",
                "conversation_id": conversation_id,
                "unread_count": 0,
            })


if __name__ == "__main__":
    # =========================================================================
    # Bộ kiểm thử tự động (Unit & Integration Tests) cho ChatManager
    # =========================================================================

    def drain_queue(q: queue.Queue) -> list[dict]:
        """Rút hết tất cả sự kiện hiện có trong queue ra một list."""
        events = []
        while not q.empty():
            try:
                events.append(q.get_nowait())
            except queue.Empty:
                break
        return events

    # Khởi tạo môi trường test
    event_q: queue.Queue = queue.Queue()
    mgr = ChatManager(self_peer_id="peer_local", self_name="LocalUser", event_queue=event_q)

    # -------------------------------------------------------------------------
    # Test 1: Gửi tin nhắn (prepare_outgoing_message / send_message) cho 1-1 và Group
    # -------------------------------------------------------------------------
    drain_queue(event_q)
    # Gửi tin 1-1 qua send_message kèm callback
    callback_payloads: list[dict] = []
    packet = mgr.send_message(
        "peer_remote",
        "Xin chào bạn!",
        send_callback=lambda p: callback_payloads.append(p),
    )
    assert len(callback_payloads) == 1
    assert callback_payloads[0] == packet
    assert packet["type"] == "CHAT"
    assert packet["sender_id"] == "peer_local"
    assert packet["sender_name"] == "LocalUser"
    assert packet["content"] == "Xin chào bạn!"
    assert "msg_id" in packet and len(packet["msg_id"]) == 12
    assert "timestamp" in packet
    assert "group_id" not in packet

    # Kiểm tra lịch sử nội bộ (cả is_self và is_me đều True)
    history = mgr.get_history("peer_remote")
    assert len(history) == 1
    assert history[0]["content"] == "Xin chào bạn!"
    assert history[0]["is_self"] is True
    assert history[0]["is_me"] is True
    assert history[0]["kind"] == "text"

    # Kiểm tra event đẩy vào queue
    events = drain_queue(event_q)
    assert len(events) == 1
    assert events[0]["event"] == "NEW_MESSAGE"
    assert events[0]["conversation_id"] == "peer_remote"
    assert events[0]["is_active"] is False

    # Gửi tin Group
    group_packet = mgr.prepare_outgoing_message("group_team", "Chào cả nhóm!", is_group=True)
    assert group_packet["group_id"] == "group_team"
    assert len(mgr.get_history("group_team")) == 1

    # Kiểm tra validate content rỗng
    try:
        mgr.prepare_outgoing_message("peer_remote", "   ")
        assert False, "Phải raise ValueError khi content chỉ có khoảng trắng"
    except ValueError:
        pass

    # -------------------------------------------------------------------------
    # Test 2: Nhận tin đúng phòng đang mở (is_active == True)
    # -------------------------------------------------------------------------
    drain_queue(event_q)
    mgr.open_conversation("peer_alice")
    assert mgr.get_active_conversation() == "peer_alice"
    drain_queue(event_q)

    recv_packet = {
        "type": "CHAT",
        "sender_id": "peer_alice",
        "sender_name": "Alice",
        "content": "Chào LocalUser!",
        "msg_id": "alice_msg_001",
        "timestamp": time.time(),
    }
    res = mgr.on_message_received(recv_packet, source_peer_id="peer_alice")
    assert res is not None
    assert res["is_self"] is False
    assert res["is_me"] is False
    assert res["conversation_id"] == "peer_alice"
    assert res["content"] == "Chào LocalUser!"

    # Unread của phòng active phải luôn là 0
    assert mgr.get_unread_count("peer_alice") == 0

    events = drain_queue(event_q)
    assert len(events) == 1
    assert events[0]["event"] == "NEW_MESSAGE"
    assert events[0]["conversation_id"] == "peer_alice"
    assert events[0]["is_active"] is True

    # -------------------------------------------------------------------------
    # Test 3: Nhận tin từ phòng khác tăng unread (is_active == False)
    # -------------------------------------------------------------------------
    drain_queue(event_q)
    # Đang active ở peer_alice, nhận tin từ peer_bob
    recv_bob_1 = {
        "type": "CHAT",
        "sender_id": "peer_bob",
        "sender_name": "Bob",
        "content": "Tin nhắn 1 từ Bob",
        "msg_id": "bob_msg_001",
        "timestamp": time.time(),
    }
    mgr.on_message_received(recv_bob_1, source_peer_id="peer_bob")
    assert mgr.get_unread_count("peer_bob") == 1

    recv_bob_2 = {
        "type": "CHAT",
        "sender_id": "peer_bob",
        "sender_name": "Bob",
        "content": "Tin nhắn 2 từ Bob",
        "msg_id": "bob_msg_002",
        "timestamp": time.time(),
    }
    mgr.on_message_received(recv_bob_2, source_peer_id="peer_bob")
    assert mgr.get_unread_count("peer_bob") == 2

    events = drain_queue(event_q)
    # Mỗi tin nhắn background phát ra NEW_MESSAGE (is_active=False) và UNREAD_UPDATED
    assert len(events) == 4
    unread_events = [e for e in events if e["event"] == "UNREAD_UPDATED"]
    assert len(unread_events) == 2
    assert unread_events[0]["unread_count"] == 1
    assert unread_events[1]["unread_count"] == 2

    # -------------------------------------------------------------------------
    # Test 4: Chuyển phòng reset unread về 0
    # -------------------------------------------------------------------------
    drain_queue(event_q)
    history_bob = mgr.open_conversation("peer_bob")
    assert mgr.get_active_conversation() == "peer_bob"
    assert len(history_bob) == 2
    assert mgr.get_unread_count("peer_bob") == 0

    events = drain_queue(event_q)
    # Kiểm tra event phát ra khi mở phòng
    event_types = [e["event"] for e in events]
    assert "CONVERSATION_OPENED" in event_types
    assert "UNREAD_UPDATED" in event_types
    bob_unread_event = next(e for e in events if e["event"] == "UNREAD_UPDATED")
    assert bob_unread_event["unread_count"] == 0

    # Test leave_conversation
    mgr.leave_conversation()
    assert mgr.get_active_conversation() is None

    # -------------------------------------------------------------------------
    # Test 5: Chống trùng msg_id (Idempotency)
    # -------------------------------------------------------------------------
    dup_msg = {
        "type": "CHAT",
        "sender_id": "peer_carol",
        "content": "Tin này sẽ bị gửi 2 lần",
        "msg_id": "carol_dup_001",
    }
    res1 = mgr.on_message_received(dup_msg, source_peer_id="peer_carol")
    assert res1 is not None

    # Gửi lại lần 2 với cùng msg_id
    res2 = mgr.on_message_received(dup_msg, source_peer_id="peer_carol")
    assert res2 is None, "Tin nhắn trùng msg_id phải trả về None"

    history_carol = mgr.get_history("peer_carol")
    assert len(history_carol) == 1, "Lịch sử không được lưu tin trùng lặp"

    # Kiểm tra chống lặp tin nhắn tự mình gửi đi khi có mạng fan-out dội lại
    self_dup_packet = {
        "type": "CHAT",
        "sender_id": "peer_local",
        "content": "Tin nhắn của chính mình",
        "msg_id": packet["msg_id"],  # msg_id đã gửi ở Test 1
    }
    assert mgr.on_message_received(self_dup_packet) is None

    # -------------------------------------------------------------------------
    # Test 6: Tin nhắn hệ thống (add_system_notice & on_peer_disconnected)
    # -------------------------------------------------------------------------
    drain_queue(event_q)
    # Chưa active peer_dave: thêm thông báo hệ thống không đẩy event SYSTEM_NOTICE
    notice1 = mgr.add_system_notice("peer_dave", "Peer Dave đã ngắt kết nối TCP.")
    assert notice1["kind"] == "system"
    assert notice1["sender_id"] == "system"
    assert len(mgr.get_history("peer_dave")) == 1
    events = drain_queue(event_q)
    assert len(events) == 0, "Không đẩy SYSTEM_NOTICE khi hội thoại chưa active"

    # Active peer_dave: thêm thông báo hệ thống phải đẩy event SYSTEM_NOTICE
    mgr.open_conversation("peer_dave")
    drain_queue(event_q)

    notice2 = mgr.add_system_notice("peer_dave", "Peer Dave đã kết nối lại.")
    assert len(mgr.get_history("peer_dave")) == 2
    events = drain_queue(event_q)
    assert len(events) == 1
    assert events[0]["event"] == "SYSTEM_NOTICE"
    assert events[0]["conversation_id"] == "peer_dave"
    assert events[0]["content"] == "Peer Dave đã kết nối lại."

    # Test on_peer_disconnected đẩy PEER_DISCONNECTED lên UI queue
    drain_queue(event_q)
    mgr.leave_conversation()
    disc_notice = mgr.on_peer_disconnected("peer_dave", "Timeout 10s")
    assert disc_notice["kind"] == "system"
    disc_events = drain_queue(event_q)
    assert any(e["event"] == "PEER_DISCONNECTED" and e["peer_id"] == "peer_dave" for e in disc_events)

    # -------------------------------------------------------------------------
    # Test 7: An toàn bản sao đa luồng (Thread-safety & Immutability of copies)
    # -------------------------------------------------------------------------
    # 7.1 Kiểm tra tính độc lập của bản sao trả về từ get_history
    hist_copy = mgr.get_history("peer_dave")
    hist_copy[0]["content"] = "ĐÃ BỊ HACK"
    hist_fresh = mgr.get_history("peer_dave")
    assert hist_fresh[0]["content"] != "ĐÃ BỊ HACK", "get_history phải trả về bản sao an toàn"

    # 7.2 Kiểm tra chịu tải đa luồng đồng thời
    thread_count = 8
    ops_per_thread = 100
    errors: list[Exception] = []

    def worker_sender(tid: int) -> None:
        try:
            for i in range(ops_per_thread):
                mgr.prepare_outgoing_message(f"peer_worker_{tid % 3}", f"Msg {i} from sender {tid}")
        except Exception as exc:
            errors.append(exc)

    def worker_receiver(tid: int) -> None:
        try:
            for i in range(ops_per_thread):
                msg = {
                    "type": "CHAT",
                    "sender_id": f"peer_external_{tid}",
                    "content": f"Incoming {i}",
                    "msg_id": f"msg_th_{tid}_{i}",
                }
                mgr.on_message_received(msg)
        except Exception as exc:
            errors.append(exc)

    def worker_reader(tid: int) -> None:
        try:
            for _ in range(ops_per_thread):
                mgr.get_history(f"peer_worker_{tid % 3}")
                mgr.get_all_unread_counts()
                mgr.open_conversation(f"peer_worker_{tid % 3}")
                mgr.leave_conversation()
        except Exception as exc:
            errors.append(exc)

    threads: list[threading.Thread] = []
    for t_idx in range(thread_count):
        target_fn = [worker_sender, worker_receiver, worker_reader][t_idx % 3]
        t = threading.Thread(target=target_fn, args=(t_idx,), daemon=True)
        threads.append(t)
        t.start()

    for t in threads:
        t.join(timeout=5.0)

    assert len(errors) == 0, f"Đã có lỗi xảy ra trong quá trình kiểm thử đa luồng: {errors}"

    # Kiểm tra clear_conversation
    mgr.clear_conversation("peer_alice")
    assert len(mgr.get_history("peer_alice")) == 0
    assert mgr.get_unread_count("peer_alice") == 0

    print("=== TẤT CẢ CÁC BỘ KIỂM THỬ TỰ ĐỘNG CỦA ChatManager ĐÃ VƯỢT QUA XUẤT SẮC ===")
