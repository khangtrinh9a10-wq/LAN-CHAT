"""Điều phối discovery, nhiều phiên TCP riêng và phòng nhóm."""

import argparse
from contextlib import nullcontext
from pathlib import Path
import queue
import shlex
import socket
import sys
import threading
import uuid
from typing import Callable

from lan_chat.config import BROADCAST_IP, DEFAULT_TCP_PORT
from lan_chat.transfer.file_transfer import FileTransferError, FileTransferManager, format_bytes, format_progress_bar
from lan_chat.chat.chat_activity import announce_read
from lan_chat.storage.peer_profile import PeerProfile, profile_path
from lan_chat.chat.private_history import PrivateHistorySync
from lan_chat.network.peer_registry import PeerRegistry
from lan_chat.protocol import (TYPE_CHAT, TYPE_CHAT_ACCEPT, TYPE_CHAT_CLOSE, TYPE_CHAT_HISTORY,
                      PRIVATE_HISTORY_VERSION, UX_VERSION, TYPE_TYPING, TYPE_READ_RECEIPT, build_activity_message,
                      TYPE_CHAT_OPEN, TYPE_CHAT_REJECT, TYPE_FILE_ANNOUNCE, build_chat_control,
                      build_chat_message, recv_frame, validate_tcp_message)
from lan_chat.network.tcp_transport import (TCP_CLOSE_GRACE, ChatSession, SendQueueFull, TCPHeartbeat, TCPWriter,
                           accept_loop, close_connection,
                           connect_to_peer, create_tcp_listener, receive_loop,
                           send_message)
from lan_chat.network.udp_discovery import UDPDiscovery
from lan_chat.chat.chat_manager import ChatManager
from lan_chat.chat.group_chat import GroupChatManager
from lan_chat.protocol import TYPE_GROUP_INVITE, TYPE_GROUP_LINK

HANDSHAKE_TIMEOUT = 5.0


