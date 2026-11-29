"""Đồng bộ snapshot lịch sử riêng trên TCPWriter của một phiên chat."""

import json
import threading
import time
import uuid

from lan_chat.protocol import (MAX_PRIVATE_HISTORY_SIZE, TYPE_CHAT_HISTORY, build_private_history_chunks,
                      validate_private_history, validate_tcp_message)
from lan_chat.network.tcp_transport import SendQueueFull

HISTORY_WRITE_TIMEOUT = 5.0


class PrivateHistorySync:
    def __init__(self, manager, session, writer, stop, on_event):
        """Cả hai: giữ trạng thái đồng bộ riêng cho từng socket đã bắt tay."""
        self.manager, self.session, self.writer = manager, session, writer
        self.stop, self.on_event = stop, on_event
        self._lock = threading.Lock()
        self._parts = []
        self._size = 0
        self._sync_id = None
        self._finished = False
        self._cancelled = False

    def _write(self, message):
        """Cả hai: chờ từng chunk được ghi, nhường hàng đợi cho chat và heartbeat."""
        deadline = time.monotonic() + HISTORY_WRITE_TIMEOUT
        done, outcome = threading.Event(), []
        while not self.stop.is_set() and not self.session.closed.is_set():
            try:
                self.writer.send(message, done, result=outcome.append)
                break
            except SendQueueFull:
                if time.monotonic() >= deadline:
                    raise TimeoutError("TX Queue đầy khi đồng bộ lịch sử")
                self.session.closed.wait(0.05)
        else:
            raise OSError("Phiên đóng khi đồng bộ lịch sử")
        while not done.wait(0.05):
            if self.stop.is_set() or self.session.closed.is_set():
                raise OSError("Phiên đóng khi đồng bộ lịch sử")
            if time.monotonic() >= deadline:
                raise TimeoutError("Ghi lịch sử TCP quá thời gian chờ")
        if not outcome or outcome[0] is not None:
            raise OSError(outcome[0] if outcome else "Không ghi được chunk lịch sử")

    def send_history(self):
        """Cả hai: gửi snapshot trên worker, giới hạn một chunk đang chờ ghi."""
        sync_id = uuid.uuid4().hex
        try:
            history = self.manager.export_private_history(self.session.peer_id)
            for frame in build_private_history_chunks(self.manager.self_peer_id,
                                                      self.session.peer_id, sync_id, history):
                self._write(frame)
        except (OSError, ValueError, UnicodeError) as exc:
            if not self.stop.is_set() and not self.session.closed.is_set():
                self.on_event("failed", direction="send", reason=str(exc))
                # Cho bên kia giải phóng snapshot dở dang mà vẫn tiếp tục chat.
                error = {"type": TYPE_CHAT_HISTORY, "peer_id": self.manager.self_peer_id,
                         "recipient_id": self.session.peer_id, "sync_id": sync_id,
                         "sequence": 0, "final": True, "data": "[]", "error": str(exc)[:512]}
                try:
                    self._write(validate_tcp_message(error))
                except (OSError, ValueError):
                    pass

    def receive(self, message):
        """Cả hai: ráp snapshot đủ và hợp lệ rồi ghép vào lịch sử cục bộ."""
        validate_tcp_message(message)
        if (message["peer_id"] != self.session.peer_id
                or message["recipient_id"] != self.manager.self_peer_id):
            raise ValueError("Lịch sử không thuộc phiên chat riêng này")
        with self._lock:
            if self._cancelled or self.session.closed.is_set():
                return
            if self._finished and message.get("error"):
                return
            if self._finished:
                raise ValueError("Phiên đã nhận xong lịch sử riêng")
            if self._sync_id is not None and self._sync_id != message["sync_id"]:
                raise ValueError("sync_id lịch sử riêng không khớp")
            if message.get("error"):
                self._parts.clear()
                self._size = 0
                self._finished = True
                self.on_event("failed", direction="receive", reason=message["error"])
                return
            if message["sequence"] != len(self._parts):
                raise ValueError("Thứ tự chunk lịch sử riêng không hợp lệ")
            self._sync_id = message["sync_id"]
            self._size += len(message["data"])
            if self._size > MAX_PRIVATE_HISTORY_SIZE:
                raise ValueError("Lịch sử riêng vượt giới hạn 64 MiB")
            self._parts.append(message["data"])
            if not message["final"]:
                return
            history = validate_private_history(json.loads("".join(self._parts)),
                                               self.manager.self_peer_id, self.session.peer_id)
            count = self.manager.merge_private_history(self.session.peer_id, history)
            self._parts.clear()
            self._size = 0
            self._finished = True
            self.on_event("synced", direction="receive", count=count)

    def cancel(self):
        """Cả hai: bỏ snapshot chưa hoàn tất khi socket đóng, giữ lịch sử đã lưu."""
        with self._lock:
            self._cancelled = True
            self._parts.clear()
            self._size = 0
