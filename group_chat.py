"""Phòng chat nhóm dạng host chuyển tiếp qua các kết nối TCP riêng."""

import json
import socket
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable

from peer_registry import PeerRegistry
from protocol import (GROUP_MESSAGE_TYPES, TYPE_GROUP_CHAT, TYPE_GROUP_CLOSE, TYPE_GROUP_DECLINE,
                      TYPE_GROUP_INVITE, TYPE_GROUP_JOIN, TYPE_GROUP_LEAVE,
                      TYPE_GROUP_MEMBERS, TYPE_GROUP_FILE_ANNOUNCE, TYPE_GROUP_HISTORY, build_group_message,
                      build_group_history_chunks, validate_group_history,
                      describe_file, recv_frame, validate_file_announcement, validate_tcp_message)
from tcp_transport import (TCP_CLOSE_GRACE, ChatSession, TCPHeartbeat, TCPWriter,
                           close_connection, connect_to_peer, send_message)

GROUP_HANDSHAKE_TIMEOUT = 5.0
GROUP_INVITE_TIMEOUT = 35.0


@dataclass(eq=False)
class GroupLink(ChatSession):
    """Một đầu TCP nối host với một thành viên của nhóm."""

    direction: str = "group"
    writer: TCPWriter | None = field(default=None, init=False)

    def enqueue(self, message: dict, done: threading.Event | None = None) -> None:
        if self.writer is None or self.closed.is_set():
            raise OSError("Kết nối nhóm không sẵn sàng")
        self.writer.send(message, done)

    def close(self) -> None:
        """Đóng socket và đánh thức receiver đang chờ."""
        super().close()
        if self.writer is not None:
            self.writer.stop()


@dataclass(eq=False)
class GroupRoom:
    """Trạng thái nhóm cục bộ, được bảo vệ bằng một lock riêng."""

    group_id: str
    name: str
    host_id: str
    self_id: str
    links: dict[str, GroupLink] = field(default_factory=dict)
    members: set[str] = field(default_factory=set)
    history: list[dict] = field(default_factory=list)
    seen_ids: set[str] = field(default_factory=set)
    seen_files: set[tuple[str, str]] = field(default_factory=set)
    pending_invites: set[str] = field(default_factory=set)
    members_initialized: bool = False
    history_synced: bool = False
    history_parts: list[str] = field(default_factory=list)
    lock: threading.RLock = field(default_factory=threading.RLock)

    @property
    def is_host(self) -> bool:
        """Cho biết peer hiện tại có phải host chuyển tiếp hay không."""
        return self.host_id == self.self_id

    def snapshot(self, *, include_history: bool = True) -> dict:
        """Lấy bản sao thông tin nhóm để hiển thị an toàn giữa các thread."""
        with self.lock:
            state = {"group_id": self.group_id, "name": self.name,
                     "host_id": self.host_id, "members": sorted(self.members),
                     "history_synced": self.history_synced}
            if include_history:
                state["history"] = [dict(item) for item in self.history]
            return state


