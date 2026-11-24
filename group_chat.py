"""Phòng chat nhóm dạng host chuyển tiếp qua các kết nối TCP riêng."""

import socket
import threading
import uuid
from dataclasses import dataclass, field
from typing import Callable

from peer_registry import PeerRegistry
from protocol import (GROUP_MESSAGE_TYPES, TYPE_GROUP_CHAT, TYPE_GROUP_CLOSE, TYPE_GROUP_DECLINE,
                      TYPE_GROUP_INVITE, TYPE_GROUP_JOIN, TYPE_GROUP_LEAVE,
                      TYPE_GROUP_MEMBERS, TYPE_GROUP_FILE_ANNOUNCE, build_group_message,
                      describe_file, recv_frame, validate_file_announcement, validate_tcp_message)
from tcp_transport import close_connection, connect_to_peer, send_message

GROUP_HANDSHAKE_TIMEOUT = 5.0


@dataclass(eq=False)
class GroupLink:
    """Một đầu TCP nối host với một thành viên của nhóm."""

    peer_id: str
    conn: socket.socket
    send_lock: threading.Lock = field(default_factory=threading.Lock)
    closed: threading.Event = field(default_factory=threading.Event)

    def send(self, message: dict) -> None:
        """Gửi nguyên một frame dưới lock để các thread không ghi xen nhau."""
        with self.send_lock:
            if self.closed.is_set():
                raise OSError("Kết nối nhóm đã đóng")
            send_message(self.conn, message)

    def close(self) -> None:
        """Đóng socket và đánh thức receiver đang chờ."""
        if not self.closed.is_set():
            self.closed.set()
            close_connection(self.conn)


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
    lock: threading.RLock = field(default_factory=threading.RLock)

    @property
    def is_host(self) -> bool:
        """Cho biết peer hiện tại có phải host chuyển tiếp hay không."""
        return self.host_id == self.self_id

    def snapshot(self) -> dict:
        """Lấy bản sao thông tin nhóm để hiển thị an toàn giữa các thread."""
        with self.lock:
            return {"group_id": self.group_id, "name": self.name,
                    "host_id": self.host_id, "members": sorted(self.members),
                    "history": [dict(item) for item in self.history]}


