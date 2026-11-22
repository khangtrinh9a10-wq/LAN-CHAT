"""Điều phối UDP discovery, TCP chat và giao diện dòng lệnh."""

import argparse
import socket
import sys
import threading
import uuid

from config import BROADCAST_IP, DEFAULT_TCP_PORT
from peer_registry import PeerRegistry
from protocol import build_chat_message
from tcp_transport import (accept_loop, close_connection, connect_to_peer,
                           create_tcp_listener, receive_loop, send_message)
from udp_discovery import UDPDiscovery


class ChatApp:
    """Cả hai: một peer đồng thời là TCP client và TCP server."""

    def __init__(self, name: str, port: int = DEFAULT_TCP_PORT,
                 broadcast_ip: str = BROADCAST_IP, udp_port: int | None = None) -> None:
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
        self._active: socket.socket | None = None
        self._active_peer: str | None = None
        self._connections_lock = threading.Lock()
        self._print_lock = threading.Lock()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        """Cả hai: mở TCP listener trước khi bắt đầu UDP discovery."""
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
        self._threads.append(worker)
        worker.start()

    def stop(self) -> None:
        """Cả hai: dừng discovery và đóng mọi socket TCP."""
        self._stop.set()
        self.discovery.stop()
        if self._listener is not None:
            self._listener.close()
            self._listener = None
        with self._connections_lock:
            connections = list(self._connections)
        for conn in connections:
            close_connection(conn)
        for worker in list(self._threads):
            if worker is not threading.current_thread():
                worker.join(timeout=2)

    def _on_connection(self, conn: socket.socket, address: tuple) -> None:
        """Server: tạo receiver cho socket vừa được accept."""
        self._register_connection(conn)
        self._print(f"[TCP] Kết nối đến từ {address[0]}:{address[1]}")

    def _register_connection(self, conn: socket.socket) -> None:
        """Cả hai: lưu socket và bắt đầu thread nhận tin."""
        with self._connections_lock:
            self._connections.add(conn)
        worker = threading.Thread(target=receive_loop,
                                  args=(conn, self._stop, self.on_message, self._on_close),
                                  name="TCP-receiver", daemon=True)
        self._threads.append(worker)
        worker.start()

    def _on_close(self, conn: socket.socket) -> None:
        """Cả hai: bỏ socket đã ngắt khỏi các kết nối đang mở."""
        with self._connections_lock:
            self._connections.discard(conn)
            if self._active is conn:
                self._active = None
                self._active_peer = None
        close_connection(conn)

    def select_peer(self, peer_id: str) -> None:
        """Client: tra registry và kết nối tới peer được chọn."""
        peer = self.registry.get_peer(peer_id)
        if peer is None:
            raise ValueError("Không tìm thấy peer; dùng /list để xem peer_id")
        conn = connect_to_peer(peer["ip"], peer["tcp_port"])
        self._register_connection(conn)
        with self._connections_lock:
            old = self._active
            self._active = conn
            self._active_peer = peer_id
        if old is not None:
            close_connection(old)
        self._print(f"[TCP] Đã kết nối tới {peer['name']} ({peer['ip']}:{peer['tcp_port']})")

    def send_chat(self, peer_id: str, content: str) -> None:
        """Client: tạo CHAT và gửi tới peer đang chọn."""
        with self._connections_lock:
            conn = self._active
            active_peer = self._active_peer
        if conn is None:
            raise ValueError("Chưa chọn peer; dùng /chat <peer_id>")
        if peer_id != active_peer:
            raise ValueError("Peer đã chọn không khớp với kết nối hiện tại")
        try:
            send_message(conn, build_chat_message(self.peer_id, content))
        except OSError:
            self.leave()
            raise

    def on_message(self, message: dict) -> None:
        """Cả hai: hiển thị CHAT đã giải mã hoặc lỗi nhận tin."""
        if message.get("type") == "ERROR":
            self._print(f"[TCP] Lỗi nhận tin: {message['content']}")
            return
        peer = self.registry.get_peer(message["sender_id"])
        sender = peer["name"] if peer else message["sender_id"]
        self._print(f"\n[{sender}] {message['content']}")

    def leave(self) -> None:
        """Client: đóng cuộc chat đang chọn."""
        with self._connections_lock:
            conn = self._active
            self._active = None
            self._active_peer = None
        if conn is not None:
            close_connection(conn)

    def _on_peer_event(self, event: str, peer: dict) -> None:
        """Cả hai: thông báo peer online, offline hoặc đổi trạng thái."""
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
                    app.send_chat(app._active_peer, line)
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
