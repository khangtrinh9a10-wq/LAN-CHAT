"""Phòng chat nhóm Full Mesh với một kết nối TCP cho mỗi cặp thành viên."""

import json
import socket
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable

from lan_chat.chat.chat_activity import announce_read
from lan_chat.network.peer_registry import PeerRegistry
from lan_chat.protocol import (UX_VERSION, TYPE_GROUP_TYPING, TYPE_GROUP_READ_RECEIPT, build_activity_message, GROUP_MESSAGE_TYPES, GROUP_MESH_VERSION, TYPE_GROUP_LINK, TYPE_GROUP_LINK_ACCEPT, TYPE_GROUP_CHAT, TYPE_GROUP_CLOSE, TYPE_GROUP_DECLINE,
                      TYPE_GROUP_INVITE, TYPE_GROUP_JOIN, TYPE_GROUP_LEAVE,
                      TYPE_GROUP_MEMBERS, TYPE_GROUP_FILE_ANNOUNCE, TYPE_GROUP_HISTORY, build_group_message,
                      build_group_history_chunks, validate_group_history,
                      describe_file, recv_frame, validate_file_announcement, validate_tcp_message)
from lan_chat.network.tcp_transport import (TCP_CLOSE_GRACE, ChatSession, TCPHeartbeat, TCPWriter,
                           close_connection, connect_to_peer, send_message)

GROUP_HANDSHAKE_TIMEOUT = 5.0
GROUP_INVITE_TIMEOUT = 35.0
MESH_RETRY_INTERVAL = 0.5


