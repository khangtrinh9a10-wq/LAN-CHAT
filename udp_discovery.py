import json
import socket
import threading
from typing import Callable

from config import (
    BROADCAST_IP,
    BUFFER_SIZE,
    DISCOVERY_INTERVAL,
    PEER_TIMEOUT,
    UDP_PORT,
)
from peer_registry import PeerRegistry


class UDPDiscovery:
    def __init__(
        self,
        peer_id: str,
        name: str,
        tcp_port: int,
        registry: PeerRegistry,
        status: str = "online",
        broadcast_ip: str = BROADCAST_IP,
        udp_port: int = UDP_PORT,
        on_peer_event: Callable[[str, dict], None] | None = None,
    ) -> None:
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

        self._broadcaster_thread: threading.Thread | None = None
        self._listener_thread: threading.Thread | None = None

    def start(self) -> None:
        if self._broadcaster_thread and self._broadcaster_thread.is_alive():
            return
        self._stop_event.clear()

        self._listener_thread = threading.Thread(
            target=self._listener_loop,
            name="UDP-Listener",
            daemon=True,
        )
        self._broadcaster_thread = threading.Thread(
            target=self._broadcaster_loop,
            name="UDP-Broadcaster",
            daemon=True,
        )
        self._listener_thread.start()
        self._broadcaster_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._broadcaster_thread:
            self._broadcaster_thread.join(timeout=2.0)
        if self._listener_thread:
            self._listener_thread.join(timeout=2.0)

    def set_status(self, new_status: str) -> None:
        if new_status not in ("online", "away"):
            raise ValueError("Status chỉ chấp nhận 'online' hoặc 'away'")
        with self._status_lock:
            self._status = new_status
        # Phát ngay 1 gói HELLO để các peer khác cập nhật trạng thái tức thì
        self._send_single_broadcast()

    def _get_status(self) -> str:
        with self._status_lock:
            return self._status

    def _build_hello_bytes(self) -> bytes:
        payload = {
            "type": "HELLO",
            "peer_id": self.peer_id,
            "name": self.name,
            "tcp_port": self.tcp_port,
            "status": self._get_status(),
        }
        return json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def _send_single_broadcast(self, sock: socket.socket | None = None) -> None:
        own_socket = sock is None
        try:
            if own_socket:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.sendto(self._build_hello_bytes(), (self.broadcast_ip, self.udp_port))
        except OSError:
            # Bỏ qua lỗi tạm thời nếu card mạng đang chuyển đổi hoặc chưa sẵn sàng
            pass
        finally:
            if own_socket and sock is not None:
                sock.close()

    def _broadcaster_loop(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            # Gửi gói đầu tiên ngay khi mở máy, không cần đợi hết 3s đầu
            self._send_single_broadcast(sock)
            while not self._stop_event.wait(DISCOVERY_INTERVAL):
                self._send_single_broadcast(sock)
        finally:
            sock.close()

    def _listener_loop(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)

        sock.bind(("", self.udp_port))
        sock.settimeout(1.0)

        try:
            while not self._stop_event.is_set():
                try:
                    data, addr = sock.recvfrom(BUFFER_SIZE)
                    self._handle_packet(data, addr[0])
                except socket.timeout:
                    pass
                except OSError:
                    if self._stop_event.is_set():
                        break

                # Quét các peer im lặng quá PEER_TIMEOUT (10s) mỗi nhịp 1s
                expired_peers = self.registry.remove_expired_peers(PEER_TIMEOUT)
                for peer in expired_peers:
                    self._notify("offline", peer)
        finally:
            sock.close()

    def _handle_packet(self, data: bytes, sender_ip: str) -> None:
        try:
            msg = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return

        if not isinstance(msg, dict) or msg.get("type") != "HELLO":
            return

        peer_id = msg.get("peer_id")
        name = msg.get("name")
        tcp_port = msg.get("tcp_port")
        status = msg.get("status", "online")

        # Kiểm tra dữ liệu hợp lệ và lọc bỏ gói tin của chính mình (self-echo)
        if not peer_id or not name or not isinstance(tcp_port, int):
            return
        if peer_id == self.peer_id:
            return
        if status not in ("online", "away"):
            status = "online"

        is_new, status_changed = self.registry.upsert_peer(
            peer_id=peer_id,
            name=name,
            ip=sender_ip,
            tcp_port=tcp_port,
            status=status,
        )

        peer_info = self.registry.get_peer(peer_id)
        if peer_info is None:
            return

        if is_new:
            self._notify("online", peer_info)
        elif status_changed:
            self._notify("status", peer_info)

    def _notify(self, event_type: str, peer_info: dict) -> None:
        if self.on_peer_event is not None:
            try:
                self.on_peer_event(event_type, peer_info)
            except Exception:
                pass


if __name__ == "__main__":
    import sys
    import time

    # Chạy thử 2 terminal:
    # Terminal 1: python udp_discovery.py Huy 5001
    # Terminal 2: python udp_discovery.py Khang 5002
    my_name = sys.argv[1] if len(sys.argv) > 1 else "Huy"
    my_port = int(sys.argv[2]) if len(sys.argv) > 2 else 5001
    my_id = f"{my_name.lower()}-{my_port}"

    def log_event(event: str, peer: dict) -> None:
        print(f"\n[EVENT: {event.upper()}] {peer['name']} ({peer['ip']}:{peer['tcp_port']}) -> {peer['status']}")

    reg = PeerRegistry()
    discovery = UDPDiscovery(
        peer_id=my_id,
        name=my_name,
        tcp_port=my_port,
        registry=reg,
        on_peer_event=log_event,
    )
    discovery.start()
    print(f"[*] {my_name} ({my_id}) đang chạy UDP Discovery trên port {UDP_PORT}...")
    print("[*] Nhấn Ctrl+C để thoát.")

    try:
        while True:
            time.sleep(4)
            peers = reg.get_online_peers()
            print(f"[Danh sách Online ({len(peers)})]: {[(p['name'], p['ip'], p['tcp_port'], p['status']) for p in peers]}")
    except KeyboardInterrupt:
        print("\n[*] Đang dừng UDP Discovery...")
        discovery.stop()