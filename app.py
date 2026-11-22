"""Điều phối UDP discovery và một phòng chat TCP hai chiều."""

import argparse
import socket
import sys
import threading
import uuid

from config import BROADCAST_IP, DEFAULT_TCP_PORT
from peer_registry import PeerRegistry
from protocol import (TYPE_CHAT, TYPE_CHAT_ACCEPT, TYPE_CHAT_CLOSE,
                      TYPE_CHAT_OPEN, TYPE_CHAT_REJECT, build_chat_control,
                      build_chat_message, recv_frame, validate_tcp_message)
from tcp_transport import (ChatSession, accept_loop, close_connection,
                           connect_to_peer, create_tcp_listener, receive_loop,
                           send_message)
from udp_discovery import UDPDiscovery

HANDSHAKE_TIMEOUT = 5.0


class ChatApp:
    """Cả hai: một peer có thể mở hoặc nhận phòng chat 1–1."""

    def __init__(self, name: str, port: int = DEFAULT_TCP_PORT,
                 broadcast_ip: str = BROADCAST_IP, udp_port: int | None = None) -> None:
        """Cả hai: tạo danh tính, registry và trạng thái kết nối."""
        self.peer_id = uuid.uuid4().hex
        self.name = name
        self.port = port
        self.registry = PeerRegistry()
        options = {"broadcast_ip": broadcast_ip, "on_peer_event": self._on_peer_event}
        if udp_port is not None:
            options["udp_port"] = udp_port
        self.discovery = UDPDiscovery(self.peer_id, name, port, self.registry, **options)
        self._listener: socket.socket | None = None
        self._stop = threading.Event()
        self._connections: set[socket.socket] = set()
        self._sessions: dict[str, ChatSession] = {}
        self._active_session: ChatSession | None = None
        self._pending_outgoing: str | None = None
        self._pending_incoming = False
        self._incoming_ready = threading.Event()
        self._connections_lock = threading.Lock()
        self._print_lock = threading.Lock()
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
        self.discovery.stop()
        if self._listener is not None:
            self._listener.close()
            self._listener = None
        with self._connections_lock:
            sessions = list(self._sessions.values())
            connections = list(self._connections)
            workers = list(self._threads)
            self._sessions.clear()
            self._active_session = None
        for session in sessions:
            session.close()
        for conn in connections:
            close_connection(conn)
        for worker in workers:
            if worker is not threading.current_thread():
                worker.join(timeout=HANDSHAKE_TIMEOUT + 1)

    def _start_worker(self, worker: threading.Thread) -> None:
        """Cả hai: lưu và chạy thread để có thể dọn khi thoát."""
        with self._connections_lock:
            self._threads.append(worker)
        worker.start()

    def _on_connection(self, conn: socket.socket, address: tuple) -> None:
        """Server: giao bắt tay của socket mới cho một thread riêng."""
        with self._connections_lock:
            self._connections.add(conn)
        worker = threading.Thread(target=self._incoming_handshake,
                                  args=(conn, address), name="TCP-handshake",
                                  daemon=True)
        self._start_worker(worker)

    def _incoming_handshake(self, conn: socket.socket, address: tuple) -> None:
        """Server: nhận CHAT_OPEN và gắn socket được accept với peer."""
        reserved = False
        activated = False
        session = None
        try:
            conn.settimeout(HANDSHAKE_TIMEOUT)
            opening = recv_frame(conn)
            if opening is None:
                raise EOFError("Peer đóng trước CHAT_OPEN")
            validate_tcp_message(opening)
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
            with self._connections_lock:
                if self._stop.is_set():
                    raise OSError("Ứng dụng đang dừng")
                self._sessions[peer_id] = session
                self._active_session = session
                self._pending_incoming = False
                reserved = False
                activated = True
            send_message(conn, build_chat_control(TYPE_CHAT_ACCEPT, self.peer_id))
            conn.settimeout(None)
            self._start_receiver(session)
            self._print(f"[TCP] {self._peer_name(peer_id)} đã mở chat từ {address[0]}; bạn có thể trả lời ngay")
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
            if not activated:
                with self._connections_lock:
                    self._connections.discard(conn)
                close_connection(conn)

    def select_peer(self, peer_id: str) -> None:
        """Client: mở một kết nối và bắt tay CHAT_OPEN/CHAT_ACCEPT."""
        peer = self.registry.get_peer(peer_id)
        if peer is None:
            raise ValueError("Không tìm thấy peer; dùng /list để xem peer_id")
        with self._connections_lock:
            if self._active_session is not None:
                if self._active_session.peer_id == peer_id:
                    self._print(f"[TCP] Đang chat với {peer['name']}")
                    return
                raise ValueError("Đang có phòng chat; dùng /leave trước")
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
                    self._sessions[peer_id] = session
                    self._active_session = session
                    self._pending_outgoing = None
            if session is not None:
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
            was_active = self._active_session is session
            if was_active:
                self._active_session = None
        session.close()
        if was_active and not self._stop.is_set():
            self._print(f"[TCP] Chat với {self._peer_name(session.peer_id)} đã kết thúc")

    def send_chat(self, content: str) -> None:
        """Cả hai: gửi CHAT trên socket của phòng hiện tại."""
        with self._connections_lock:
            session = self._active_session
        if session is None:
            raise ValueError("Chưa có phòng chat; dùng /chat <peer_id>")
        try:
            session.send(build_chat_message(self.peer_id, content))
        except OSError:
            self._on_close(session)
            raise

    def on_message(self, session: ChatSession, message: dict) -> None:
        """Cả hai: hiển thị CHAT hoặc lỗi từ receiver của phiên."""
        if message["type"] == "ERROR":
            self._print(f"[TCP] Lỗi nhận tin: {message['content']}")
        elif message["type"] == TYPE_CHAT:
            self._print(f"\n[{self._peer_name(session.peer_id)}] {message['content']}")

    def leave(self) -> None:
        """Cả hai: gửi CHAT_CLOSE rồi đóng phòng hiện tại."""
        with self._connections_lock:
            session = self._active_session
            if session is not None:
                self._active_session = None
                self._sessions.pop(session.peer_id, None)
                self._connections.discard(session.conn)
        if session is None:
            return
        try:
            session.send(build_chat_control(TYPE_CHAT_CLOSE, self.peer_id))
        except OSError:
            pass
        finally:
            session.close()
        self._print("[TCP] Đã rời phòng chat")

    def _peer_name(self, peer_id: str) -> str:
        """Cả hai: lấy tên hiển thị từ registry nếu có."""
        peer = self.registry.get_peer(peer_id)
        return peer["name"] if peer else peer_id

    def _on_peer_event(self, event: str, peer: dict) -> None:
        """Cả hai: thông báo trạng thái hiện diện của peer qua UDP."""
        status = "offline" if event == "offline" else peer["status"]
        self._print(f"[UDP] {peer['name']} ({peer['peer_id']}) status: {status}")

    def _print(self, message: str) -> None:
        """Cả hai: tránh các thread in chồng dòng."""
        with self._print_lock:
            print(message, flush=True)


