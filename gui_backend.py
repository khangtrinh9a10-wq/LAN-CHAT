"""Cầu nối Qt và backend LAN Chat. GUI chỉ đọc snapshot và nhận sự kiện."""

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
import queue
import threading
import time
import uuid

from PySide6.QtCore import QObject, QTimer, QSize, Qt, Signal
from PySide6.QtGui import QImage, QImageReader
from pathlib import Path

from app import ChatApp
from group_chat import GROUP_INVITE_TIMEOUT

Conversation = tuple[str, str]


@dataclass
class Invitation:
    room_id: str
    name: str
    inviter_id: str
    deadline: float
    answer: threading.Event = field(default_factory=threading.Event)
    reason: str | None = "expired"


class GuiBackend(QObject):
    event = Signal(dict)
    snapshot = Signal(dict)
    busy = Signal(bool)
    error = Signal(str)
    stopped = Signal()
    thumbnail = Signal(str, QImage)

    def __init__(self, name: str, port: int, broadcast: str, downloads_dir: str, *, profile_dir=None) -> None:
        super().__init__()
        self.chat = ChatApp(name, port, broadcast, downloads_dir=downloads_dir,
                            auto_download_files=False, invite_decision=self._decide_invite,
                            profile_dir=profile_dir)
        self._commands = ThreadPoolExecutor(max_workers=1, thread_name_prefix="GUI-command")
        self._reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="GUI-snapshot")
        self._previews = ThreadPoolExecutor(max_workers=1, thread_name_prefix="GUI-thumbnail")
        self._activity_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="GUI-activity")
        self._activity_job = None
        self._activity_latest = {}
        self._thumbnail_jobs = {}
        self._jobs = []
        self._read_job: Future | None = None
        self._shutdown_job: Future | None = None
        self._invite_lock = threading.Lock()
        self._invites: dict[str, Invitation] = {}
        self._auto_accept_invites = True
        self._closing = False
        self._ready = False
        self._view: Conversation | None = None
        self._revision = 0
        self._limit = 80
        self._next_poll = 0.0
        self._timer = QTimer(self, interval=60)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def start(self) -> None:
        self.submit("Khởi động LAN", self.chat.start, done=self._started)

    def _started(self, _) -> None:
        self._ready = True
        self.event.emit({"event": "READY", "broadcast": self.chat.discovery.broadcast_ip})

    def submit(self, label, function, *args, done=None, failed=None, **kwargs) -> None:
        """Đưa tác vụ I/O lên worker và trả kết quả trong luồng Qt."""
        if self._closing:
            return
        self._jobs.append((self._commands.submit(function, *args, **kwargs), label, done, failed))
        self.busy.emit(True)

    def view(self, conversation: Conversation | None, limit: int = 80) -> None:
        # Chỉ cập nhật trạng thái đọc dưới lock; không thực hiện I/O ở Qt thread.
        if conversation != self._view:
            if conversation is not None and conversation[0] == "peer":
                self.chat.focus_private(conversation[1], include_history=False)
            elif conversation is not None and self.chat.group_manager.get_room(conversation[1]):
                try:
                    self.chat.open_group(conversation[1], show_history=False)
                except ValueError:
                    self.chat.focus_private(None)
            else:
                self.chat.focus_private(None)
        self._view = conversation
        self._limit = limit
        self._revision += 1
        self._next_poll = 0.0

    def activate(self, conversation: Conversation) -> None:
        kind, item_id = conversation
        if kind == "group" and self.chat.group_manager.get_room(item_id) is not None:
            self.chat.open_group(item_id, show_history=False)
        elif kind == "peer" and (item_id in self.chat.connected_peer_ids()
                                 or self.chat.registry.get_peer(item_id)):
            self.chat.select_peer(item_id, show_history=False)
        else:
            self.chat.focus_private(item_id if kind == "peer" else None, include_history=False)

    def back(self) -> Conversation | None:
        """Thực hiện /back giống CLI và trả về màn hình sau thao tác."""
        if self.chat.get_active_group():
            self.chat.back_group()
        else:
            self.chat.back()
        peer_id = self.chat.chat_manager.get_active_conversation()
        return ("peer", peer_id) if peer_id else None

    def _read_snapshot(self, view: Conversation | None, limit: int, revision: int) -> dict:
        chat = self.chat
        active_group = chat.get_active_group()
        active_peer = chat.chat_manager.get_active_conversation()
        peers = chat.registry.get_online_peers()
        connected = chat.connected_peer_ids()
        rooms = chat.group_manager.list_rooms(include_history=False)
        for room in rooms:
            try:
                room["unread"] = chat.get_group_unread_count(room["group_id"])
            except ValueError:
                room["unread"] = 0

        history = []
        if view is not None:
            kind, item_id = view
            if kind == "group":
                try:
                    _, history = chat.get_group_history(item_id)
                except ValueError:
                    pass  # Phòng có thể đóng đồng thời khi lấy snapshot.
            else:
                history = chat.chat_manager.get_history(item_id)

        selected_history = []
        for record in history[-limit:]:
            record["display"] = chat.chat_manager.history_content(record)
            selected_history.append(record)
        return {"known_peers": chat.chat_manager.get_known_peers(),
                "previews": chat.chat_manager.get_previews(), "view": view, "limit": limit, "revision": revision, "peers": peers, "rooms": rooms, "connected": connected,
                "active": ("group", active_group) if active_group else
                          ("peer", active_peer) if active_peer else None,
                "unread": chat.chat_manager.get_all_unread_counts(),
                "messages": selected_history, "history_size": len(history)}

    def post_activity(self, conversation, active: bool, msg_ids) -> None:
        """GUI: gộp trạng thái mới nhất, tránh xếp nhiều thao tác soạn tin cũ."""
        if not self._closing and conversation is not None:
            self._activity_latest[conversation] = active, list(msg_ids)

    def request_preview(self, path: str) -> None:
        """GUI: giải mã ảnh trên snapshot worker và trả QImage về Qt thread."""
        if (self._closing or path in self._thumbnail_jobs or len(self._thumbnail_jobs) >= 32
                or Path(path).suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")):
            return
        self._thumbnail_jobs[path] = self._previews.submit(self._read_thumbnail, path)

    @staticmethod
    def _read_thumbnail(path):
        """GUI: giới hạn kích thước ảnh giải mã để giữ bộ nhớ và giao diện ổn định."""
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        size = reader.size()
        if not size.isValid() or size.width() * size.height() > 40_000_000:
            return QImage()
        reader.setScaledSize(size.scaled(QSize(240, 180), Qt.AspectRatioMode.KeepAspectRatio))
        return reader.read()

    def set_auto_accept_invites(self, enabled: bool) -> None:
        """Chọn tự nhận lời mời như CLI hoặc phản hồi thủ công."""
        with self._invite_lock:
            self._auto_accept_invites = bool(enabled)
            if enabled:
                for invitation in self._invites.values():
                    if not invitation.answer.is_set() and time.monotonic() < invitation.deadline:
                        invitation.reason = None
                        invitation.answer.set()

    def _decide_invite(self, message: dict) -> str | None:
        """Đợi phản hồi từ GUI trong worker bắt tay GROUP_INVITE."""
        with self._invite_lock:
            if self._closing:
                return "offline"
            if self._auto_accept_invites:
                return None
        request_id = uuid.uuid4().hex
        timeout = GROUP_INVITE_TIMEOUT - 4
        invitation = Invitation(message["group_id"], message["group_name"],
                                message["peer_id"], time.monotonic() + timeout)
        with self._invite_lock:
            if self._closing:
                return "offline"
            if self._auto_accept_invites:
                return None
            self._invites[request_id] = invitation
            self.chat.ui_queue.put({"event": "INVITE_REQUEST", "id": request_id,
                                    "invitation": invitation})
        invitation.answer.wait(timeout)
        with self._invite_lock:
            self._invites.pop(request_id, None)
        self.chat.ui_queue.put({"event": "INVITE_RESOLVED", "id": request_id,
                                "reason": invitation.reason})
        return invitation.reason

    def answer_invite(self, request_id: str, accepted: bool) -> bool:
        with self._invite_lock:
            invitation = self._invites.get(request_id)
            if invitation is None or invitation.answer.is_set() or time.monotonic() >= invitation.deadline:
                return False
            invitation.reason = None if accepted else "declined"
            invitation.answer.set()
            return True

    def _tick(self) -> None:
        if self._closing:
            if self._shutdown_job is not None and self._shutdown_job.done():
                self._timer.stop()
                self._commands.shutdown(wait=False)
                self._reader.shutdown(wait=False, cancel_futures=True)
                self.stopped.emit()
            return
        # Mỗi chuyển trạng thái đã quan sát làm snapshot đang đọc mất hiệu lực.
        structural_events = {"PEER_PRESENCE", "TCP_STATE", "PEER_DISCONNECTED", "PRIVATE_HISTORY_SYNC", "MESSAGE_READ"}
        for _ in range(160):
            try:
                item = self.chat.ui_queue.get_nowait()
            except queue.Empty:
                break
            if item["event"] in structural_events or (
                item["event"] == "GROUP_EVENT" and item["action"] in
                ("created", "invited", "joined", "left", "disconnected", "closed")
            ):
                self._revision += 1
                self._next_poll = 0.0
            self.event.emit(item)
        if self._activity_job is None or self._activity_job.done():
            if self._activity_job is not None:
                try:
                    self._activity_job.result()
                except (OSError, ValueError):
                    pass
                self._activity_job = None
            if self._ready and self._activity_latest:
                conversation = next(iter(self._activity_latest))
                active, ids = self._activity_latest.pop(conversation)
                self._activity_job = self._activity_worker.submit(self.chat.publish_activity, conversation, active, ids)
        for path, job in list(self._thumbnail_jobs.items()):
            if job.done():
                del self._thumbnail_jobs[path]
                try:
                    self.thumbnail.emit(path, job.result())
                except (OSError, ValueError):
                    pass
        pending_jobs, self._jobs = self._jobs, []
        finished = False
        for job, label, done, failed in pending_jobs:
            if not job.done():
                self._jobs.append((job, label, done, failed))
                continue
            finished = True
            try:
                result = job.result()
            except Exception as exc:
                if failed is not None:
                    failed()
                if not getattr(exc, "reported_to_ui", False):
                    self.error.emit(f"{label} · {exc}")
            else:
                if done is not None:
                    done(result)
        if finished:
            self.busy.emit(bool(self._jobs))
            self._next_poll = 0.0

        if self._read_job is not None and self._read_job.done():
            try:
                state = self._read_job.result()
                if (state["view"] == self._view and state["limit"] == self._limit
                        and state["revision"] == self._revision):
                    self.snapshot.emit(state)
            except Exception as exc:
                self.error.emit(f"Không đọc được hội thoại · {exc}")
            self._read_job = None
        now = time.monotonic()
        if self._ready and self._read_job is None and now >= self._next_poll:
            self._read_job = self._reader.submit(self._read_snapshot, self._view, self._limit, self._revision)
            self._next_poll = now + 0.22

    def shutdown(self) -> None:
        """Hủy lời mời đang chờ và đóng backend ngoài luồng giao diện."""
        with self._invite_lock:
            if self._closing:
                return
            self._closing = True
            for invitation in self._invites.values():
                if not invitation.answer.is_set():
                    invitation.reason = "offline"
                    invitation.answer.set()
        for job, *_ in self._jobs:
            job.cancel()
        self._reader.submit(self.chat.group_manager.cancel_pending_invites)
        self._shutdown_job = self._commands.submit(self._stop_backend)

    def _stop_backend(self):
        self._activity_worker.shutdown(wait=True, cancel_futures=True)
        self._previews.shutdown(wait=True, cancel_futures=True)
        self.chat.stop()