class GroupChatManager:
    """Quản lý các phòng nhóm độc lập với phòng Private Chat."""

    def __init__(self, self_id: str, registry: PeerRegistry,
                 on_event: Callable[[str, GroupRoom, dict | None], None],
                 *, invite_decision: Callable[[dict], str | None] | None = None) -> None:
        """Lưu danh tính, registry và callback giao diện."""
        self.self_id = self_id
        self.registry = registry
        self.on_event = on_event
        self.invite_decision = invite_decision
        self._rooms: dict[str, GroupRoom] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._cancel_invites = threading.Event()
        self._invite_sockets: set[socket.socket] = set()
        self._threads: list[threading.Thread] = []

    def get_room(self, group_id: str) -> GroupRoom | None:
        """Lấy phòng theo ID; nội dung phòng dùng lock riêng."""
        with self._lock:
            return self._rooms.get(group_id)

    def list_rooms(self, *, include_history: bool = True) -> list[dict]:
        """Trả về bản sao danh sách phòng nhóm để hiển thị."""
        with self._lock:
            rooms = list(self._rooms.values())
        return [room.snapshot(include_history=include_history) for room in rooms]

    def create_group(self, name: str, peer_ids: list[str]) -> GroupRoom:
        """Host: mời nhiều peer đồng thời, mỗi peer qua một TCP socket."""
        if not name.strip():
            raise ValueError("Tên nhóm không được rỗng")
        targets = list(dict.fromkeys(peer_ids))
        if len(targets) < 2 or self.self_id in targets:
            raise ValueError("Nhóm cần ít nhất hai peer khác nhau ngoài bạn")
        peers = self._lookup_peers(targets)

        room = GroupRoom(uuid.uuid4().hex, name.strip(), self.self_id, self.self_id)
        room.members.add(self.self_id)
        room.members_initialized = room.history_synced = True
        with self._lock:
            self._rooms[room.group_id] = room
        workers = self._start_invites(room, peers)
        deadline = time.monotonic() + GROUP_INVITE_TIMEOUT + 2 * GROUP_HANDSHAKE_TIMEOUT + 1
        for worker in workers:
            worker.join(timeout=max(0, deadline - time.monotonic()))
        with room.lock:
            joined = len(room.links)
        if joined == 0:
            with self._lock:
                self._rooms.pop(room.group_id, None)
            raise OSError("Không peer nào tham gia được phòng nhóm")
        self._broadcast_members(room)
        self._notify("created", room)
        return room

    def invite_peers(self, group_id: str, peer_ids: list[str]) -> None:
        """Host: mời thêm người vào phòng đã có."""
        room = self.get_room(group_id)
        if room is None or not room.is_host:
            raise ValueError("Chỉ host của phòng đang mở mới có thể mời thêm người")
        if not self._start_invites(room, self._lookup_peers(dict.fromkeys(peer_ids))):
            raise ValueError("Các peer đã ở trong phòng hoặc đang được mời")

    def _lookup_peers(self, targets) -> list[dict]:
        peers = []
        for peer_id in targets:
            peer = self.registry.get_peer(peer_id)
            if peer is None:
                raise ValueError(f"Peer {peer_id} hiện không có trong danh sách LAN")
            peers.append(peer)
        return peers

    def _start_invites(self, room: GroupRoom, peers: list[dict]) -> list[threading.Thread]:
        workers = []
        for peer in peers:
            peer_id = peer["peer_id"]
            with room.lock:
                if peer_id in room.members or peer_id in room.pending_invites:
                    continue
                room.pending_invites.add(peer_id)
            worker = threading.Thread(target=self._invite_peer, args=(room, peer),
                                      name="GROUP-invite", daemon=True)
            self._start_worker(worker)
            workers.append(worker)
        return workers

    def _invite_peer(self, room: GroupRoom, peer: dict) -> None:
        """Host: bắt tay GROUP_INVITE/GROUP_JOIN với một thành viên."""
        conn = None
        link = None
        joined = False
        try:
            if self._cancel_invites.is_set():
                return
            conn = connect_to_peer(peer["ip"], peer["tcp_port"])
            with self._lock:
                if self._cancel_invites.is_set():
                    return
                self._invite_sockets.add(conn)
            conn.settimeout(GROUP_HANDSHAKE_TIMEOUT)
            send_message(conn, build_group_message(TYPE_GROUP_INVITE,
                         room.group_id, self.self_id, group_name=room.name))
            conn.settimeout(GROUP_INVITE_TIMEOUT)
            reply = recv_frame(conn)
            if reply is None:
                raise EOFError("Peer đóng trước GROUP_JOIN")
            validate_tcp_message(reply)
            if reply["type"] == TYPE_GROUP_DECLINE:
                raise ValueError(f"Peer từ chối: {reply['reason']}")
            if (reply["type"] != TYPE_GROUP_JOIN or
                    reply["group_id"] != room.group_id or
                    reply["peer_id"] != peer["peer_id"]):
                raise ValueError("GROUP_JOIN không khớp peer được mời")
            conn.settimeout(None)
            link = GroupLink(peer["peer_id"], conn)
            with room.lock:
                with self._lock:
                    if self._cancel_invites.is_set() or self._rooms.get(room.group_id) is not room:
                        raise OSError("Phòng nhóm đã đóng")
                    self._invite_sockets.discard(conn)
                self._attach_io(room, link)
                # Chụp mốc lịch sử và đăng ký link trong cùng lock với fan-out tin mới.
                history = [dict(record) for record in room.history]
                room.links[link.peer_id] = link
                room.members.add(link.peer_id)
                joined = True
            self._start_receiver(room, link)
            self._broadcast_members(room)
            self._send_history(room, link, history)
            self._notify("invite_accepted", room, {"peer_id": link.peer_id})
        except (OSError, EOFError, ValueError, UnicodeError) as exc:
            if joined:
                self._drop_link(room, link, str(exc))
            self._notify("invite_failed", room,
                         {"peer_id": peer["peer_id"], "reason": str(exc)})
        finally:
            with room.lock:
                room.pending_invites.discard(peer["peer_id"])
            with self._lock:
                self._invite_sockets.discard(conn)
            if not joined and conn is not None:
                close_connection(conn)

    def accept_invite(self, conn: socket.socket, opening: dict,
                      *, history: list[dict] | None = None) -> bool:
        """Member: nhận lời mời trên socket mới và mở receiver nhóm riêng."""
        validate_tcp_message(opening)
        if opening["type"] != TYPE_GROUP_INVITE:
            raise ValueError("Frame đầu tiên phải là GROUP_INVITE")
        group_id, host_id = opening["group_id"], opening["peer_id"]
        with self._lock:
            allowed = (not self._stop.is_set() and host_id != self.self_id
                       and group_id not in self._rooms)
        if not allowed:
            send_message(conn, build_group_message(TYPE_GROUP_DECLINE,
                         group_id, self.self_id, reason="duplicate"))
            return False

        if self.invite_decision is not None:
            reason = self.invite_decision(dict(opening))
            if reason is not None:
                send_message(conn, build_group_message(TYPE_GROUP_DECLINE,
                             group_id, self.self_id, reason=reason))
                return False

        room = GroupRoom(group_id, opening["group_name"], host_id, self.self_id)
        room.members.update((host_id, self.self_id))
        if history:
            self._merge_history(room, validate_group_history(history, group_id))
        link = GroupLink(host_id, conn)
        with room.lock:
            room.links[host_id] = link
        with self._lock:
            duplicate = group_id in self._rooms or self._stop.is_set()
            if not duplicate:
                self._rooms[group_id] = room
        if duplicate:
            send_message(conn, build_group_message(TYPE_GROUP_DECLINE,
                         group_id, self.self_id, reason="duplicate"))
            return False
        try:
            with room.lock:
                if self._stop.is_set():
                    raise OSError("Ứng dụng đang dừng")
                send_message(conn, build_group_message(TYPE_GROUP_JOIN, group_id, self.self_id))
                conn.settimeout(None)
                self._attach_io(room, link)
            # Phát invited trước để GUI khôi phục phòng đang xem trước khi nhận tin.
            self._notify("invited", room)
            self._start_receiver(room, link)
        except (OSError, ValueError):
            with self._lock:
                self._rooms.pop(group_id, None)
            raise
        return True

    def send_chat(self, group_id: str, content: str) -> dict:
        """Cả hai: gửi CHAT nhóm; host phát tới từng thành viên."""
        room = self.get_room(group_id)
        if room is None:
            raise ValueError("Không tìm thấy phòng nhóm")
        message = build_group_message(TYPE_GROUP_CHAT, group_id, self.self_id,
                                      content=content, msg_id=uuid.uuid4().hex)
        with room.lock:
            self._record(room, message)
            self._fan_out(room, message)
        self._notify("sent", room, message)
        return message

    def _fan_out(self, room: GroupRoom, message: dict | None = None,
                 exclude_peer: str | None = None) -> int:
        """Đưa frame vào hàng đợi riêng của mỗi link, không chờ sendall()."""
        rejected = []
        with room.lock:
            if message is None:
                message = build_group_message(TYPE_GROUP_MEMBERS, room.group_id,
                                              self.self_id, members=sorted(room.members))
            sent = 0
            for peer_id, link in room.links.items():
                if peer_id == exclude_peer:
                    continue
                try:
                    link.enqueue(message)
                    sent += 1
                except OSError as exc:
                    rejected.append((link, str(exc)))
        for link, reason in rejected:
            self._drop_link(room, link, reason, update_members=False)
        if rejected and room.is_host:
            self._broadcast_members(room)
        return sent

    def file_sender_ip(self, group_id: str) -> str:
        """Lấy IPv4 của giao diện đang dùng để kết nối với nhóm."""
        room = self.get_room(group_id)
        if room is None:
            raise ValueError("Không tìm thấy phòng nhóm")
        with room.lock:
            link = next((link for link in room.links.values() if not link.closed.is_set()), None)
        if link is None:
            raise OSError("Nhóm không còn kết nối để chia sẻ tệp")
        return link.conn.getsockname()[0]

    def send_file_announcement(self, message: dict) -> None:
        """Đưa metadata vào hàng đợi nhóm và ghi lịch sử khi có link tiếp nhận."""
        validate_file_announcement(message)
        if message["type"] != TYPE_GROUP_FILE_ANNOUNCE or message["sender_id"] != self.self_id:
            raise ValueError("Thông báo chia sẻ tệp nhóm không hợp lệ")
        room = self.get_room(message["group_id"])
        if room is None:
            raise ValueError("Phòng nhóm đã đóng")
        with room.lock:
            if not self._fan_out(room, message):
                raise OSError("Không gửi được thông báo tệp tới nhóm")
            self._record(room, message)

    def _broadcast_members(self, room: GroupRoom) -> None:
        """Host: công bố danh sách thành viên mới cho cả nhóm."""
        self._fan_out(room)
        self._notify("members", room)

    def _record(self, room: GroupRoom, message: dict) -> bool:
        """Lưu một tin theo msg_id, bỏ qua bản sao nhận lặp."""
        with room.lock:
            if message["type"] == TYPE_GROUP_FILE_ANNOUNCE:
                metadata = message["file_metadata"]
                key = (message["sender_id"], metadata["transfer_id"])
                if key in room.seen_files:
                    return False
                room.seen_files.add(key)
                room.history.append({"type": TYPE_GROUP_FILE_ANNOUNCE, "group_id": room.group_id,
                                     "sender_id": key[0], "transfer_id": key[1],
                                     "content": describe_file(metadata), "timestamp": time.time()})
                return True
            if message["msg_id"] in room.seen_ids:
                return False
            room.seen_ids.add(message["msg_id"])
            room.history.append(dict(message, timestamp=time.time()))
        return True

    def _send_history(self, room: GroupRoom, link: GroupLink, history: list[dict]) -> None:
        """Host: gửi từng phần trên worker mời, không làm đầy TX Queue bằng lịch sử."""
        for frame in build_group_history_chunks(room.group_id, self.self_id, history):
            done = threading.Event()
            link.enqueue(frame, done)
            if not done.wait(GROUP_HANDSHAKE_TIMEOUT) or link.closed.is_set():
                raise OSError("Không đồng bộ được lịch sử nhóm")

    def _merge_history(self, room: GroupRoom, history: list[dict]) -> None:
        """Member: ghép lịch sử host với bản lưu cũ và tin đến trực tiếp, bỏ bản trùng."""
        with room.lock:
            records, seen_ids, seen_files = [], set(), set()
            for record in history + room.history:
                if record["type"] == TYPE_GROUP_FILE_ANNOUNCE:
                    key = (record["sender_id"], record["transfer_id"])
                    if key in seen_files:
                        continue
                    seen_files.add(key)
                else:
                    if record["msg_id"] in seen_ids:
                        continue
                    seen_ids.add(record["msg_id"])
                records.append(dict(record))
            room.history, room.seen_ids, room.seen_files = records, seen_ids, seen_files

    def _receive_history(self, room: GroupRoom, link: GroupLink, message: dict) -> None:
        """Member: ráp frame theo thứ tự, chỉ cập nhật lịch sử khi nhận đủ snapshot."""
        if room.is_host or link.peer_id != room.host_id or message["peer_id"] != room.host_id:
            raise ValueError("Chỉ host được đồng bộ lịch sử")
        with room.lock:
            if room.history_synced or message["sequence"] != len(room.history_parts):
                raise ValueError("Thứ tự frame lịch sử không hợp lệ")
            room.history_parts.append(message["data"])
            if not message["final"]:
                return
            history = validate_group_history(json.loads("".join(room.history_parts)), room.group_id)
            self._merge_history(room, history)
            room.history_parts.clear()
            room.history_synced = True
        # Lịch sử cũ không phát lại sự kiện message/file, không tăng unread hay tải lại tệp.
        self._notify("history_synced", room, {"count": len(history)})

    def _start_receiver(self, room: GroupRoom, link: GroupLink) -> None:
        """Tạo một receiver thread cho mỗi kết nối của phòng nhóm."""
        worker = threading.Thread(target=self._receive_loop, args=(room, link),
                                  name="GROUP-receiver", daemon=True)
        self._start_worker(worker)

    def _attach_io(self, room: GroupRoom, link: GroupLink) -> None:
        """Tạo writer và heartbeat riêng cho một kết nối đã bắt tay."""
        def failed(exc: Exception, count: int, fatal: bool) -> None:
            reason = f"Gửi thất bại {count} frame tới {link.peer_id}: {exc}" if count else str(exc)
            if fatal:
                self._drop_link(room, link, reason)
            elif not self._stop.is_set() and not link.closed.is_set():
                self._notify("error", room, {"peer_id": link.peer_id, "reason": reason})

        link.writer = TCPWriter(link.send, failed, "GROUP-TX")
        link.heartbeat = TCPHeartbeat(
            link.enqueue, lambda exc: self._drop_link(room, link, str(exc)), "GROUP-heartbeat"
        )
        link.heartbeat.thread.start()

    def probe_peer(self, peer_id: str) -> None:
        """Kiểm tra các link TCP trực tiếp khi không còn nhận được HELLO."""
        with self._lock:
            rooms = list(self._rooms.values())
        for room in rooms:
            with room.lock:
                link = room.links.get(peer_id)
            if link is not None and link.heartbeat is not None:
                link.heartbeat.probe()

    def _start_worker(self, worker: threading.Thread) -> None:
        """Lưu worker dưới lock trước khi chạy."""
        with self._lock:
            self._threads[:] = [active for active in self._threads if active.is_alive()]
            self._threads.append(worker)
            worker.start()

    def _receive_loop(self, room: GroupRoom, link: GroupLink) -> None:
        """Nhận các frame của một thành viên và xử lý theo vai trò."""
        try:
            while not self._stop.is_set() and not link.closed.is_set():
                message = recv_frame(link.conn)
                if message is None:
                    break
                validate_tcp_message(message)
                if link.heartbeat is not None and link.heartbeat.handle(message):
                    continue
                if message["type"] not in GROUP_MESSAGE_TYPES:
                    raise ValueError("Socket nhóm nhận message riêng tư")
                if message["group_id"] != room.group_id:
                    raise ValueError("group_id không khớp socket")
                if not self._handle_message(room, link, message):
                    break
        except (OSError, EOFError, ValueError, UnicodeError) as exc:
            if not self._stop.is_set() and not link.closed.is_set():
                self._notify("error", room, {"reason": str(exc)})
        finally:
            self._drop_link(room, link)

    def _handle_message(self, room: GroupRoom, link: GroupLink,
                        message: dict) -> bool:
        """Xác minh người gửi, lưu CHAT và chuyển tiếp khi là host."""
        message_type = message["type"]
        if message_type in (TYPE_GROUP_CHAT, TYPE_GROUP_FILE_ANNOUNCE):
            sender_id = message["sender_id"]
            if room.is_host and sender_id != link.peer_id:
                raise ValueError("sender_id không khớp kết nối thành viên")
            if not room.is_host and link.peer_id != room.host_id:
                raise ValueError("Tin nhóm không đến từ host")
            is_file = message_type == TYPE_GROUP_FILE_ANNOUNCE
            if is_file and room.is_host:
                # Host dùng IP thật của kết nối gửi lời mời chia sẻ.
                metadata = dict(message["file_metadata"], sender_ip=link.conn.getpeername()[0])
                message = dict(message, file_metadata=metadata)
            with room.lock:
                recorded = self._record(room, message)
                if recorded and room.is_host:
                    self._fan_out(room, message, exclude_peer=link.peer_id)
            if recorded:
                self._notify("file" if is_file else "message", room, message)
        elif message_type == TYPE_GROUP_HISTORY:
            self._receive_history(room, link, message)
        elif message_type == TYPE_GROUP_MEMBERS and not room.is_host:
            if link.peer_id != room.host_id or message["peer_id"] != room.host_id:
                raise ValueError("Chỉ host được cập nhật thành viên")
            members = set(message["members"])
            if self.self_id not in members or room.host_id not in members:
                raise ValueError("Danh sách thành viên thiếu host hoặc chính mình")
            with room.lock:
                previous = room.members if room.members_initialized else members
                joined, left = members - previous, previous - members
                room.members = members
                room.members_initialized = True
            self._notify("members", room)
            for peer_id in sorted(joined - {self.self_id}):
                self._notify("joined", room, {"peer_id": peer_id})
            for peer_id in sorted(left - {self.self_id}):
                self._notify("left", room, {"peer_id": peer_id})
        elif message_type == TYPE_GROUP_LEAVE and room.is_host:
            if message["peer_id"] != link.peer_id:
                raise ValueError("GROUP_LEAVE không khớp thành viên")
            return False
        elif message_type == TYPE_GROUP_CLOSE and not room.is_host:
            if message["peer_id"] != room.host_id:
                raise ValueError("Chỉ host được đóng nhóm")
            return False
        else:
            raise ValueError("Message nhóm không hợp lệ cho vai trò hiện tại")
        return True

    def _drop_link(self, room: GroupRoom, link: GroupLink, reason: str | None = None,
                   *, update_members: bool = True) -> None:
        """Dọn link bị ngắt, thông báo thành viên hoặc đóng nhóm khi mất host."""
        with room.lock:
            if room.links.get(link.peer_id) is not link:
                link.close()
                return
            del room.links[link.peer_id]
            room.members.discard(link.peer_id)
        discarded = link.writer.stop() if link.writer is not None else 0
        link.close()
        if discarded:
            reason = f"Gửi thất bại {discarded} frame tới {link.peer_id}: {reason or 'Kết nối đã đóng'}"
        if reason and not self._stop.is_set():
            self._notify("error", room, {"peer_id": link.peer_id, "reason": reason})
        if room.is_host:
            if update_members:
                self._broadcast_members(room)
            self._notify("left", room, {"peer_id": link.peer_id})
        else:
            with self._lock:
                if self._rooms.get(room.group_id) is room:
                    self._rooms.pop(room.group_id)
            self._notify("closed", room, {"reason": "Mất kết nối tới host"})

    def leave_group(self, group_id: str) -> None:
        """Cả hai: rời nhóm; host đóng nhóm cho mọi thành viên."""
        with self._lock:
            room = self._rooms.pop(group_id, None)
        if room is None:
            raise ValueError("Không tìm thấy phòng nhóm")
        message_type = TYPE_GROUP_CLOSE if room.is_host else TYPE_GROUP_LEAVE
        message = build_group_message(message_type, group_id, self.self_id)
        with room.lock:
            links = list(room.links.values())
            room.links.clear()
        completions = []
        for link in links:
            if link.heartbeat is not None:
                link.heartbeat.stop()
            done = threading.Event()
            try:
                link.enqueue(message, done)
            except OSError:
                link.close()
            else:
                completions.append((link, done))
        deadline = time.monotonic() + TCP_CLOSE_GRACE
        for link, done in completions:
            done.wait(max(0, deadline - time.monotonic()))
            link.close()
        self._notify("closed", room, {"left": not room.is_host})

    def stop(self) -> None:
        """Đóng mọi phòng nhóm và chờ các worker đang chạy."""
        self._stop.set()
        self.cancel_pending_invites()
        with self._lock:
            rooms = list(self._rooms.values())
            self._rooms.clear()
            workers = list(self._threads)
        for room in rooms:
            with room.lock:
                links = list(room.links.values())
                room.links.clear()
            for link in links:
                link.close()
                if link.writer is not None:
                    workers.append(link.writer.thread)
                if link.heartbeat is not None:
                    workers.append(link.heartbeat.thread)
        for worker in workers:
            if worker is not threading.current_thread():
                worker.join(timeout=GROUP_HANDSHAKE_TIMEOUT + 1)

    def cancel_pending_invites(self) -> None:
        """Hủy các bắt tay mời đang chờ khi đóng ứng dụng."""
        with self._lock:
            self._cancel_invites.set()
            sockets = list(self._invite_sockets)
            self._invite_sockets.clear()
        for conn in sockets:
            close_connection(conn)

    def _notify(self, event: str, room: GroupRoom,
                detail: dict | None = None) -> None:
        """Chuyển sự kiện nhóm cho app, ngoài các lock dữ liệu."""
        self.on_event(event, room, detail)