class ChatApp:
    """Cả hai: một peer có thể mở hoặc nhận phòng chat 1–1."""

    def __init__(self, name: str, port: int = DEFAULT_TCP_PORT,
                 broadcast_ip: str = BROADCAST_IP, udp_port: int | None = None,
                 *, downloads_dir: str = "downloads",
                 invite_decision: Callable[[dict], str | None] | None = None,
                 profile_dir: Path | None = None) -> None:
        """Cả hai: tạo danh tính, registry và trạng thái kết nối."""
        self._history_path = Path(profile_dir) / "history.db" if profile_dir is not None else None
        self._profile = PeerProfile(profile_dir) if profile_dir is not None else None
        self.peer_id = self._profile.peer_id if self._profile else uuid.uuid4().hex
        self.name = name
        self.port = port
        self.registry = PeerRegistry()

        # Tích hợp hàng đợi UI và ChatManager
        self.ui_queue: queue.Queue = queue.Queue()
        self.chat_manager = ChatManager(
            self_peer_id=self.peer_id,
            self_name=self.name,
            ui_queue=self.ui_queue,
        )
        self.group_manager = GroupChatManager(self.peer_id, self.registry,
                                              self._on_group_event, invite_decision=invite_decision)
        # Địa chỉ chia sẻ được lấy từ socket chat của phiên hoặc phòng đã chọn.
        self.file_manager = FileTransferManager(self.peer_id, "0.0.0.0", downloads_dir)
        self.file_manager.server.on_transfer_error = self._on_file_server_error
        self.file_manager.server.on_upload_event = self._on_upload_event
        self._file_offers: dict[tuple[str, str], dict] = {}
        self._active_group_id: str | None = None
        self._group_unread_counts: dict[str, int] = {}
        self._group_history_archive: dict[str, dict] = {}

        options = {"broadcast_ip": broadcast_ip, "on_peer_event": self._on_peer_event}
        options["on_error"] = lambda reason: self.ui_queue.put({"event": "NETWORK_ERROR", "reason": reason})
        if udp_port is not None:
            options["udp_port"] = udp_port
        try:
            self.discovery = UDPDiscovery(self.peer_id, name, port, self.registry, **options)
        except (OSError, ValueError):
            if self._profile:
                self._profile.close()
            raise
        self._listener: socket.socket | None = None
        self._stop = threading.Event()
        self._connections: set[socket.socket] = set()
        self._sessions: dict[str, ChatSession] = {}
        self._senders: dict[str, TCPWriter] = {}
        self._active_session: ChatSession | None = None
        self._pending_outgoing: str | None = None
        self._pending_incoming: set[str] = set()
        self._incoming_ready: dict[str, threading.Event] = {}
        self._connections_lock = threading.Lock()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        """Cả hai: mở TCP listener trước khi công bố HELLO qua UDP."""
        if self._history_path is not None:
            self.chat_manager.open_history(self._history_path)
        self._listener = create_tcp_listener(self.port)
        try:
            self.discovery.start()
        except Exception:
            self._listener.close()
            self._listener = None
            raise
        worker = threading.Thread(target=accept_loop,
                                  args=(self._listener, self._stop, self._on_connection),
                                  name="TCP-acceptor", daemon=True)
        self._start_worker(worker)

    def stop(self) -> None:
        """Cả hai: dừng discovery, đóng socket và chờ các luồng kết thúc."""
        try:
            self._stop_network()
        finally:
            try:
                self.chat_manager.close()
            finally:
                if self._profile:
                    self._profile.close()

    def _stop_network(self):
        self._stop.set()
        self.file_manager.close()
        self.discovery.stop()
        self.group_manager.stop()
        if self._listener is not None:
            self._listener.close()
            self._listener = None
        with self._connections_lock:
            sessions = list(self._sessions.values())
            senders = list(self._senders.values())
            connections = list(self._connections)
            workers = list(self._threads)
            self._file_offers.clear()
            self._sessions.clear()
            self._senders.clear()
            self._active_session = None
        for sender in senders:
            sender.stop()
        for session in sessions:
            session.close()
            if session.history_sync is not None:
                session.history_sync.cancel()
        for conn in connections:
            close_connection(conn)
        workers.extend(sender.thread for sender in senders)
        workers.extend(session.heartbeat.thread for session in sessions if session.heartbeat)
        for worker in workers:
            if worker is not threading.current_thread():
                worker.join(timeout=HANDSHAKE_TIMEOUT + 1)

    def _start_worker(self, worker: threading.Thread) -> bool:
        """Cả hai: lưu và chạy thread để có thể dọn khi thoát."""
        with self._connections_lock:
            if self._stop.is_set():
                return False
            self._threads[:] = [thread for thread in self._threads if thread.is_alive()]
            self._threads.append(worker)
            worker.start()
            return True

    def _on_connection(self, conn: socket.socket, address: tuple) -> None:
        """Server: giao bắt tay của socket mới cho một thread riêng."""
        with self._connections_lock:
            self._connections.add(conn)
        worker = threading.Thread(target=self._incoming_handshake,
                                  args=(conn, address), name="TCP-handshake",
                                  daemon=True)
        if not self._start_worker(worker):
            with self._connections_lock:
                self._connections.discard(conn)
            close_connection(conn)

    def _incoming_handshake(self, conn: socket.socket, address: tuple) -> None:
        """Server: nhận CHAT_OPEN và gắn socket được accept với peer."""
        reserved = False
        activated = False
        group_accepted = False
        session = None
        ready = None
        try:
            conn.settimeout(HANDSHAKE_TIMEOUT)
            opening = recv_frame(conn)
            if opening is None:
                raise EOFError("Peer đóng trước CHAT_OPEN")
            validate_tcp_message(opening)
            if opening["type"] in (TYPE_GROUP_INVITE, TYPE_GROUP_LINK):
                if opening["type"] == TYPE_GROUP_INVITE:
                    with self._connections_lock:
                        archived = self._group_history_archive.get(opening["group_id"], {})
                        history = ([dict(item) for item in archived.get("history", [])]
                                   if archived.get("creator_id") == opening["creator_id"] else [])
                    group_accepted = self.group_manager.accept_invite(conn, opening, history=history)
                else:
                    group_accepted = self.group_manager.accept_mesh_link(conn, opening)
                if group_accepted:
                    with self._connections_lock:
                        self._connections.discard(conn)
                return
            if opening["type"] != TYPE_CHAT_OPEN:
                raise ValueError("Frame đầu tiên phải là CHAT_OPEN")
            peer_id = opening["peer_id"]
            if peer_id == self.peer_id:
                raise ValueError("Không thể chat với chính mình")

            with self._connections_lock:
                pending = self._pending_outgoing
                allowed = (not self._stop.is_set()
                           and peer_id not in self._sessions
                           and peer_id not in self._pending_incoming
                           and (pending != peer_id or self.peer_id > peer_id))
                if allowed:
                    self._pending_incoming.add(peer_id)
                    ready = self._incoming_ready.setdefault(peer_id, threading.Event())
                    ready.clear()
                    reserved = True
                    if pending == peer_id:
                        self._pending_outgoing = None
            if not allowed:
                reason = ("duplicate" if pending == peer_id
                          and self.peer_id < peer_id else "busy")
                send_message(conn, build_chat_control(TYPE_CHAT_REJECT,
                                                      self.peer_id, reason))
                return

            send_message(conn, build_chat_control(TYPE_CHAT_ACCEPT, self.peer_id,
                history_version=PRIVATE_HISTORY_VERSION if opening.get("history_version") == PRIVATE_HISTORY_VERSION else None,
                ux_version=UX_VERSION if opening.get("ux_version") == UX_VERSION else None))
            conn.settimeout(None)
            session = ChatSession(peer_id, conn, "incoming")
            session.ux_enabled = opening.get("ux_version") == UX_VERSION
            with self._connections_lock:
                if self._stop.is_set():
                    raise OSError("Ứng dụng đang dừng")
                self._sessions[peer_id] = session
                self._senders[peer_id] = self._make_sender(session)
                # Kết nối đến không giành màn hình của hội thoại đang đọc.
                viewed = self.chat_manager.get_active_conversation()
                if viewed == peer_id or (viewed is None and self._active_session is None
                                         and self._active_group_id is None):
                    self._active_session = session
                self._pending_incoming.discard(peer_id)
                reserved = False
                activated = True
            # Người nhận chưa tự gõ /chat nên chưa mở phòng trong ChatManager (vẫn ở màn hình ngoài)
            self._tcp_event(peer_id, "incoming", "Đã nhận kết nối TCP")
            self._start_receiver(session, history_supported=opening.get("history_version") == PRIVATE_HISTORY_VERSION)
            self._print(f"\n[TCP] {self._peer_name(peer_id)} đã mở kết nối chat từ {address[0]}! "
                        f"Dùng /chat {peer_id} để vào phòng trò chuyện.")
        except (OSError, EOFError, ValueError, UnicodeError) as exc:
            if activated:
                self._on_close(session)
            if not self._stop.is_set():
                self.ui_queue.put({"event": "NETWORK_ERROR", "reason": f"TCP đến từ {address[0]} · {exc}"})
                self._print(f"[TCP] Không mở được chat đến từ {address[0]}: {exc}")
        finally:
            if reserved:
                with self._connections_lock:
                    self._pending_incoming.discard(peer_id)
            if ready is not None:
                ready.set()
                with self._connections_lock:
                    if self._incoming_ready.get(peer_id) is ready:
                        self._incoming_ready.pop(peer_id, None)
            if not activated and not group_accepted:
                with self._connections_lock:
                    self._connections.discard(conn)
                close_connection(conn)

    def back(self) -> str | None:
        """Rời phòng chat hiện tại để về sảnh chờ (giữ nguyên kết nối TCP trong nền)."""
        with self._connections_lock:
            prev = self._active_session
            self._active_session = None
        self.chat_manager.leave_conversation()
        return prev.peer_id if prev else None

    def connected_peer_ids(self) -> set[str]:
        """Trả về các phiên chat riêng TCP còn sống, gồm cả những phiên chạy nền."""
        with self._connections_lock:
            return {key for key, session in self._sessions.items() if not session.closed.is_set()}

    def focus_private(self, peer_id: str | None, *, include_history: bool = True) -> list[dict]:
        """Cả hai: chọn hội thoại đang đọc độc lập với trạng thái socket."""
        with self._connections_lock:
            self._active_group_id = None
            session = self._sessions.get(peer_id)
            self._active_session = session if session and not session.closed.is_set() else None
            if peer_id is None:
                self.chat_manager.leave_conversation()
                return []
            return self.chat_manager.open_conversation(peer_id, include_history=include_history)

    def _open_private_view(self, peer_id: str, show_history: bool) -> None:
        """Cả hai: mở lịch sử và xóa unread sau khi chọn peer."""
        history = self.focus_private(peer_id, include_history=show_history)
        self._print(f"[TCP] Đã vào phòng chat với {self._peer_name(peer_id)}")
        if history and show_history:
            self._print(f"--- Lịch sử hội thoại ({len(history)} tin) ---")
            for message in history:
                sender = "Tôi" if message.get("is_me") else message.get("sender_name", message.get("sender_id"))
                prefix = "[HỆ THỐNG]" if message.get("kind") == "system" else f"[{sender}]"
                self._print(f"  {prefix}: {self.chat_manager.history_content(message)}")

    def select_peer(self, peer_id: str, *, show_history: bool = True) -> None:
        """Client: tái sử dụng phiên hoặc mở TCP mới, giữ các phiên khác chạy nền."""
        peer = self.registry.get_peer(peer_id)
        with self._connections_lock:
            existing = self._sessions.get(peer_id)
            connected = existing is not None and not existing.closed.is_set()
            if not connected:
                if peer is None:
                    raise ValueError("Không tìm thấy peer; dùng /list để xem peer_id")
                if self._pending_outgoing is not None:
                    raise ValueError("Đang thiết lập một phòng chat khác")
                waiting_incoming = peer_id in self._pending_incoming
                if not waiting_incoming:
                    self._pending_outgoing = peer_id
                ready = self._incoming_ready.setdefault(peer_id, threading.Event())
        if connected:
            self._open_private_view(peer_id, show_history)
            return
        if waiting_incoming:
            if not ready.wait(HANDSHAKE_TIMEOUT) or peer_id not in self.connected_peer_ids():
                raise OSError("Kết nối đến từ peer không hoàn tất")
            self._open_private_view(peer_id, show_history)
            return

        self._tcp_event(peer_id, "connecting")
        conn = None
        session = None
        expect_incoming = False
        rejected = False
        try:
            conn = connect_to_peer(peer["ip"], peer["tcp_port"])
            with self._connections_lock:
                self._connections.add(conn)
            conn.settimeout(HANDSHAKE_TIMEOUT)
            send_message(conn, build_chat_control(TYPE_CHAT_OPEN, self.peer_id,
                                                  history_version=PRIVATE_HISTORY_VERSION, ux_version=UX_VERSION))
            reply = recv_frame(conn)
            if reply is None:
                raise EOFError("Peer đóng trước CHAT_ACCEPT")
            validate_tcp_message(reply)
            if reply["type"] == TYPE_CHAT_REJECT:
                rejected = True
                expect_incoming = (reply["reason"] == "duplicate" and self.peer_id > peer_id)
                raise ValueError(f"Peer từ chối chat: {reply['reason']}")
            if reply["type"] != TYPE_CHAT_ACCEPT or reply["peer_id"] != peer_id:
                raise ValueError("CHAT_ACCEPT không khớp peer đã chọn")
            conn.settimeout(None)
            with self._connections_lock:
                if self._pending_outgoing == peer_id and not self._stop.is_set():
                    session = ChatSession(peer_id, conn, "outgoing")
                    session.ux_enabled = reply.get("ux_version") == UX_VERSION
                    self._sessions[peer_id] = session
                    self._senders[peer_id] = self._make_sender(session)
                    self._pending_outgoing = None
            if session is None:
                raise OSError("Phiên chat đã bị hủy khi đang kết nối")
            self._open_private_view(peer_id, show_history)
            self._tcp_event(peer_id, "connected", "Đã kết nối TCP")
            self._start_receiver(session, history_supported=reply.get("history_version") == PRIVATE_HISTORY_VERSION)
        except (OSError, EOFError, ValueError, UnicodeError) as exc:
            if session is not None:
                self._on_close(session)
                raise
            with self._connections_lock:
                incoming_winning = peer_id in self._pending_incoming
            if incoming_winning or expect_incoming:
                ready.wait(HANDSHAKE_TIMEOUT)
            with self._connections_lock:
                winner = self._sessions.get(peer_id)
            if winner is None or winner.closed.is_set():
                self._tcp_event(peer_id, "rejected" if rejected else "failed", str(exc))
                exc.reported_to_ui = True
                raise
            self._open_private_view(peer_id, show_history)
        finally:
            with self._connections_lock:
                if self._pending_outgoing == peer_id:
                    self._pending_outgoing = None
                if peer_id not in self._pending_incoming and self._incoming_ready.get(peer_id) is ready:
                    self._incoming_ready.pop(peer_id, None)
                if session is None and conn is not None:
                    self._connections.discard(conn)
            if session is None and conn is not None:
                close_connection(conn)

    def _start_receiver(self, session: ChatSession, *, history_supported: bool = False) -> None:
        """Cả hai: khởi động một thread đọc duy nhất cho socket của phiên."""
        with self._connections_lock:
            if self._sessions.get(session.peer_id) is not session:
                return
            sender = self._senders[session.peer_id]
            if history_supported:
                session.history_sync = PrivateHistorySync(self.chat_manager, session, sender, self._stop,
                    lambda action, **details: self._history_event(session.peer_id, action, **details))
            session.heartbeat = TCPHeartbeat(
                sender.send, lambda exc: self._on_close(session, str(exc)), "TCP-heartbeat"
            )
            session.heartbeat.thread.start()
        worker = threading.Thread(target=receive_loop,
                                  args=(session, self._stop, self._receive_private_message,
                                        self._on_close), name="TCP-receiver",
                                  daemon=True)
        self._start_worker(worker)
        if session.history_sync is not None:
            self._history_event(session.peer_id, "syncing")
            self._start_worker(threading.Thread(target=session.history_sync.send_history,
                name=f"TCP-history-{session.peer_id[:8]}", daemon=True))

    def _receive_private_message(self, session: ChatSession, message: dict) -> None:
        """Cả hai: định tuyến lịch sử riêng trước callback tin nhắn thông thường."""
        if message["type"] == TYPE_TYPING:
            self.ui_queue.put({"event": "TYPING", "conversation": ("peer", session.peer_id),
                               "peer_id": session.peer_id, "active": message["active"]})
        elif message["type"] == TYPE_READ_RECEIPT:
            accepted = self.chat_manager.record_read_receipt(session.peer_id, message["msg_ids"])
            if accepted:
                self.ui_queue.put({"event": "MESSAGE_READ", "conversation": ("peer", session.peer_id),
                                   "peer_id": session.peer_id, "msg_ids": accepted})
        elif message["type"] == TYPE_CHAT_HISTORY:
            if session.history_sync is None:
                raise ValueError("Phiên chưa thỏa thuận đồng bộ lịch sử")
            session.history_sync.receive(message)
        else:
            self.on_message(session, message)

    def publish_activity(self, conversation, active: bool, msg_ids: list[str]) -> None:
        """Cả hai: gửi trạng thái do GUI quan sát qua TX Queue của đúng hội thoại."""
        if self._stop.is_set() or conversation is None:
            return
        kind, target = conversation
        if kind == "group":
            self.group_manager.publish_activity(target, active, msg_ids)
            return
        with self._connections_lock:
            session, writer = self._sessions.get(target), self._senders.get(target)
        if session is None or writer is None or not session.ux_enabled or session.closed.is_set():
            return
        try:
            writer.send(build_activity_message(self.peer_id, active=active))
        except OSError:
            pass
        wanted = set(msg_ids)
        valid = [row["msg_id"] for row in self.chat_manager.get_history(target)
                 if row["msg_id"] in wanted and row["sender_id"] == target and row.get("kind") == "text"]
        announce_read(session, writer.send, self.peer_id, valid)

    def _history_event(self, peer_id: str, action: str, **details) -> None:
        """Cả hai: báo trạng thái đồng bộ cho CLI và GUI qua Event Queue."""
        if self._stop.is_set():
            return
        text = (f"[Lịch sử] Đã khôi phục {details['count']} tin với {self._peer_name(peer_id)}"
                if action == "synced" and details.get("count", 0) else f"[Lịch sử] Đồng bộ thất bại: {details['reason']}"
                if action == "failed" else "")
        event = {"event": "PRIVATE_HISTORY_SYNC", "peer_id": peer_id, "action": action, **details}
        if text:
            event["text"] = text
        self.ui_queue.put(event)

    def _make_sender(self, session: ChatSession) -> TCPWriter:
        def failed(exc: Exception, count: int, fatal: bool) -> None:
            if count:
                self._notify_send_failure(session, count, str(exc))
            if fatal:
                self._on_close(session, str(exc))

        return TCPWriter(session.send, failed, f"TCP-TX-{session.peer_id[:8]}")

    def _notify_send_failure(self, session: ChatSession, count: int, reason: str) -> None:
        if not self._stop.is_set():
            text = f"Gửi thất bại {count} tin đang chờ tới {self._peer_name(session.peer_id)}: {reason}"
            self.chat_manager.add_system_notice(session.peer_id, text)
            self._print(f"[TCP] {text}")

    def _on_close(self, session: ChatSession, reason: str = "Peer đã ngắt kết nối.") -> None:
        """Cả hai: bỏ phiên đã đóng và xóa socket khỏi tập đang mở."""
        with self._connections_lock:
            self._connections.discard(session.conn)
            if self._sessions.get(session.peer_id) is not session:
                session.close()
                return
            del self._sessions[session.peer_id]
            sender = self._senders.pop(session.peer_id, None)
            was_active = self._active_session is session
            if was_active:
                self._active_session = None
                # Lịch sử vẫn đang được xem dù TCP đã đóng.
        discarded = sender.stop() if sender else 0
        session.close()
        if session.history_sync is not None:
            session.history_sync.cancel()
        if discarded:
            self._notify_send_failure(session, discarded, reason)
        if not self._stop.is_set():
            self.chat_manager.on_peer_disconnected(session.peer_id, reason)
            self._print(f"[TCP] Chat với {self._peer_name(session.peer_id)} đã kết thúc: {reason}")

    def send_chat(self, content: str) -> None:
        """Cả hai: chuẩn bị qua ChatManager và gửi CHAT bất đồng bộ qua TX Queue."""
        with self._connections_lock:
            session = self._active_session
            sender = self._senders.get(session.peer_id) if session else None
        if session is None:
            raise ValueError("Chưa có phòng chat; dùng /chat <peer_id>")

        packet = self.chat_manager.prepare_outgoing_message(session.peer_id, content)
        peer_id = session.peer_id
        self._send_event("peer", peer_id, packet["msg_id"], targets=[peer_id])

        def finished(reason):
            self._send_event("peer", peer_id, packet["msg_id"], peer_id=peer_id, reason=reason)

        try:
            if sender is not None:
                sender.send(packet, result=finished)
            else:
                session.send(packet)
                finished(None)
        except (OSError, ValueError) as exc:
            finished(str(exc))
            self._notify_send_failure(session, 1, str(exc))
            if isinstance(exc, OSError) and not isinstance(exc, SendQueueFull):
                self._on_close(session, str(exc))

    def _send_event(self, scope, target, msg_id, **details):
        state = ("queued" if "targets" in details else
                 "failed" if details.get("reason") is not None else "sent")
        if scope == "peer":
            self.chat_manager.set_message_state(target, msg_id, state, details.get("reason"))
        self.ui_queue.put({"event": "MESSAGE_TX", "conversation": (scope, target),
                           "msg_id": msg_id, "state": state, **details})

    def _tcp_event(self, peer_id, action, reason=""):
        self.ui_queue.put({"event": "TCP_STATE", "action": action,
                           "peer_id": peer_id, "reason": reason})

    def on_message(self, session: ChatSession, message: dict) -> None:
        """Cả hai: xử lý CHAT qua ChatManager và hiển thị lên giao diện."""
        if message["type"] == "ERROR":
            self.chat_manager.add_system_notice(
                session.peer_id, f"Lỗi nhận tin: {message['content']}"
            )
            self.ui_queue.put({"event": "NETWORK_ERROR", "reason": message["content"]})
            self._print(f"[TCP] Lỗi nhận tin: {message['content']}")
        elif message["type"] == TYPE_FILE_ANNOUNCE:
            metadata = dict(message["file_metadata"], sender_ip=session.conn.getpeername()[0])
            sender_name = self._peer_name(session.peer_id)
            self.chat_manager.record_private_file(session.peer_id, metadata, sender_name)
            unread = self.chat_manager.get_unread_count(session.peer_id)
            self._offer_file(metadata, sender_name, unread)
        elif message["type"] == TYPE_CHAT:
            record = self.chat_manager.on_message_received(
                message,
                source_peer_id=session.peer_id,
                sender_name=self._peer_name(session.peer_id),
            )
            if record is None:
                return
            # Kiểm tra xem người dùng hiện tại có đang mở phòng chat này không
            is_active = (self.chat_manager.get_active_conversation() == session.peer_id)
            if is_active:
                self._print(f"\n[{self._peer_name(session.peer_id)}] {message['content']}")
            else:
                unread = self.chat_manager.get_unread_count(session.peer_id)
                self._print(
                    f"\n[THÔNG BÁO] {self._peer_name(session.peer_id)} vừa gửi tin nhắn "
                    f"(Chưa đọc: {unread}). Dùng /chat {session.peer_id} để vào xem."
                )

    def share_file(self, path: str, *, group: bool = False, conversation=None) -> threading.Thread:
        """Chụp đích hiện tại rồi chuẩn bị và chia sẻ tệp trên luồng nền."""
        with self._connections_lock:
            group_id = self._active_group_id
            session = self._active_session
            if conversation is not None:
                kind, target = conversation
                group_id = target if kind == "group" else None
                session = self._sessions.get(target) if kind == "peer" else None
                group = kind == "group"
            if self._stop.is_set():
                raise ValueError("Ứng dụng đang dừng")
            if group and group_id is None:
                raise ValueError("Chưa mở phòng nhóm")
            if not group and (group_id is not None or session is None or session.closed.is_set()
                              or (conversation is None and self.chat_manager.get_active_conversation() != session.peer_id)):
                raise ValueError("Mở chat riêng bằng /chat hoặc dùng /group sendfile trong nhóm")
        worker = threading.Thread(target=self._share_file, args=(path, group_id, session),
                                  name="File-Share", daemon=True)
        if not self._start_worker(worker):
            raise ValueError("Ứng dụng đang dừng")
        return worker

    def _share_file(self, path: str, group_id: str | None, session: ChatSession | None) -> None:
        """Băm tệp, mở FileServer nếu cần và gửi frame metadata tới đích."""
        metadata = None
        try:
            if group_id is not None:
                sender_ip = self.group_manager.file_sender_ip(group_id)
            else:
                sender_ip = session.conn.getsockname()[0]
            message = self.file_manager.prepare_file_announcement(path, group_id, sender_ip=sender_ip)
            metadata = message["file_metadata"]
            if self._stop.is_set():
                raise FileTransferError("Ứng dụng đang dừng")
            if group_id is not None:
                self.group_manager.send_file_announcement(message)
            else:
                try:
                    session.send(message)
                except OSError:
                    session.close()
                    raise
                self.chat_manager.record_private_file(session.peer_id, metadata, self.name, outgoing=True)
            key = (self.peer_id, metadata["transfer_id"])
            self.chat_manager.set_file_status(key, "Đã xếp hàng" if group_id else "Đã gửi metadata")
            summary = "Đã xếp hàng thông báo" if group_id else "Đã gửi metadata"
            self._file_event("FILE_SHARED", f"[FILE] {summary}: {metadata['file_name']}",
                             metadata=metadata, target=group_id or session.peer_id, local_path=str(Path(path).resolve()))
        except (OSError, ValueError, FileTransferError) as exc:
            if metadata is not None:
                self.file_manager.server.unregister_file(metadata["transfer_id"])
            conversation = ("group", group_id) if group_id else ("peer", session.peer_id)
            self._file_event("FILE_ERROR", f"[FILE LỖI] {Path(path).name}: {exc}",
                             conversation=conversation)

    def _offer_file(self, metadata: dict, source: str, unread: int, *, silent: bool = False) -> None:
        """Cả hai: lưu metadata và thông báo chờ người dùng chọn tải."""
        key = (metadata["sender_id"], metadata["transfer_id"])
        with self._connections_lock:
            if self._stop.is_set():
                return
            previous = self._file_offers.get(key)
            if previous is not None:
                if silent:
                    return
                old = previous["metadata"]
                if any(old[field] != metadata[field] for field in ("file_name", "file_size", "sha256")):
                    raise ValueError("ID tệp đã được dùng cho nội dung khác")
                if old == metadata:
                    return
            self._file_offers[key] = {"metadata": dict(metadata), "source": source, "unread": unread}
            if previous is not None:
                self.ui_queue.put({"event": "FILE_OFFER_UPDATED", "metadata": dict(metadata), "source": source})
                return
            badge = f" (Chưa đọc: {unread})" if unread else ""
            details = {"event": "FILE_OFFER", "metadata": dict(metadata), "source": source, "silent": silent}
            if not silent:
                details["text"] = (
                    f"[FILE] {source} chia sẻ {metadata['file_name']} "
                    f"({format_bytes(metadata['file_size'])}){badge}. "
                    f"Dùng /download {key[0]} {key[1]} để tải."
                )
            self.ui_queue.put(details)

    def get_file_offers(self) -> list[dict]:
        """Cả hai: lấy bản sao các tệp được chia sẻ trong phiên chạy."""
        with self._connections_lock:
            return [dict(offer, metadata=dict(offer["metadata"]))
                    for offer in self._file_offers.values()]

    def download_offered_file(self, sender_id: str, transfer_id: str) -> None:
        """Client: tải hoặc thử lại tệp đã nhận theo đúng người gửi và ID."""
        with self._connections_lock:
            offer = self._file_offers.get((sender_id, transfer_id))
        if offer is None:
            raise ValueError("Không tìm thấy tệp nhận được; dùng /files để xem danh sách")
        self.download_file(dict(offer["metadata"]), offer["source"], offer["unread"], retry=True)

    def download_file(self, metadata: dict, source: str, unread: int = 0, *, retry: bool = False) -> None:
        """Khởi động lượt tải và chuyển trạng thái về Event Queue."""
        key = (metadata["sender_id"], metadata["transfer_id"])
        name = metadata["file_name"]
        badge = f" (Chưa đọc: {unread})" if unread else ""
        if self._stop.is_set() or not self.chat_manager.begin_file_download(key, retry=retry):
            return
        label = f"{name} [{metadata['transfer_id'][:8]}]"
        self._file_event("FILE_RECEIVED",
                         f"[FILE] {source} chia sẻ {label} ({format_bytes(metadata['file_size'])}){badge}. Đang tải.",
                         metadata=metadata, source=source)
        last_percent = 0

        def progress(current: int, total: int) -> None:
            nonlocal last_percent
            percent = current * 100 // total if total else 100
            if percent == 100 or percent >= last_percent + 10:
                last_percent = percent
                self._file_event("FILE_PROGRESS", f"[FILE] {label} {format_progress_bar(current, total)}",
                                 metadata=metadata, current=current, total=total)

        def complete(saved_path: str) -> None:
            self.chat_manager.set_file_status(key, "Đã tải")
            self._file_event("FILE_COMPLETE", f"[FILE] Đã tải {label} → {saved_path}",
                             metadata=metadata, path=saved_path)

        def error(exc: Exception) -> None:
            self.chat_manager.set_file_status(key, "Tải lỗi")
            self._file_event("FILE_ERROR", f"[FILE LỖI] {label}: {exc}", metadata=metadata)

        try:
            self.file_manager.fetch_file(metadata, on_progress=progress, on_complete=complete,
                                         on_error=error, resume=True)
        except (OSError, ValueError, FileTransferError) as exc:
            error(exc)

    def _file_event(self, event: str, text: str, **details) -> None:
        """Đưa thông báo tệp tới giao diện mà không ghi lên dòng nhập."""
        if not self._stop.is_set():
            self.ui_queue.put({"event": event, "text": text, **details})

    def _on_upload_event(self, event: str, metadata, address: tuple, current: int) -> None:
        if not self._stop.is_set():
            self.ui_queue.put({"event": event, "metadata": metadata.to_dict(),
                               "endpoint": f"{address[0]}:{address[1]}",
                               "current": current, "total": metadata.file_size})

    def _on_file_server_error(self, transfer_id: str, name: str, ip: str, reason: str) -> None:
        label = name or transfer_id or "Yêu cầu tệp"
        self._file_event("FILE_UPLOAD_ERROR", f"[FILE LỖI] Gửi {label} tới {ip}: {reason}")

    def leave(self, peer_id: str | None = None) -> None:
        """Cả hai: gửi CHAT_CLOSE rồi đóng phòng hiện tại hoặc peer_id chỉ định."""
        session = None
        sender = None
        with self._connections_lock:
            if peer_id is not None:
                session = self._sessions.pop(peer_id, None)
                if self._active_session is session:
                    self._active_session = None
            else:
                session = self._active_session
                if session is not None:
                    self._active_session = None
                    self._sessions.pop(session.peer_id, None)

            if session is not None:
                sender = self._senders.pop(session.peer_id, None)
                self._connections.discard(session.conn)

        if session is None:
            self._print("Không có phòng chat nào đang mở để rời.")
            return

        if self.chat_manager.get_active_conversation() == session.peer_id:
            self.chat_manager.leave_conversation()
        if session.heartbeat:
            session.heartbeat.stop()
        try:
            if sender is not None:
                done = threading.Event()
                sender.send(build_chat_control(TYPE_CHAT_CLOSE, self.peer_id), done)
                done.wait(TCP_CLOSE_GRACE)
        except OSError:
            pass
        finally:
            discarded = sender.stop() if sender else 0
            session.close()
            if discarded:
                self._notify_send_failure(session, discarded, "Đã rời phiên chat")
        self._tcp_event(session.peer_id, "closed", "Đã ngắt kết nối TCP")
        self._print(f"[TCP] Đã đóng kết nối và rời phòng chat với {self._peer_name(session.peer_id)}")

    def create_group(self, name: str, peer_ids: list[str]) -> str:
        """Host: mời nhiều peer bằng các worker rồi mở phòng nhóm."""
        room = self.group_manager.create_group(name, peer_ids)
        self.chat_manager.leave_conversation()
        with self._connections_lock:
            self._active_group_id = room.group_id
            self._group_unread_counts[room.group_id] = 0
        self._print(f"[GROUP] Đã mở {room.name} ({room.group_id}); gõ tin để gửi cho nhóm")
        return room.group_id

    def resolve_group_id(self, group_ref: str) -> str:
        """Cả hai: tìm phòng theo ID hoặc tên duy nhất trên máy này."""
        group_ref = group_ref.strip()
        if self.group_manager.get_room(group_ref) is not None:
            return group_ref
        matches = [room["group_id"] for room in self.group_manager.list_rooms()
                   if room["name"].casefold() == group_ref.casefold()]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ValueError("Có nhiều phòng cùng tên; dùng group_id từ /group list")
        raise ValueError(f"Không tìm thấy phòng nhóm '{group_ref}'; dùng /group list")

    def open_group(self, group_id: str, *, show_history: bool = True) -> None:
        """Cả hai: chọn phòng theo ID hoặc tên mà không đóng Private Chat."""
        group_id = self.resolve_group_id(group_id)
        room = self.group_manager.get_room(group_id)
        if room is None:
            raise ValueError("Không tìm thấy phòng nhóm")
        self.chat_manager.leave_conversation()
        with self._connections_lock:
            self._active_group_id = group_id
            self._group_unread_counts[group_id] = 0
        self._print(f"[GROUP] Đang ở {room.name} ({group_id})")
        if show_history:
            self._print_group_history(room.snapshot()["history"])

    def get_group_history(self, group_ref: str | None = None) -> tuple[str, list[dict]]:
        """Cả hai: đọc lịch sử của phòng đang mở hoặc phòng đã đóng."""
        if group_ref is None:
            with self._connections_lock:
                group_ref = self._active_group_id
        if group_ref is None:
            raise ValueError("Chưa chọn phòng nhóm; dùng /group history <group_id|tên>")
        group_ref = group_ref.strip()
        room = self.group_manager.get_room(group_ref)
        if room is not None:
            return room.name, room.snapshot()["history"]
        with self._connections_lock:
            saved = self._group_history_archive.get(group_ref)
            if saved is not None:
                return saved["name"], [dict(item) for item in saved["history"]]
        rooms = {room["group_id"]: room for room in self.group_manager.list_rooms()}
        with self._connections_lock:
            archived = {group_id: {"name": room["name"],
                                   "history": [dict(message) for message in room["history"]]}
                        for group_id, room in self._group_history_archive.items()}
        rooms = {**archived, **rooms}
        if group_ref in rooms:
            snapshot = rooms[group_ref]
        else:
            matches = [room for room in rooms.values()
                       if room["name"].casefold() == group_ref.casefold()]
            if len(matches) > 1:
                raise ValueError("Có nhiều phòng cùng tên; dùng group_id để xem lịch sử")
            if not matches:
                raise ValueError(f"Không tìm thấy lịch sử nhóm '{group_ref}'")
            snapshot = matches[0]
        return snapshot["name"], snapshot["history"]

    def _print_group_history(self, history: list[dict]) -> None:
        """Cả hai: hiển thị tin nhóm theo thứ tự lưu trong bộ nhớ."""
        self._print(f"--- Lịch sử nhóm ({len(history)} tin) ---")
        for message in history:
            sender = "Tôi" if message["sender_id"] == self.peer_id else self._peer_name(message["sender_id"])
            self._print(f"  [{sender}]: {self.chat_manager.history_content(message)}")

    def get_group_unread_count(self, group_ref: str) -> int:
        """Cả hai: lấy số tin chưa đọc của một phòng nhóm."""
        group_id = self.resolve_group_id(group_ref)
        with self._connections_lock:
            return self._group_unread_counts.get(group_id, 0)

    def send_group_chat(self, content: str) -> None:
        """Cả hai: gửi văn bản tới phòng nhóm đang chọn."""
        with self._connections_lock:
            group_id = self._active_group_id
        if group_id is None:
            raise ValueError("Chưa chọn phòng nhóm")
        self.group_manager.send_chat(group_id, content)

    def leave_group(self, group_id: str | None = None) -> None:
        """Rời nhóm theo ID hoặc tên và lưu lịch sử cục bộ."""
        if group_id is None:
            with self._connections_lock:
                group_id = self._active_group_id
        if group_id is None:
            raise ValueError("Chưa chọn phòng nhóm")
        group_id = self.resolve_group_id(group_id)
        self.group_manager.leave_group(group_id)
        with self._connections_lock:
            if self._active_group_id == group_id:
                self._active_group_id = None
            self._group_unread_counts.pop(group_id, None)

    def get_active_group(self) -> str | None:
        """Cả hai: đọc ID phòng nhóm đang mở dưới lock."""
        with self._connections_lock:
            return self._active_group_id

    def back_group(self) -> None:
        """Cả hai: về sảnh mà vẫn duy trì socket của nhóm."""
        with self._connections_lock:
            self._active_group_id = None
            private = self._active_session
        if private is not None:
            self.chat_manager.open_conversation(private.peer_id)

    def _on_group_event(self, event: str, room, detail: dict | None) -> None:
        """Cả hai: hiển thị tin và thay đổi thành viên nhóm từ worker."""
        if event in ("typing", "read_receipt"):
            self.ui_queue.put({"event": "TYPING" if event == "typing" else "MESSAGE_READ",
                               "conversation": ("group", room.group_id), **detail})
            return
        if event == "file_updated":
            sender = self._peer_name(detail["sender_id"])
            self._offer_file(detail["file_metadata"], f"{sender} trong nhóm {room.name}", 0)
            return
        if event == "tx":
            self._send_event("group", room.group_id, **detail)
            return
        if event == "metadata_tx":
            self.ui_queue.put({"event": "FILE_METADATA_TX", **detail})
            return
        self.ui_queue.put({"event": "GROUP_EVENT", "action": event, "group_id": room.group_id,
                           "name": room.name, "detail": detail})
        if event == "closed":
            snapshot = room.snapshot()
            with self._connections_lock:
                was_active = self._active_group_id == room.group_id
                if was_active:
                    self._active_group_id = None
                self._group_unread_counts.pop(room.group_id, None)
                self._group_history_archive[room.group_id] = snapshot
                private = self._active_session
            if was_active and private is not None:
                self.chat_manager.open_conversation(private.peer_id)
            text = f"Đã rời nhóm {room.name}" if detail and detail.get("left") else f"Phòng {room.name} đã đóng"
            self._print(f"[GROUP] {text}")
        elif event == "invited":
            self._print(f"[GROUP] Đã tham gia {room.name} ({room.group_id}); dùng /group open {room.group_id}")
        elif event == "history_synced" and detail is not None:
            for record in room.snapshot()["history"]:
                metadata = record.get("file_metadata")
                if metadata and metadata["sender_id"] != self.peer_id:
                    sender = self._peer_name(metadata["sender_id"])
                    self._offer_file(metadata, f"{sender} trong nhóm {room.name}", 0, silent=True)
            self._print(f"[GROUP] Đã đồng bộ {detail['count']} tin lịch sử của {room.name}")
            if self.get_active_group() == room.group_id:
                self._print_group_history(room.snapshot()["history"])
        elif event in ("joined", "invite_accepted") and detail is not None:
            self._print(f"[GROUP] {self._peer_name(detail['peer_id'])} đã tham gia nhóm {room.name}")
        elif event in ("message", "file") and detail is not None:
            unread = 0
            with self._connections_lock:
                active = self._active_group_id == room.group_id
                if not active:
                    unread = self._group_unread_counts.get(room.group_id, 0) + 1
                    self._group_unread_counts[room.group_id] = unread
            sender = self._peer_name(detail["sender_id"])
            if event == "file":
                self._offer_file(detail["file_metadata"], f"{sender} trong nhóm {room.name}", unread)
            elif active:
                self._print(f"\n[GROUP {room.name}] {sender}: {detail['content']}")
            else:
                self._print(f"\n[GROUP] Tin mới trong {room.name} từ {sender} "
                            f"(Chưa đọc: {unread}). Dùng /group open {room.group_id} để vào xem.")
        elif event == "invite_failed" and detail is not None:
            self._print(f"[GROUP] Không mời được {self._peer_name(detail['peer_id'])}: {detail['reason']}")
        elif event == "left" and detail is not None:
            self._print(f"[GROUP] {self._peer_name(detail['peer_id'])} đã rời {room.name}")
        elif event == "disconnected" and detail is not None:
            self._print(f"[GROUP] Mất link với {self._peer_name(detail['peer_id'])} trong {room.name}")
        elif event == "error" and detail is not None:
            self._print(f"[GROUP] Lỗi {room.name}: {detail['reason']}")

    def _peer_name(self, peer_id: str) -> str:
        """Cả hai: lấy tên hiển thị từ registry nếu có."""
        peer = self.registry.get_peer(peer_id)
        return peer["name"] if peer else peer_id

    def _on_peer_event(self, event: str, peer: dict) -> None:
        """Cả hai: thông báo trạng thái hiện diện của peer qua UDP."""
        self.chat_manager.remember_peer(peer["peer_id"], peer["name"])
        status = "offline" if event == "offline" else peer["status"]
        self.ui_queue.put({"event": "PEER_PRESENCE", "action": event, "peer": dict(peer, status=status)})
        if event == "offline":
            with self._connections_lock:
                session = self._sessions.get(peer["peer_id"])
            if session is not None:
                if session.closed.is_set():
                    self._on_close(session)
                elif session.heartbeat is not None:
                    session.heartbeat.probe()
            self.group_manager.probe_peer(peer["peer_id"])
        self._print(f"[UDP] {peer['name']} ({peer['peer_id']}) status: {status}")

    def _print(self, message: str) -> None:
        """Điều phối hiển thị các thông báo nền qua Event Queue."""
        self.ui_queue.put({"event": "OUTPUT", "text": message})