def main() -> None:
    """Cả hai: khởi động ứng dụng và xử lý lệnh người dùng."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="LAN Chat: UDP discovery và TCP chat")
    parser.add_argument("--name", required=True)
    parser.add_argument("--port", type=int, default=DEFAULT_TCP_PORT)
    parser.add_argument("--broadcast", default=BROADCAST_IP)
    args = parser.parse_args()
    app = ChatApp(args.name, args.port, args.broadcast)
    try:
        app.start()
        print(f"Đang chạy: {args.name}, TCP {args.port}, ID {app.peer_id}")
        print("Lệnh: /list, /chat <peer_id>, /leave, /status <online|away>, /help, /quit")
        while True:
            line = input("> ").strip()
            if not line:
                continue
            if line == "/quit":
                break
            try:
                if line == "/list":
                    peers = app.registry.get_online_peers()
                    for peer in peers:
                        print(f"{peer['peer_id']}  {peer['name']}  "
                              f"{peer['ip']}:{peer['tcp_port']}  {peer['status']}")
                    if not peers:
                        print("Chưa tìm thấy peer")
                elif line.startswith("/chat "):
                    app.select_peer(line[6:].strip())
                elif line == "/leave":
                    app.leave()
                elif line.startswith("/status "):
                    app.discovery.set_status(line[8:].strip())
                elif line == "/help":
                    print("/list, /chat <peer_id>, /leave, /status <online|away>, /quit")
                elif line.startswith("/"):
                    print("Lệnh không hợp lệ; dùng /help")
                else:
                    app.send_chat(line)
            except (OSError, ValueError, EOFError) as exc:
                print(f"[LỖI] {exc}")
    except (KeyboardInterrupt, EOFError):
        pass
    except (OSError, ValueError) as exc:
        print(f"[LỖI KHỞI ĐỘNG] {exc}")
    finally:
        app.stop()


if __name__ == "__main__":
    main()
