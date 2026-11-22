"""Phát hiện peer bằng UDP broadcast trong mạng LAN."""

import socket
import threading
from typing import Callable

from config import (BROADCAST_IP, BUFFER_SIZE, DISCOVERY_INTERVAL,
                    PEER_TIMEOUT, UDP_PORT)
from peer_registry import PeerRegistry
from protocol import decode_discovery_hello, encode_discovery_hello


class UDPDiscovery:
    """Cả hai: phát HELLO và lắng nghe HELLO từ các peer khác."""

    def __init__(self, peer_id: str, name: str, tcp_port: int,
                 registry: PeerRegistry, status: str = "online",
                 broadcast_ip: str = BROADCAST_IP, udp_port: int = UDP_PORT,
                 on_peer_event: Callable[[str, dict], None] | None = None) -> None:
        """Cả hai: lưu danh tính, registry và địa chỉ UDP của peer."""
        encode_discovery_hello(peer_id, name, tcp_port, status)
        self.peer_id = peer_id
        self.name = name
        self.tcp_port = tcp_port
        self.registry = registry
        self.broadcast_ip = broadcast_ip
        self.udp_port = udp_port
        self.on_peer_event = on_peer_event
        self._status = status
        self._status_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._listener_socket: socket.socket | None = None
        self._listener_thread: threading.Thread | None = None
        self._broadcaster_thread: threading.Thread | None = None

    def start(self) -> None:
        """Cả hai: bind UDP trước, rồi khởi động thread nhận và phát HELLO."""
        if self._listener_thread and self._listener_thread.is_alive():
            return
        listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            listener.bind(("", self.udp_port))
            listener.settimeout(1.0)
        except OSError:
            listener.close()
            raise
        self._listener_socket = listener
        self._stop_event.clear()
        self._listener_thread = threading.Thread(target=self._listener_loop,
                                                 args=(listener,), daemon=True,
                                                 name="UDP-listener")
        self._broadcaster_thread = threading.Thread(target=self._broadcaster_loop,
                                                    daemon=True, name="UDP-broadcaster")
        self._listener_thread.start()
        self._broadcaster_thread.start()

    def stop(self) -> None:
        """Cả hai: dừng phát và nhận UDP, giải phóng cổng listener."""
        self._stop_event.set()
        if self._listener_socket:
            self._listener_socket.close()
            self._listener_socket = None
        for worker in (self._listener_thread, self._broadcaster_thread):
            if worker and worker is not threading.current_thread():
                worker.join(timeout=2)

    def set_status(self, status: str) -> None:
        """Client: đổi trạng thái và phát HELLO mới ngay lập tức."""
        if status not in ("online", "away"):
            raise ValueError("status phải là online hoặc away")
        with self._status_lock:
            self._status = status
        self._send_single_broadcast()

    def _get_status(self) -> str:
        """Cả hai: đọc trạng thái hiện tại an toàn giữa các thread."""
        with self._status_lock:
            return self._status

    def _send_single_broadcast(self, sock: socket.socket | None = None) -> None:
        """Client: gửi một UDP datagram HELLO tới địa chỉ broadcast."""
        own_socket = sock is None
        if own_socket:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            data = encode_discovery_hello(self.peer_id, self.name, self.tcp_port,
                                          self._get_status())
            sock.sendto(data, (self.broadcast_ip, self.udp_port))
        except OSError:
            pass  # Mạng có thể tạm ngắt; chu kỳ tiếp theo sẽ thử lại.
        finally:
            if own_socket:
                sock.close()

    def _broadcaster_loop(self) -> None:
        """Client: phát HELLO ngay lúc khởi động và lặp theo chu kỳ."""
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            self._send_single_broadcast(sock)
            while not self._stop_event.wait(DISCOVERY_INTERVAL):
                self._send_single_broadcast(sock)

    def _listener_loop(self, sock: socket.socket) -> None:
        """Server: nhận datagram và xóa peer không còn phát HELLO."""
        while not self._stop_event.is_set():
            try:
                data, address = sock.recvfrom(BUFFER_SIZE + 1)
                self._handle_packet(data, address[0])
            except socket.timeout:
                pass
            except OSError:
                if self._stop_event.is_set():
                    break
                raise
            for peer in self.registry.remove_expired_peers(PEER_TIMEOUT):
                self._notify("offline", peer)

    def _handle_packet(self, data: bytes, sender_ip: str) -> None:
        """Server: kiểm tra HELLO và cập nhật registry bằng IP nguồn."""
        message = decode_discovery_hello(data)
        if message is None or message["peer_id"] == self.peer_id:
            return
        is_new, changed = self.registry.upsert_peer(
            message["peer_id"], message["name"], sender_ip,
            message["tcp_port"], message["status"])
        peer = self.registry.get_peer(message["peer_id"])
        if is_new:
            self._notify("online", peer)
        elif changed:
            self._notify("status", peer)

    def _notify(self, event: str, peer: dict) -> None:
        """Server: báo sự kiện peer cho ứng dụng nếu có callback."""
        if self.on_peer_event:
            try:
                self.on_peer_event(event, peer)
            except Exception:
                pass  # Callback giao diện không được làm dừng discovery.
