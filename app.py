"""Điều phối UDP discovery và một phòng chat TCP hai chiều."""

import argparse
from contextlib import nullcontext
from pathlib import Path
import queue
import shlex
import socket
import sys
import threading
import uuid

from config import BROADCAST_IP, DEFAULT_TCP_PORT
from file_transfer import FileTransferError, FileTransferManager, format_bytes, format_progress_bar
from peer_registry import PeerRegistry
from protocol import (TYPE_CHAT, TYPE_CHAT_ACCEPT, TYPE_CHAT_CLOSE,
                      TYPE_CHAT_OPEN, TYPE_CHAT_REJECT, TYPE_FILE_ANNOUNCE, build_chat_control,
                      build_chat_message, recv_frame, validate_tcp_message)
from tcp_transport import (ChatSession, accept_loop, close_connection,
                           connect_to_peer, create_tcp_listener, receive_loop,
                           send_message)
from udp_discovery import UDPDiscovery
from chat_manager import ChatManager
from group_chat import GroupChatManager
from protocol import TYPE_GROUP_INVITE

HANDSHAKE_TIMEOUT = 5.0


class SessionSender:
    """Hàng đợi gửi (TX Queue) bất đồng bộ cho một phiên chat TCP Full-Duplex.
    
    Áp dụng nguyên lý Single-Writer: Một worker thread chuyên trách rút từng frame
    từ tx_queue để gửi tuần tự qua socket, đảm bảo gửi Non-blocking O(1),
    không làm đơ UI và hoàn toàn loại trừ nguy cơ đan xen byte (Frame Interleaving).
    """

    def __init__(self, session: ChatSession) -> None:
        self.session = session
        self.tx_queue: queue.Queue = queue.Queue()
        self.stop_event = threading.Event()
        self.thread = threading.Thread(
            target=self._sender_loop,
            daemon=True,
            name=f"TCP-TX-{session.peer_id[:8]}",
        )
        self.thread.start()

    def send(self, message: dict) -> None:
        """Đẩy gói tin vào hàng đợi gửi TX (Non-blocking O(1)), UI không bao giờ bị đơ."""
        if self.stop_event.is_set() or self.session.closed.is_set():
            raise OSError("Phiên chat đã đóng")
        self.tx_queue.put(message)

    def _sender_loop(self) -> None:
        """Worker thread chuyên trách rút gói tin trong tx_queue để gửi tuần tự."""
        while not self.stop_event.is_set() and not self.session.closed.is_set():
            try:
                message = self.tx_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if message is None:
                break
            try:
                self.session.send(message)
            except OSError:
                break

    def stop(self) -> None:
        """Dừng luồng gửi và giải phóng queue."""
        self.stop_event.set()
        try:
            self.tx_queue.put_nowait(None)
        except Exception:
            pass