@dataclass(eq=False)
class GroupLink(ChatSession):
    """Một đầu TCP nối hai thành viên của cùng nhóm."""

    direction: str = "group"
    membership_id: str = ""
    history_parts: list[str] = field(default_factory=list, init=False)
    history_synced: bool = field(default=False, init=False)
    writer: TCPWriter | None = field(default=None, init=False)

    def enqueue(self, message: dict, done: threading.Event | None = None, *, result=None) -> None:
        if self.writer is None or self.closed.is_set():
            raise OSError("Kết nối nhóm không sẵn sàng")
        self.writer.send(message, done, result=result)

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
    creator_id: str
    self_id: str
    links: dict[str, GroupLink] = field(default_factory=dict)
    members: set[str] = field(default_factory=set)
    history: list[dict] = field(default_factory=list)
    seen_ids: set[str] = field(default_factory=set)
    seen_files: set[tuple[str, str]] = field(default_factory=set)
    pending_invites: set[str] = field(default_factory=set)
    roster: dict[str, str] = field(default_factory=dict)
    retired: set[str] = field(default_factory=set)
    pending_links: set[str] = field(default_factory=set)
    membership_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    history_synced: bool = False
    last_sent_timestamp: float = 0.0
    closed: bool = False
    lock: threading.RLock = field(default_factory=threading.RLock)

    def __post_init__(self) -> None:
        self.roster[self.membership_id] = self.self_id
        self.members.add(self.self_id)

    def snapshot(self, *, include_history: bool = True) -> dict:
        """Lấy bản sao thông tin nhóm để hiển thị an toàn giữa các thread."""
        with self.lock:
            state = {"group_id": self.group_id, "name": self.name,
                     "creator_id": self.creator_id, "members": sorted(self.members),
                     "offline_members": sorted(set(self.roster.values()) - self.members),
                     "history_synced": self.history_synced}
            if self.history:
                state["preview"] = dict(self.history[-1])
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
        self._mesh_worker: threading.Thread | None = None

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
        """Người tạo: mời nhiều peer đồng thời vào phòng Full Mesh."""
        if not name.strip():
            raise ValueError("Tên nhóm không được rỗng")
        targets = list(dict.fromkeys(peer_ids))
        if len(targets) < 2 or self.self_id in targets:
            raise ValueError("Nhóm cần ít nhất hai peer khác nhau ngoài bạn")
        peers = self._lookup_peers(targets)

        room = GroupRoom(uuid.uuid4().hex, name.strip(), self.self_id, self.self_id)
        room.history_synced = True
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
        self._ensure_mesh_worker()
        self._notify("created", room)
        return room

    def invite_peers(self, group_id: str, peer_ids: list[str]) -> None:
        """Thành viên: mời thêm người vào phòng đang tham gia."""
        room = self.get_room(group_id)
        if room is None:
            raise ValueError("Không tìm thấy phòng đang tham gia")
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
                if (room.closed or peer_id in room.members or peer_id in room.pending_invites
                        or peer_id in room.pending_links):
                    continue
                room.pending_invites.add(peer_id)
            worker = threading.Thread(target=self._invite_peer, args=(room, peer),
                                      name="GROUP-invite", daemon=True)
            self._start_worker(worker)
            workers.append(worker)
        return workers

    def _invite_peer(self, room: GroupRoom, peer: dict) -> None:
        """Người mời: thiết lập link đầu tiên cho thành viên mới."""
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
                         room.group_id, self.self_id, group_name=room.name,
                         creator_id=room.creator_id, membership_id=room.membership_id,
                         mesh_version=GROUP_MESH_VERSION, ux_version=UX_VERSION))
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
            link = GroupLink(peer["peer_id"], conn, membership_id=reply["membership_id"])
            link.ux_enabled = reply.get("ux_version") == UX_VERSION
            with room.lock:
                history = self._register_link(room, link, admitted=True)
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
        group_id, inviter = opening["group_id"], opening["peer_id"]
        if self._stop.is_set() or inviter == self.self_id or self.get_room(group_id):
            self._decline(conn, group_id, "duplicate")
            return False
        if self.invite_decision is not None:
            reason = self.invite_decision(dict(opening))
            if reason is not None:
                self._decline(conn, group_id, reason)
                return False

        room = GroupRoom(group_id, opening["group_name"], opening["creator_id"], self.self_id)
        if history:
            self._merge_history(room, validate_group_history(history, group_id))
        link = GroupLink(inviter, conn, membership_id=opening["membership_id"])
        link.ux_enabled = opening.get("ux_version") == UX_VERSION
        with room.lock:
            with self._lock:
                duplicate = group_id in self._rooms or self._stop.is_set()
                if not duplicate:
                    self._rooms[group_id] = room
            if duplicate:
                self._decline(conn, group_id, "duplicate")
                return False
            try:
                self._reply_link(conn, room, TYPE_GROUP_JOIN)
                self._register_link(room, link, admitted=True)
            except (OSError, ValueError):
                with self._lock:
                    self._rooms.pop(group_id, None)
                raise
        self._notify("invited", room)
        self._start_receiver(room, link)
        self._ensure_mesh_worker()
        return True

    def _decline(self, conn: socket.socket, group_id: str, reason: str) -> None:
        send_message(conn, build_group_message(TYPE_GROUP_DECLINE, group_id, self.self_id, reason=reason))

    def _reply_link(self, conn: socket.socket, room: GroupRoom, kind: str) -> None:
        send_message(conn, build_group_message(kind, room.group_id, self.self_id,
                     membership_id=room.membership_id, mesh_version=GROUP_MESH_VERSION, ux_version=UX_VERSION))
        conn.settimeout(None)

    def _register_link(self, room: GroupRoom, link: GroupLink, *, admitted: bool = False) -> list[dict]:
        """Đăng ký link và chụp mốc lịch sử khi đang giữ room.lock."""
        if (self._stop.is_set() or room.closed or link.peer_id in room.links
                or link.membership_id in room.retired
                or (not admitted and room.roster.get(link.membership_id) != link.peer_id)):
            raise OSError("Kết nối nhóm đã cũ hoặc bị trùng")
        if admitted:
            for ticket, peer in list(room.roster.items()):
                if peer == link.peer_id and ticket != link.membership_id:
                    room.retired.add(ticket)
                    del room.roster[ticket]
            room.roster[link.membership_id] = link.peer_id
        self._attach_io(room, link)
        room.links[link.peer_id] = link
        room.members.add(link.peer_id)
        return [dict(record) for record in room.history]

    def _ensure_mesh_worker(self) -> None:
        with self._lock:
            if self._mesh_worker is None and not self._stop.is_set():
                self._mesh_worker = threading.Thread(target=self._maintain_mesh,
                                                     name="GROUP-mesh", daemon=True)
                self._threads.append(self._mesh_worker)
                self._mesh_worker.start()

    def _maintain_mesh(self) -> None:
        """Mỗi cặp chỉ peer có ID nhỏ hơn chủ động mở link còn thiếu."""
        while not self._stop.wait(MESH_RETRY_INTERVAL):
            with self._lock:
                rooms = list(self._rooms.values())
            for room in rooms:
                with room.lock:
                    if room.closed:
                        continue
                    for ticket, peer_id in room.roster.items():
                        if (self.self_id >= peer_id or peer_id in room.links
                                or peer_id in room.pending_invites or peer_id in room.pending_links):
                            continue
                        endpoint = self.registry.get_peer(peer_id)
                        if endpoint is None:
                            continue
                        room.pending_links.add(peer_id)
                        self._start_worker(threading.Thread(
                            target=self._dial_mesh, args=(room, endpoint, ticket),
                            name="GROUP-link", daemon=True))

    def _dial_mesh(self, room: GroupRoom, peer: dict, ticket: str) -> None:
        conn = link = None
        peer_id = peer["peer_id"]
        try:
            conn = connect_to_peer(peer["ip"], peer["tcp_port"])
            with self._lock:
                if self._stop.is_set():
                    return
                self._invite_sockets.add(conn)
            conn.settimeout(GROUP_HANDSHAKE_TIMEOUT)
            send_message(conn, build_group_message(TYPE_GROUP_LINK, room.group_id, self.self_id,
                         membership_id=room.membership_id, mesh_version=GROUP_MESH_VERSION, ux_version=UX_VERSION))
            reply = recv_frame(conn)
            if reply is None:
                return
            validate_tcp_message(reply)
            if (reply["type"] != TYPE_GROUP_LINK_ACCEPT or reply["group_id"] != room.group_id
                    or reply["peer_id"] != peer_id or reply["membership_id"] != ticket):
                return
            conn.settimeout(None)
            candidate = GroupLink(peer_id, conn, membership_id=ticket)
            candidate.ux_enabled = reply.get("ux_version") == UX_VERSION
            with room.lock:
                history = self._register_link(room, candidate)
                link = candidate
            self._start_receiver(room, link)
            self._mesh_connected(room, link, history)
        except (OSError, EOFError, ValueError):
            if link is not None:
                self._drop_link(room, link)
        finally:
            with self._lock:
                self._invite_sockets.discard(conn)
            with room.lock:
                room.pending_links.discard(peer_id)
            if link is None and conn is not None:
                close_connection(conn)

    def accept_mesh_link(self, conn: socket.socket, opening: dict) -> bool:
        """Nhận link trực tiếp từ một thành viên đã có trong roster."""
        room = self.get_room(opening["group_id"])
        peer_id, ticket = opening["peer_id"], opening["membership_id"]
        if room is None or peer_id >= self.self_id:
            return False
        link = GroupLink(peer_id, conn, membership_id=ticket)
        link.ux_enabled = opening.get("ux_version") == UX_VERSION
        with room.lock:
            if (room.closed or peer_id in room.links or peer_id in room.pending_invites
                    or room.roster.get(ticket) != peer_id or ticket in room.retired):
                return False
            self._reply_link(conn, room, TYPE_GROUP_LINK_ACCEPT)
            history = self._register_link(room, link)
        self._start_receiver(room, link)
        self._start_worker(threading.Thread(target=self._mesh_connected, args=(room, link, history),
                                            name="GROUP-sync", daemon=True))
        return True

    def _mesh_connected(self, room: GroupRoom, link: GroupLink, history: list[dict]) -> None:
        try:
            self._broadcast_members(room, only=link)
            self._notify("joined", room, {"peer_id": link.peer_id})
            self._send_history(room, link, history)
        except (OSError, ValueError) as exc:
            self._drop_link(room, link, str(exc))

    def send_chat(self, group_id: str, content: str) -> dict:
        """Gửi trực tiếp một bản tin nhóm tới từng thành viên có link."""
        room = self.get_room(group_id)
        if room is None:
            raise ValueError("Không tìm thấy phòng nhóm")
        with room.lock:
            message = build_group_message(TYPE_GROUP_CHAT, group_id, self.self_id, content=content,
                                          msg_id=uuid.uuid4().hex, timestamp=self._next_timestamp(room))
            if not room.links or room.closed:
                raise OSError("Không còn thành viên kết nối để gửi tin nhóm")
            self._record(room, message)
            self._fan_out(room, message)
        self._notify("sent", room, message)
        return message

    def _fan_out(self, room: GroupRoom, message: dict) -> int:
        """Đưa một bản vào TX Queue của từng thành viên kết nối trực tiếp."""
        rejected = []
        with room.lock:
            if room.closed:
                raise OSError("Phòng nhóm đã rời")
            sent = 0
            is_chat = message["type"] == TYPE_GROUP_CHAT
            is_file = message["type"] == TYPE_GROUP_FILE_ANNOUNCE
            targets = sorted((set(room.roster.values()) | set(room.links)) - {self.self_id})
            action = "tx" if is_chat else "metadata_tx"
            identity = ({"msg_id": message["msg_id"]} if is_chat else
                        {"metadata": message["file_metadata"]} if is_file else None)
            if identity is not None:
                self._notify(action, room, {**identity, "targets": targets})
                for offline in set(targets) - room.links.keys():
                    self._notify(action, room, {**identity, "peer_id": offline,
                                                "reason": "Thành viên chưa kết nối"})

            def completion(peer_id):
                return lambda reason: self._notify(action, room, {
                    **identity, "peer_id": peer_id, "reason": reason,
                })

            for peer_id, link in room.links.items():
                result = completion(peer_id) if identity is not None else None
                try:
                    link.enqueue(message, result=result)
                    sent += 1
                except OSError as exc:
                    if result is not None:
                        result(str(exc))
                    rejected.append((link, str(exc)))
        for link, reason in rejected:
            self._drop_link(room, link, reason)
        return sent

    def publish_activity(self, group_id: str, active: bool, msg_ids: list[str]) -> None:
        """Cả hai: phát typing trực tiếp, gửi ACK đã xem riêng về tác giả của tin."""
        room = self.get_room(group_id)
        if room is None:
            return
        with room.lock:
            links = list(room.links.values())
            wanted = set(msg_ids)
            by_sender = {}
            for row in room.history:
                if row.get("msg_id") in wanted and row.get("type") == TYPE_GROUP_CHAT:
                    by_sender.setdefault(row["sender_id"], []).append(row["msg_id"])
        typing = build_activity_message(self.self_id, active=active, group_id=group_id)
        for link in links:
            if not link.ux_enabled or link.closed.is_set():
                continue
            try:
                link.enqueue(typing)
            except OSError:
                pass
            announce_read(link, link.enqueue, self.self_id, by_sender.get(link.peer_id, []),
                          group_id=group_id)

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
            message = dict(message, timestamp=self._next_timestamp(room))
            if not self._fan_out(room, message):
                raise OSError("Không gửi được thông báo tệp tới nhóm")
            self._record(room, message)

    def _broadcast_members(self, room: GroupRoom, *, only: GroupLink | None = None) -> None:
        """Đồng bộ danh sách lượt tham gia và các lượt đã rời."""
        with room.lock:
            if room.closed:
                return
            message = build_group_message(TYPE_GROUP_MEMBERS, room.group_id, self.self_id,
                                          roster=dict(room.roster), retired=sorted(room.retired))
            if only is None:
                self._fan_out(room, message)
            else:
                only.enqueue(message)

    def _merge_members(self, room: GroupRoom, link: GroupLink, message: dict) -> None:
        if message["peer_id"] != link.peer_id:
            raise ValueError("GROUP_MEMBERS không khớp peer")
        with room.lock:
            if room.closed or room.links.get(link.peer_id) is not link:
                return
            retired = room.retired | (set(message["retired"]) - {room.membership_id})
            roster = {**message["roster"], **room.roster}
            roster = {ticket: peer for ticket, peer in roster.items()
                      if ticket not in retired and (peer != self.self_id or ticket == room.membership_id)}
            if roster == room.roster and retired == room.retired:
                return
            room.roster, room.retired = roster, retired
            departing = [candidate for candidate in room.links.values()
                         if candidate.membership_id in retired]
        for candidate in departing:
            self._drop_link(room, candidate, left=True)
        self._broadcast_members(room)

    def _next_timestamp(self, room: GroupRoom) -> float:
        """Giữ thứ tự gửi cục bộ nếu hai lượt gửi cùng mốc thời gian."""
        room.last_sent_timestamp = max(time.time(), room.last_sent_timestamp + 0.000001)
        return room.last_sent_timestamp

    def _record(self, room: GroupRoom, message: dict) -> bool:
        """Lưu một tin theo msg_id, bỏ qua bản sao nhận lặp."""
        timestamp = message.get("timestamp", time.time())
        if type(timestamp) not in (float, int) or not 0 <= timestamp <= 253402300799:
            raise ValueError("Timestamp nhóm không hợp lệ")
        with room.lock:
            if message["type"] == TYPE_GROUP_FILE_ANNOUNCE:
                metadata = message["file_metadata"]
                key = (message["sender_id"], metadata["transfer_id"])
                if key in room.seen_files:
                    for record in room.history:
                        if (record.get("sender_id"), record.get("transfer_id")) == key:
                            previous = record.get("file_metadata")
                            if previous and any(previous[field] != metadata[field]
                                                for field in ("file_name", "file_size", "sha256")):
                                raise ValueError("ID tệp đã được dùng cho nội dung khác")
                            record["file_metadata"] = dict(metadata)
                            break
                    return False
                room.seen_files.add(key)
                room.history.append({"type": TYPE_GROUP_FILE_ANNOUNCE, "group_id": room.group_id,
                                     "sender_id": key[0], "transfer_id": key[1],
                                     "content": describe_file(metadata), "timestamp": timestamp,
                                     "file_metadata": dict(metadata)})
                return True
            if message["msg_id"] in room.seen_ids:
                return False
            room.seen_ids.add(message["msg_id"])
            room.history.append(dict(message, timestamp=timestamp))
        return True

    def _send_history(self, room: GroupRoom, link: GroupLink, history: list[dict]) -> None:
        """Gửi snapshot từng phần trên worker, giữ chỗ cho tin mới trong TX Queue."""
        for frame in build_group_history_chunks(room.group_id, self.self_id, history):
            done = threading.Event()
            link.enqueue(frame, done)
            if not done.wait(GROUP_HANDSHAKE_TIMEOUT) or link.closed.is_set():
                raise OSError("Không đồng bộ được lịch sử nhóm")

    def _merge_history(self, room: GroupRoom, history: list[dict]) -> None:
        """Ghép lịch sử từ peer với bản cục bộ và loại bản trùng."""
        with room.lock:
            records, seen_ids, seen_files = [], set(), set()
            for record in room.history + history:
                if record["type"] == TYPE_GROUP_FILE_ANNOUNCE:
                    key = (record["sender_id"], record["transfer_id"])
                    if key in seen_files:
                        # Bổ sung metadata cho bản ghi cũ, giữ endpoint đã nhận trực tiếp.
                        previous = next(row for row in records
                                        if (row.get("sender_id"), row.get("transfer_id")) == key)
                        if "file_metadata" not in previous and "file_metadata" in record:
                            previous["file_metadata"] = dict(record["file_metadata"])
                        continue
                    seen_files.add(key)
                else:
                    if record["msg_id"] in seen_ids:
                        continue
                    seen_ids.add(record["msg_id"])
                records.append(dict(record))
            records.sort(key=lambda record: (record["timestamp"], record["sender_id"],
                                             record.get("msg_id", record.get("transfer_id", ""))))
            room.history, room.seen_ids, room.seen_files = records, seen_ids, seen_files

    def _receive_history(self, room: GroupRoom, link: GroupLink, message: dict) -> None:
        """Member: ráp frame theo thứ tự, chỉ cập nhật lịch sử khi nhận đủ snapshot."""
        if link.peer_id != message["peer_id"]:
            raise ValueError("GROUP_HISTORY không khớp peer")
        with room.lock:
            if room.closed or room.links.get(link.peer_id) is not link:
                raise ValueError("Link đồng bộ lịch sử đã đóng")
            if link.history_synced or message["sequence"] != len(link.history_parts):
                raise ValueError("Thứ tự frame lịch sử không hợp lệ")
            link.history_parts.append(message["data"])
            if not message["final"]:
                return
            history = validate_group_history(json.loads("".join(link.history_parts)), room.group_id)
            self._merge_history(room, history)
            link.history_parts.clear()
            link.history_synced = room.history_synced = True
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
            if self._stop.is_set():
                return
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
        """Kiểm tra danh tính trên socket và xử lý tin đến trực tiếp."""
        kind = message["type"]
        identity = message.get("sender_id") if kind in (TYPE_GROUP_CHAT, TYPE_GROUP_FILE_ANNOUNCE) else message.get("peer_id")
        if identity != link.peer_id:
            raise ValueError("Người gửi không khớp link nhóm")
        if kind in (TYPE_GROUP_CHAT, TYPE_GROUP_FILE_ANNOUNCE):
            is_file = kind == TYPE_GROUP_FILE_ANNOUNCE
            if is_file:
                # Link trực tiếp cho biết IP nguồn của FileServer bên chia sẻ.
                metadata = dict(message["file_metadata"], sender_ip=link.conn.getpeername()[0])
                message = dict(message, file_metadata=metadata)
            with room.lock:
                if room.closed or room.links.get(link.peer_id) is not link:
                    return False
                recorded = self._record(room, message)
            if recorded:
                self._notify("file" if is_file else "message", room, message)
            elif is_file:
                self._notify("file_updated", room, message)
        elif kind in (TYPE_GROUP_TYPING, TYPE_GROUP_READ_RECEIPT):
            if not link.ux_enabled:
                raise ValueError("Link nhóm chưa thỏa thuận tính năng UX")
            if kind == TYPE_GROUP_TYPING:
                self._notify("typing", room, {"peer_id": link.peer_id, "active": message["active"]})
            else:
                accepted = []
                wanted = set(message["msg_ids"])
                with room.lock:
                    for row in room.history:
                        if (row.get("msg_id") in wanted and row.get("sender_id") == self.self_id
                                and row.get("type") == TYPE_GROUP_CHAT
                                and link.peer_id not in row.get("read_by", [])):
                            row["read_by"] = sorted(set(row.get("read_by", [])) | {link.peer_id})
                            accepted.append(row["msg_id"])
                if accepted:
                    self._notify("read_receipt", room, {"peer_id": link.peer_id, "msg_ids": accepted})
        elif kind == TYPE_GROUP_HISTORY:
            self._receive_history(room, link, message)
        elif kind == TYPE_GROUP_MEMBERS:
            self._merge_members(room, link, message)
        elif kind == TYPE_GROUP_LEAVE:
            with room.lock:
                room.retired.add(link.membership_id)
                room.roster.pop(link.membership_id, None)
            self._drop_link(room, link, left=True)
            self._broadcast_members(room)
            return False
        elif kind == TYPE_GROUP_CLOSE and link.peer_id == room.creator_id:
            self._close_room(room, None, left=False)
            return False
        else:
            raise ValueError("Message không hợp lệ trên link nhóm")
        return True

    def _drop_link(self, room: GroupRoom, link: GroupLink, reason: str | None = None,
                   *, left: bool = False) -> None:
        """Dọn đúng link bị mất. Phòng và các link còn lại tiếp tục hoạt động."""
        with room.lock:
            if room.links.get(link.peer_id) is not link:
                link.close()
                return
            del room.links[link.peer_id]
            room.members.discard(link.peer_id)
        discarded = link.writer.stop() if link.writer is not None else 0
        link.close()
        if self._stop.is_set() or room.closed:
            return
        if discarded:
            reason = f"Gửi thất bại {discarded} frame tới {link.peer_id}: {reason or 'Kết nối đã đóng'}"
        if reason:
            self._notify("error", room, {"peer_id": link.peer_id, "reason": reason})
        self._notify("left" if left else "disconnected", room, {"peer_id": link.peer_id})

    def leave_group(self, group_id: str) -> None:
        """Mọi thành viên có thể rời riêng, kể cả người tạo."""
        room = self.get_room(group_id)
        if room is None:
            raise ValueError("Không tìm thấy phòng nhóm")
        self._close_room(room, TYPE_GROUP_LEAVE, left=True)

    def close_group(self, group_id: str) -> None:
        """Người tạo có thể chủ động đóng phòng cho các thành viên đang kết nối."""
        room = self.get_room(group_id)
        if room is None or room.creator_id != self.self_id:
            raise ValueError("Chỉ người tạo mới có quyền đóng phòng nhóm")
        self._close_room(room, TYPE_GROUP_CLOSE, left=False)

    def _close_room(self, room: GroupRoom, kind: str | None, *, left: bool) -> None:
        with room.lock:
            if room.closed:
                return
            room.closed = True
            with self._lock:
                self._rooms.pop(room.group_id, None)
            links = list(room.links.values())
            room.links.clear()
        completions = []
        for link in links:
            if link.heartbeat is not None:
                link.heartbeat.stop()
            if kind is None:
                link.close()
                continue
            done = threading.Event()
            try:
                link.enqueue(build_group_message(kind, room.group_id, self.self_id), done)
            except OSError:
                link.close()
            else:
                completions.append((link, done))
        deadline = time.monotonic() + TCP_CLOSE_GRACE
        for link, done in completions:
            done.wait(max(0, deadline - time.monotonic()))
            link.close()
        self._notify("closed", room, {"left": left})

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