def main() -> None:
    """Cả hai: khởi động ứng dụng và xử lý lệnh người dùng."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="LAN Chat: UDP discovery và TCP chat")
    parser.add_argument("--name", required=True)
    parser.add_argument("--port", type=int, default=DEFAULT_TCP_PORT)
    parser.add_argument("--broadcast", default=BROADCAST_IP,
                        help="auto: tự tính từ card LAN, hoặc nhập IPv4 broadcast cụ thể")
    parser.add_argument("--profile", default="default", help="Profile cục bộ; mỗi phiên chạy đồng thời dùng profile riêng")
    args = parser.parse_args()
    terminal = nullcontext()
    read_line = input
    if sys.stdin.isatty() and sys.stdout.isatty():
        try:
            from prompt_toolkit import PromptSession
            from prompt_toolkit.patch_stdout import patch_stdout
        except ImportError:
            parser.exit(1, "Thiếu prompt_toolkit. Cài bằng: python -m pip install -r requirements.txt\n")
        read_line = PromptSession().prompt
        terminal = patch_stdout()
    try:
        app = ChatApp(args.name, args.port, args.broadcast, profile_dir=profile_path(args.profile))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    with terminal:
        output = threading.Thread(target=_consume_ui_events, args=(app.ui_queue,), name="CLI-output")
        output.start()
        try:
            _run_console(app, read_line)
        finally:
            try:
                app.stop()
            finally:
                app.ui_queue.put(None)
                output.join()


def _consume_ui_events(events: queue.Queue) -> None:
    """In sự kiện hiển thị. prompt_toolkit giữ dòng đang nhập khi in nền."""
    while (event := events.get()) is not None:
        if "text" in event:
            print(event["text"], flush=True)


def _file_path(argument: str) -> str:
    """Đọc cả phần đường dẫn, giữ dấu cách và dấu gạch chéo Windows."""
    path = argument.strip()
    if path.startswith(('"', "'")):
        if len(path) < 2 or path[-1] != path[0]:
            raise ValueError("Đường dẫn thiếu dấu ngoặc đóng")
        path = path[1:-1]
    if not path:
        raise ValueError("Nhập đường dẫn tệp sau /sendfile hoặc /group sendfile")
    return path


def _run_console(app: ChatApp, read_line) -> None:
    """Chạy vòng nhập lệnh và chuyển thao tác tới ChatApp."""
    emit = app._print
    try:
        app.start()
        emit(f"[UDP] Broadcast {app.discovery.broadcast_ip}:{app.discovery.udp_port}")
        emit(f"Đang chạy: {app.name}, TCP {app.port}, ID {app.peer_id}")
        emit("Lệnh: /list, /chat <peer_id>, /sendfile <path>, /files, /download <sender_id> <transfer_id>, /group, /back, /leave, /history, /status, /help, /quit")
        while True:
            line = read_line("> ").strip()
            if not line:
                continue
            if line == "/quit":
                break
            try:
                if line == "/list":
                    peers = app.registry.get_online_peers()
                    for peer in peers:
                        unread = app.chat_manager.get_unread_count(peer["peer_id"])
                        unread_badge = f" [Mới: {unread}]" if unread > 0 else ""
                        emit(f"{peer['peer_id']}  {peer['name']}  "
                              f"{peer['ip']}:{peer['tcp_port']}  {peer['status']}{unread_badge}")
                    if not peers:
                        emit("Chưa tìm thấy peer")
                elif line.startswith("/chat "):
                    target = line[6:].strip()
                    app.select_peer(target)
                elif line == "/sendfile" or line.startswith("/sendfile "):
                    app.share_file(_file_path(line[len("/sendfile"):]))
                elif line == "/files":
                    offers = app.get_file_offers()
                    for offer in offers:
                        meta = offer["metadata"]
                        emit(f"{offer['source']} · {meta['file_name']} "
                             f"({format_bytes(meta['file_size'])}) · "
                             f"/download {meta['sender_id']} {meta['transfer_id']}")
                    if not offers:
                        emit("Chưa có tệp nhận được trong phiên này")
                elif line == "/download" or line.startswith("/download "):
                    parts = line.split()
                    if len(parts) != 3:
                        raise ValueError("Dùng /download <sender_id> <transfer_id>; xem ID bằng /files")
                    app.download_offered_file(parts[1], parts[2])
                elif line == "/group" or line.startswith("/group "):
                    file_parts = line.split(maxsplit=2)
                    if file_parts[1:2] == ["sendfile"]:
                        app.share_file(_file_path(file_parts[2] if len(file_parts) == 3 else ""),
                                       group=True)
                        continue
                    parts = shlex.split(line)
                    action = parts[1] if len(parts) > 1 else "help"
                    if action == "create" and len(parts) >= 5:
                        app.create_group(parts[2], parts[3:])
                    elif action == "list" and len(parts) == 2:
                        rooms = app.group_manager.list_rooms()
                        for room in rooms:
                            unread = app.get_group_unread_count(room["group_id"])
                            unread_badge = f" [Mới: {unread}]" if unread else ""
                            emit(f"{room['group_id']}  {room['name']}  "
                                  f"({len(room['members'])} thành viên){unread_badge}")
                        if not rooms:
                            emit("Chưa có phòng nhóm")
                    elif action == "open" and len(parts) == 3:
                        app.open_group(parts[2])
                    elif action == "history" and len(parts) <= 3:
                        name, history = app.get_group_history(parts[2] if len(parts) == 3 else None)
                        emit(f"[GROUP] {name}")
                        app._print_group_history(history)
                    elif action == "members" and len(parts) <= 3:
                        group_id = parts[2] if len(parts) == 3 else app.get_active_group()
                        if group_id is not None:
                            group_id = app.resolve_group_id(group_id)
                        room = app.group_manager.get_room(group_id) if group_id else None
                        if room is None:
                            raise ValueError("Chưa chọn phòng nhóm")
                        emit("Thành viên: " + ", ".join(
                            app._peer_name(pid) for pid in room.snapshot()["members"]))
                    elif action == "leave" and len(parts) <= 3:
                        app.leave_group(parts[2] if len(parts) == 3 else None)
                    elif action == "invite" and len(parts) >= 4:
                        app.group_manager.invite_peers(app.resolve_group_id(parts[2]), parts[3:])
                    elif action == "close" and len(parts) == 3:
                        app.group_manager.close_group(app.resolve_group_id(parts[2]))
                    elif action == "back" and len(parts) == 2:
                        app.back_group()
                        emit("Đã về sảnh; phòng nhóm vẫn kết nối")
                    else:
                        emit('Nhóm: /group create "Tên nhóm" <peer_id1> <peer_id2> [...], '
                              '/group list, /group open <group_id|tên>, /group history [group_id|tên], '
                              '/group members [group_id|tên], '
                               '/group sendfile <path>, /group back, /group leave [group_id|tên], '
                              '/group invite <group_id|tên> <peer_id> [...], /group close <group_id|tên>')
                elif line == "/back":
                    if app.get_active_group():
                        app.back_group()
                        emit("[GROUP] Đã về sảnh; phòng nhóm vẫn kết nối")
                    else:
                        prev_id = app.back()
                        if prev_id:
                            emit(f"[TCP] Đã quay về màn hình ngoài (sảnh chờ). Kết nối với {app._peer_name(prev_id)} vẫn được duy trì.")
                        else:
                            emit("Bạn đang ở màn hình ngoài rồi.")
                elif line.startswith("/leave"):
                    parts = line.split(maxsplit=1)
                    target = parts[1].strip() if len(parts) > 1 else None
                    app.leave(target)
                elif line.startswith("/history"):
                    parts = line.split(maxsplit=1)
                    target = parts[1].strip() if len(parts) > 1 else None
                    if not target:
                        target = app.chat_manager.get_active_conversation()
                    if target:
                        hist = app.chat_manager.get_history(target)
                        emit(f"--- Lịch sử với {app._peer_name(target)} ({len(hist)} tin) ---")
                        for m in hist:
                            sender = "Tôi" if m.get("is_me") else m.get("sender_name", m.get("sender_id"))
                            prefix = "[HỆ THỐNG]" if m.get("kind") == "system" else f"[{sender}]"
                            emit(f"  {prefix}: {app.chat_manager.history_content(m)}")
                    else:
                        emit("Chưa chọn phòng chat nào; dùng /history <peer_id> hoặc /chat <peer_id>")
                elif line.startswith("/status "):
                    app.discovery.set_status(line[8:].strip())
                elif line == "/help":
                    emit("/list, /chat <peer_id>, /sendfile <path>, /back, /leave [peer_id], /history [peer_id], "
                          "/files, /download <sender_id> <transfer_id> (tải hoặc thử lại tệp nhận), "
                          "/status <online|away>, /group (xem lệnh nhóm), /quit")
                elif line.startswith("/"):
                    emit("Lệnh không hợp lệ; dùng /help")
                else:
                    if app.get_active_group():
                        app.send_group_chat(line)
                    else:
                        app.send_chat(line)
            except (OSError, ValueError, EOFError) as exc:
                emit(f"[LỖI] {exc}")
    except (KeyboardInterrupt, EOFError):
        pass
    except (OSError, ValueError) as exc:
        emit(f"[LỖI KHỞI ĐỘNG] {exc}")


if __name__ == "__main__":
    main()