class ChatApp:
    """Cả hai: một peer có thể mở hoặc nhận phòng chat 1–1."""

    def __init__(self, name: str, port: int = DEFAULT_TCP_PORT,
                 broadcast_ip: str = BROADCAST_IP, udp_port: int | None = None,
                 *, downloads_dir: str = "downloads") -> None:
        """Cả hai: tạo danh tính, registry và trạng thái kết nối."""
        self.peer_id = uuid.uuid4().hex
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
                                              self._on_group_event)
        # Địa chỉ chia sẻ được lấy từ socket chat của phiên hoặc phòng đã chọn.
        self.file_manager = FileTransferManager(self.peer_id, "0.0.0.0", downloads_dir)
        self._active_group_id: str | None = None
        self._group_unread_counts: dict[str, int] = {}
        self._group_history_archive: dict[str, dict] = {}

        options = {"broadcast_ip": broadcast_ip, "on_peer_event": self._on_peer_event}
        if udp_port is not None:
            options["udp_port"] = udp_port
        self.discovery = UDPDiscovery(self.peer_id, name, port, self.registry, **options)
        self._listener: socket.socket | None = None
        self._stop = threading.Event()
        self._connections: set[socket.socket] = set()
        self._sessions: dict[str, ChatSession] = {}
        self._senders: dict[str, SessionSender] = {}
        self._active_session: ChatSession | None = None
        self._pending_outgoing: str | None = None
        self._pending_incoming = False
        self._incoming_ready = threading.Event()
        self._connections_lock = threading.Lock()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        """Cả hai: mở TCP listener trước khi công bố HELLO qua UDP."""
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
            self._sessions.clear()
            self._senders.clear()
            self._active_session = None
        for sender in senders:
            sender.stop()
        for session in sessions:
            session.close()
        for conn in connections:
            close_connection(conn)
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
        try:
            conn.settimeout(HANDSHAKE_TIMEOUT)
            opening = recv_frame(conn)
            if opening is None:
                raise EOFError("Peer đóng trước CHAT_OPEN")
            validate_tcp_message(opening)
            if opening["type"] == TYPE_GROUP_INVITE:
                group_accepted = self.group_manager.accept_invite(conn, opening)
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
                           and self._active_session is None
                           and not self._pending_incoming
                           and (pending is None or
                                (pending == peer_id and self.peer_id > peer_id)))
                if allowed:
                    self._pending_incoming = True
                    self._incoming_ready.clear()
                    reserved = True
                    if pending == peer_id:
                        self._pending_outgoing = None
            if not allowed:
                reason = ("duplicate" if pending == peer_id
                          and self.peer_id < peer_id else "busy")
                send_message(conn, build_chat_control(TYPE_CHAT_REJECT,
                                                      self.peer_id, reason))
                return

            session = ChatSession(peer_id, conn, "incoming")
            sender = SessionSender(session)
            with self._connections_lock:
                if self._stop.is_set():
                    sender.stop()
                    raise OSError("Ứng dụng đang dừng")
                self._sessions[peer_id] = session
                self._senders[peer_id] = sender
                self._active_session = session
                self._pending_incoming = False
                reserved = False
                activated = True
            # Người nhận chưa tự gõ /chat nên chưa mở phòng trong ChatManager (vẫn ở màn hình ngoài)
            send_message(conn, build_chat_control(TYPE_CHAT_ACCEPT, self.peer_id))
            conn.settimeout(None)
            self._start_receiver(session)
            self._print(f"\n[TCP] {self._peer_name(peer_id)} đã mở kết nối chat từ {address[0]}! "
                        f"Dùng /chat {peer_id} để vào phòng trò chuyện.")
        except (OSError, EOFError, ValueError, UnicodeError) as exc:
            if activated:
                self._on_close(session)
            if not self._stop.is_set():
                self._print(f"[TCP] Không mở được chat đến từ {address[0]}: {exc}")
        finally:
            if reserved:
                with self._connections_lock:
                    self._pending_incoming = False
            if reserved or activated:
                self._incoming_ready.set()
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

    def select_peer(self, peer_id: str) -> None:
        """Client: mở một kết nối và bắt tay CHAT_OPEN/CHAT_ACCEPT, hoặc mở lại phiên cũ."""
        peer = self.registry.get_peer(peer_id)
        if peer is None:
            raise ValueError("Không tìm thấy peer; dùng /list để xem peer_id")
        with self._connections_lock:
            self._active_group_id = None

        with self._connections_lock:
            if self._active_session is not None:
                if self._active_session.peer_id == peer_id:
                    self.chat_manager.open_conversation(peer_id)
                    self._print(f"[TCP] Đã ở trong phòng chat với {peer['name']}")
                    return
                # Đang chat với người khác: tạm thời đưa phiên cũ vào chạy nền và switch phòng
                old_name = self._peer_name(self._active_session.peer_id)
                self._print(f"[TCP] Tạm thời rời phòng chat với {old_name} (chạy nền)")
                self._active_session = None
                self.chat_manager.leave_conversation()

            # Đang ở sảnh ngoài: kiểm tra xem đã có sẵn kết nối TCP còn sống với peer này chưa
            existing_session = self._sessions.get(peer_id)
            if existing_session is not None and not existing_session.closed.is_set():
                self._active_session = existing_session
                history = self.chat_manager.open_conversation(peer_id)
                self._print(f"[TCP] Đã vào phòng chat với {peer['name']}")
                if history:
                    self._print(f"--- Lịch sử hội thoại ({len(history)} tin) ---")
                    for m in history:
                        sender = "Tôi" if m.get("is_me") else m.get("sender_name", m.get("sender_id"))
                        prefix = "[HỆ THỐNG]" if m.get("kind") == "system" else f"[{sender}]"
                        self._print(f"  {prefix}: {self.chat_manager.history_content(m)}")
                return

            if self._pending_outgoing or self._pending_incoming:
                raise ValueError("Đang thiết lập một phòng chat khác")
            self._pending_outgoing = peer_id
            self._incoming_ready.clear()

        conn = None
        session = None
        expect_incoming = False
        try:
            conn = connect_to_peer(peer["ip"], peer["tcp_port"])
            with self._connections_lock:
                self._connections.add(conn)
            conn.settimeout(HANDSHAKE_TIMEOUT)
            send_message(conn, build_chat_control(TYPE_CHAT_OPEN, self.peer_id))
            reply = recv_frame(conn)
            if reply is None:
                raise EOFError("Peer đóng trước CHAT_ACCEPT")
            validate_tcp_message(reply)
            if reply["type"] == TYPE_CHAT_REJECT:
                expect_incoming = (reply["reason"] == "duplicate"
                                   and self.peer_id > peer_id)
                raise ValueError(f"Peer từ chối chat: {reply['reason']}")
            if reply["type"] != TYPE_CHAT_ACCEPT or reply["peer_id"] != peer_id:
                raise ValueError("CHAT_ACCEPT không khớp peer đã chọn")
            conn.settimeout(None)
            with self._connections_lock:
                if (self._pending_outgoing == peer_id
                        and self._active_session is None and not self._stop.is_set()):
                    session = ChatSession(peer_id, conn, "outgoing")
                    sender = SessionSender(session)
                    self._sessions[peer_id] = session
                    self._senders[peer_id] = sender
                    self._active_session = session
                    self._pending_outgoing = None
            if session is not None:
                self.chat_manager.open_conversation(peer_id)
                self._start_receiver(session)
                self._print(f"[TCP] Đã kết nối tới {peer['name']}; hai bên có thể nhắn tin")
        except (OSError, EOFError, ValueError, UnicodeError):
            if session is not None:
                self._on_close(session)
            else:
                with self._connections_lock:
                    incoming_winning = (self._pending_incoming
                                        and self._pending_outgoing != peer_id)
                if incoming_winning or expect_incoming:
                    self._incoming_ready.wait(HANDSHAKE_TIMEOUT)
                with self._connections_lock:
                    winner = (self._active_session is not None
                              and self._active_session.peer_id == peer_id)
                if not winner:
                    raise
        finally:
            with self._connections_lock:
                if self._pending_outgoing == peer_id:
                    self._pending_outgoing = None
                if session is None and conn is not None:
                    self._connections.discard(conn)
            if session is None and conn is not None:
                close_connection(conn)

    def _start_receiver(self, session: ChatSession) -> None:
        """Cả hai: khởi động một thread đọc duy nhất cho socket của phiên."""
        worker = threading.Thread(target=receive_loop,
                                  args=(session, self._stop, self.on_message,
                                        self._on_close), name="TCP-receiver",
                                  daemon=True)
        self._start_worker(worker)

    def _on_close(self, session: ChatSession) -> None:
        """Cả hai: bỏ phiên đã đóng và xóa socket khỏi tập đang mở."""
        with self._connections_lock:
            self._connections.discard(session.conn)
            if self._sessions.get(session.peer_id) is session:
                del self._sessions[session.peer_id]
            sender = self._senders.pop(session.peer_id, None)
            was_active = self._active_session is session
            if was_active:
                self._active_session = None
        if sender:
            sender.stop()
        session.close()
        self.chat_manager.on_peer_disconnected(session.peer_id)
        if was_active and not self._stop.is_set():
            self._print(f"[TCP] Chat với {self._peer_name(session.peer_id)} đã kết thúc")

    def send_chat(self, content: str) -> None:
        """Cả hai: chuẩn bị qua ChatManager và gửi CHAT bất đồng bộ qua TX Queue."""
        with self._connections_lock:
            session = self._active_session
            sender = self._senders.get(session.peer_id) if session else None
        if session is None:
            raise ValueError("Chưa có phòng chat; dùng /chat <peer_id>")

        # 1. ChatManager chuẩn bị gói tin, gán msg_id, timestamp, lưu lịch sử
        packet = self.chat_manager.prepare_outgoing_message(session.peer_id, content)

        # 2. Đẩy vào TX Queue của phiên để gửi bất đồng bộ (Non-blocking O(1))
        try:
            if sender is not None:
                sender.send(packet)
            else:
                session.send(packet)
        except OSError:
            self._on_close(session)
            raise

    def on_message(self, session: ChatSession, message: dict) -> None:
        """Cả hai: xử lý CHAT qua ChatManager và hiển thị lên giao diện."""
        if message["type"] == "ERROR":
            self.chat_manager.add_system_notice(
                session.peer_id, f"Lỗi nhận tin: {message['content']}"
            )
            self._print(f"[TCP] Lỗi nhận tin: {message['content']}")
        elif message["type"] == TYPE_FILE_ANNOUNCE:
            metadata = dict(message["file_metadata"], sender_ip=session.conn.getpeername()[0])
            sender_name = self._peer_name(session.peer_id)
            if self.chat_manager.record_private_file(session.peer_id, metadata, sender_name):
                unread = self.chat_manager.get_unread_count(session.peer_id)
                self._receive_file(metadata, sender_name, unread)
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

    def share_file(self, path: str, *, group: bool = False) -> threading.Thread:
        """Chụp đích hiện tại rồi chuẩn bị và chia sẻ tệp trên luồng nền."""
        with self._connections_lock:
            group_id = self._active_group_id
            session = self._active_session
            if self._stop.is_set():
                raise ValueError("Ứng dụng đang dừng")
            if group and group_id is None:
                raise ValueError("Chưa mở phòng nhóm")
            if not group and (group_id is not None or session is None
                              or self.chat_manager.get_active_conversation() != session.peer_id):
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
            self.chat_manager.set_file_status(key, "Đã chia sẻ")
            self._file_event("FILE_SHARED", f"[FILE] Đã chia sẻ {metadata['file_name']}")
        except (OSError, ValueError, FileTransferError) as exc:
            if metadata is not None:
                self.file_manager.server.unregister_file(metadata["transfer_id"])
            self._file_event("FILE_ERROR", f"[FILE LỖI] {Path(path).name}: {exc}")

    def _receive_file(self, metadata: dict, source: str, unread: int = 0) -> None:
        """Khởi động lượt tải và chuyển trạng thái về Event Queue."""
        key = (metadata["sender_id"], metadata["transfer_id"])
        name = metadata["file_name"]
        badge = f" (Chưa đọc: {unread})" if unread else ""
        if self._stop.is_set() or not self.chat_manager.begin_file_download(key):
            return
        label = f"{name} [{metadata['transfer_id'][:8]}]"
        self._file_event("FILE_RECEIVED",
                         f"[FILE] {source} chia sẻ {label} ({format_bytes(metadata['file_size'])}){badge}. Đang tải.")
        last_percent = 0

        def progress(current: int, total: int) -> None:
            nonlocal last_percent
            percent = current * 100 // total if total else 100
            if percent == 100 or percent >= last_percent + 10:
                last_percent = percent
                self._file_event("FILE_PROGRESS", f"[FILE] {label} {format_progress_bar(current, total)}")

        def complete(saved_path: str) -> None:
            self.chat_manager.set_file_status(key, "Đã tải")
            self._file_event("FILE_COMPLETE", f"[FILE] Đã tải {label} → {saved_path}")

        def error(exc: Exception) -> None:
            self.chat_manager.set_file_status(key, "Tải lỗi")
            self._file_event("FILE_ERROR", f"[FILE LỖI] {label}: {exc}")

        try:
            self.file_manager.fetch_file(metadata, on_progress=progress, on_complete=complete,
                                         on_error=error)
        except (OSError, ValueError, FileTransferError) as exc:
            error(exc)

    def _file_event(self, event: str, text: str) -> None:
        """Đưa thông báo tệp tới giao diện mà không ghi lên dòng nhập."""
        if not self._stop.is_set():
            self.ui_queue.put({"event": event, "text": text})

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

        if sender:
            sender.stop()
        if self.chat_manager.get_active_conversation() == session.peer_id:
            self.chat_manager.leave_conversation()
        try:
            session.send(build_chat_control(TYPE_CHAT_CLOSE, self.peer_id))
        except OSError:
            pass
        finally:
            session.close()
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

    def open_group(self, group_id: str) -> None:
        """Cả hai: chọn phòng theo ID hoặc tên mà không đóng Private Chat."""
        group_id = self.resolve_group_id(group_id)
        room = self.group_manager.get_room(group_id)
        if room is None:
            raise ValueError("Không tìm thấy phòng nhóm")
        self.chat_manager.leave_conversation()
        with self._connections_lock:
            self._active_group_id = group_id
            self._group_unread_counts[group_id] = 0
        snapshot = room.snapshot()
        self._print(f"[GROUP] Đang ở {snapshot['name']} ({group_id})")
        self._print_group_history(snapshot["history"])

    def get_group_history(self, group_ref: str | None = None) -> tuple[str, list[dict]]:
        """Cả hai: đọc lịch sử của phòng đang mở hoặc phòng đã đóng."""
        if group_ref is None:
            with self._connections_lock:
                group_ref = self._active_group_id
        if group_ref is None:
            raise ValueError("Chưa chọn phòng nhóm; dùng /group history <group_id|tên>")
        group_ref = group_ref.strip()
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
        """Cả hai: rời nhóm theo ID hoặc tên; host đóng phòng."""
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
            self._print(f"[GROUP] Phòng {room.name} đã đóng")
        elif event == "invited":
            self._print(f"[GROUP] Đã tham gia {room.name} ({room.group_id}); dùng /group open {room.group_id}")
        elif event in ("message", "file") and detail is not None:
            unread = 0
            with self._connections_lock:
                active = self._active_group_id == room.group_id
                if not active:
                    unread = self._group_unread_counts.get(room.group_id, 0) + 1
                    self._group_unread_counts[room.group_id] = unread
            sender = self._peer_name(detail["sender_id"])
            if event == "file":
                self._receive_file(detail["file_metadata"], f"{sender} trong nhóm {room.name}", unread)
            elif active:
                self._print(f"\n[GROUP {room.name}] {sender}: {detail['content']}")
            else:
                self._print(f"\n[GROUP] Tin mới trong {room.name} từ {sender} "
                            f"(Chưa đọc: {unread}). Dùng /group open {room.group_id} để vào xem.")
        elif event == "invite_failed" and detail is not None:
            self._print(f"[GROUP] Không mời được {self._peer_name(detail['peer_id'])}: {detail['reason']}")
        elif event == "left" and detail is not None:
            self._print(f"[GROUP] {self._peer_name(detail['peer_id'])} đã rời {room.name}")
        elif event == "error" and detail is not None:
            self._print(f"[GROUP] Lỗi {room.name}: {detail['reason']}")

    def _peer_name(self, peer_id: str) -> str:
        """Cả hai: lấy tên hiển thị từ registry nếu có."""
        peer = self.registry.get_peer(peer_id)
        return peer["name"] if peer else peer_id

    def _on_peer_event(self, event: str, peer: dict) -> None:
        """Cả hai: thông báo trạng thái hiện diện của peer qua UDP."""
        status = "offline" if event == "offline" else peer["status"]
        if event == "offline":
            self.chat_manager.on_peer_disconnected(peer["peer_id"])
        self._print(f"[UDP] {peer['name']} ({peer['peer_id']}) status: {status}")

    def _print(self, message: str) -> None:
        """Điều phối hiển thị các thông báo nền qua Event Queue."""
        self.ui_queue.put({"event": "OUTPUT", "text": message})


def main() -> None:
    """Cả hai: khởi động ứng dụng và xử lý lệnh người dùng."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="LAN Chat: UDP discovery và TCP chat")
    parser.add_argument("--name", required=True)
    parser.add_argument("--port", type=int, default=DEFAULT_TCP_PORT)
    parser.add_argument("--broadcast", default=BROADCAST_IP,
                        help="auto: tự tính từ card LAN, hoặc nhập IPv4 broadcast cụ thể")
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
    app = ChatApp(args.name, args.port, args.broadcast)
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
        emit("Lệnh: /list, /chat <peer_id>, /sendfile <path>, /group, /back, /leave, /history, /status, /help, /quit")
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
                    elif action == "back" and len(parts) == 2:
                        app.back_group()
                        emit("Đã về sảnh; phòng nhóm vẫn kết nối")
                    else:
                        emit('Nhóm: /group create "Tên nhóm" <peer_id1> <peer_id2> [...], '
                              '/group list, /group open <group_id|tên>, /group history [group_id|tên], '
                              '/group members [group_id|tên], '
                              '/group sendfile <path>, /group back, /group leave [group_id|tên]')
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