class GroupChatManager:
    """Quản lý các phòng nhóm độc lập với phòng Private Chat."""

    def __init__(self, self_id: str, registry: PeerRegistry,
                 on_event: Callable[[str, GroupRoom, dict | None], None]) -> None:
        """Lưu danh tính, registry và callback giao diện."""
        self.self_id = self_id
        self.registry = registry
        self.on_event = on_event
        self._rooms: dict[str, GroupRoom] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def get_room(self, group_id: str) -> GroupRoom | None:
        """Lấy phòng theo ID; nội dung phòng dùng lock riêng."""
        with self._lock:
            return self._rooms.get(group_id)

    def list_rooms(self) -> list[dict]:
        """Trả về bản sao danh sách phòng nhóm để hiển thị."""
        with self._lock:
            rooms = list(self._rooms.values())
        return [room.snapshot() for room in rooms]

    def create_group(self, name: str, peer_ids: list[str]) -> GroupRoom:
        """Host: mời nhiều peer đồng thời, mỗi peer qua một TCP socket."""
        if not name.strip():
            raise ValueError("Tên nhóm không được rỗng")
        targets = list(dict.fromkeys(peer_ids))
        if len(targets) < 2 or self.self_id in targets:
            raise ValueError("Nhóm cần ít nhất hai peer khác nhau ngoài bạn")
        peers = []
        for peer_id in targets:
            peer = self.registry.get_peer(peer_id)
            if peer is None:
                raise ValueError(f"Không tìm thấy peer {peer_id} trong /list")
            peers.append(peer)

        room = GroupRoom(uuid.uuid4().hex, name.strip(), self.self_id, self.self_id)
        room.members.add(self.self_id)
        with self._lock:
            self._rooms[room.group_id] = room
        workers = []
        for peer in peers:
            worker = threading.Thread(target=self._invite_peer, args=(room, peer),
                                      name="GROUP-invite", daemon=True)
            self._start_worker(worker)
            workers.append(worker)
        for worker in workers:
            worker.join(timeout=2 * GROUP_HANDSHAKE_TIMEOUT + 1)
        with room.lock:
            joined = len(room.links)
        if joined == 0:
            with self._lock:
                self._rooms.pop(room.group_id, None)
            raise OSError("Không peer nào tham gia được phòng nhóm")
        self._broadcast_members(room)
        self._notify("created", room)
        return room

    def _invite_peer(self, room: GroupRoom, peer: dict) -> None:
        """Host: bắt tay GROUP_INVITE/GROUP_JOIN với một thành viên."""
        conn = None
        joined = False
        try:
            conn = connect_to_peer(peer["ip"], peer["tcp_port"])
            conn.settimeout(GROUP_HANDSHAKE_TIMEOUT)
            send_message(conn, build_group_message(TYPE_GROUP_INVITE,
                         room.group_id, self.self_id, group_name=room.name))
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
                if self._stop.is_set():
                    raise OSError("Ứng dụng đang dừng")
                room.links[link.peer_id] = link
                room.members.add(link.peer_id)
                joined = True
            self._start_receiver(room, link)
            self._broadcast_members(room)
        except (OSError, EOFError, ValueError, UnicodeError) as exc:
            self._notify("invite_failed", room,
                         {"peer_id": peer["peer_id"], "reason": str(exc)})
        finally:
            if not joined and conn is not None:
                close_connection(conn)

    def accept_invite(self, conn: socket.socket, opening: dict) -> bool:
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

        room = GroupRoom(group_id, opening["group_name"], host_id, self.self_id)
        room.members.update((host_id, self.self_id))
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
            send_message(conn, build_group_message(TYPE_GROUP_JOIN,
                         group_id, self.self_id))
            conn.settimeout(None)
            self._start_receiver(room, link)
        except (OSError, ValueError):
            with self._lock:
                self._rooms.pop(group_id, None)
            raise
        self._notify("invited", room)
        return True

    def send_chat(self, group_id: str, content: str) -> dict:
        """Cả hai: gửi CHAT nhóm; host phát tới từng thành viên."""
        room = self.get_room(group_id)
        if room is None:
            raise ValueError("Không tìm thấy phòng nhóm")
        message = build_group_message(TYPE_GROUP_CHAT, group_id, self.self_id,
                                      content=content, msg_id=uuid.uuid4().hex)
        self._record(room, message)
        self._fan_out(room, message)
        self._notify("sent", room, message)
        return message

    def _fan_out(self, room: GroupRoom, message: dict,
                 exclude_peer: str | None = None) -> int:
        """Host: gửi một frame cho từng link; member chỉ gửi cho host."""
        with room.lock:
            links = [link for peer_id, link in room.links.items()
                     if peer_id != exclude_peer]
        sent = 0
        for link in links:
            try:
                link.send(message)
                sent += 1
            except OSError:
                self._drop_link(room, link)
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
        """Gửi metadata qua các link nhóm và ghi lịch sử khi đã gửi được."""
        validate_file_announcement(message)
        if message["type"] != TYPE_GROUP_FILE_ANNOUNCE or message["sender_id"] != self.self_id:
            raise ValueError("Thông báo chia sẻ tệp nhóm không hợp lệ")
        room = self.get_room(message["group_id"])
        if room is None:
            raise ValueError("Phòng nhóm đã đóng")
        if not self._fan_out(room, message):
            raise OSError("Không gửi được thông báo tệp tới nhóm")
        self._record(room, message)

    def _broadcast_members(self, room: GroupRoom) -> None:
        """Host: công bố danh sách thành viên mới cho cả nhóm."""
        with room.lock:
            members = sorted(room.members)
        message = build_group_message(TYPE_GROUP_MEMBERS, room.group_id,
                                      self.self_id, members=members)
        self._fan_out(room, message)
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
                room.history.append({"type": TYPE_GROUP_FILE_ANNOUNCE,
                                     "sender_id": key[0], "transfer_id": key[1],
                                     "content": describe_file(metadata)})
                return True
            if message["msg_id"] in room.seen_ids:
                return False
            room.seen_ids.add(message["msg_id"])
            room.history.append(dict(message))
        return True

    def _start_receiver(self, room: GroupRoom, link: GroupLink) -> None:
        """Tạo một receiver thread cho mỗi kết nối của phòng nhóm."""
        worker = threading.Thread(target=self._receive_loop, args=(room, link),
                                  name="GROUP-receiver", daemon=True)
        self._start_worker(worker)

    def _start_worker(self, worker: threading.Thread) -> None:
        """Lưu worker dưới lock trước khi chạy."""
        with self._lock:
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
            if self._record(room, message):
                self._notify("file" if is_file else "message", room, message)
                if room.is_host:
                    self._fan_out(room, message, exclude_peer=link.peer_id)
        elif message_type == TYPE_GROUP_MEMBERS and not room.is_host:
            if link.peer_id != room.host_id or message["peer_id"] != room.host_id:
                raise ValueError("Chỉ host được cập nhật thành viên")
            members = set(message["members"])
            if self.self_id not in members or room.host_id not in members:
                raise ValueError("Danh sách thành viên thiếu host hoặc chính mình")
            with room.lock:
                room.members = members
            self._notify("members", room)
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

    def _drop_link(self, room: GroupRoom, link: GroupLink) -> None:
        """Dọn link bị ngắt, thông báo thành viên hoặc đóng nhóm khi mất host."""
        with room.lock:
            if room.links.get(link.peer_id) is not link:
                link.close()
                return
            del room.links[link.peer_id]
            room.members.discard(link.peer_id)
        link.close()
        if room.is_host:
            self._broadcast_members(room)
            self._notify("left", room, {"peer_id": link.peer_id})
        else:
            with self._lock:
                self._rooms.pop(room.group_id, None)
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
        for link in links:
            try:
                link.send(message)
            except OSError:
                pass
            link.close()
        self._notify("closed", room)

    def stop(self) -> None:
        """Đóng mọi phòng nhóm và chờ các worker đang chạy."""
        self._stop.set()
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
        for worker in workers:
            if worker is not threading.current_thread():
                worker.join(timeout=GROUP_HANDSHAKE_TIMEOUT + 1)

    def _notify(self, event: str, room: GroupRoom,
                detail: dict | None = None) -> None:
        """Chuyển sự kiện nhóm cho app, ngoài các lock dữ liệu."""
        self.on_event(event, room, detail)
