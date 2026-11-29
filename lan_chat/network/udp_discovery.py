"""Phát hiện peer bằng UDP broadcast trong mạng LAN."""

import socket
import threading
from ipaddress import IPv4Address
from typing import Callable

from lan_chat.config import (BROADCAST_IP, BUFFER_SIZE, DISCOVERY_INTERVAL,
                    PEER_TIMEOUT, UDP_PORT)
from lan_chat.network.peer_registry import PeerRegistry
from lan_chat.network.network_config import detect_lan_interface
from lan_chat.protocol import decode_discovery_hello, encode_discovery_hello


class UDPDiscovery:
    """Cả hai: phát HELLO và lắng nghe HELLO từ các peer khác trong LAN.
    
    Tương thích hoàn toàn với module protocol: sử dụng encode_discovery_hello
    và decode_discovery_hello, xử lý ngoại lệ kích thước và tự lọc self-echo.
    """

    def __init__(self, peer_id: str, name: str, tcp_port: int,
                 registry: PeerRegistry, status: str = "online",
                 broadcast_ip: str = BROADCAST_IP, udp_port: int = UDP_PORT,
                 on_peer_event: Callable[[str, dict], None] | None = None,
                 on_error: Callable[[str], None] | None = None) -> None:
        """Khởi tạo UDPDiscovery, kiểm tra tính hợp lệ của tham số qua protocol."""
        # Kiểm tra tính hợp lệ ngay lúc khởi tạo qua protocol
        encode_discovery_hello(peer_id, name, tcp_port, status)

        self.peer_id = peer_id
        self.name = name
        self.tcp_port = tcp_port
        self.registry = registry
        self.broadcast_ip = broadcast_ip
        self._broadcast_setting = broadcast_ip
        self._source_ip = ""
        self.udp_port = udp_port
        self.on_peer_event = on_peer_event
        self.on_error = on_error
        self._broadcast_error = ""
        self._error_lock = threading.Lock()

        self._status = status
        self._status_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._listener_socket: socket.socket | None = None
        self._listener_thread: threading.Thread | None = None
        self._broadcaster_thread: threading.Thread | None = None

    def start(self) -> None:
        """Bind UDP trước, rồi khởi động thread nhận và phát HELLO."""
        if self._listener_thread and self._listener_thread.is_alive():
            return

        if self._broadcast_setting == "auto":
            interface = detect_lan_interface()
            self.broadcast_ip = str(interface.network.broadcast_address)
            self._source_ip = str(interface.ip)
        else:
            self.broadcast_ip = str(IPv4Address(self._broadcast_setting))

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

        # Khởi chạy luồng lắng nghe (UDP Listener)
        self._listener_thread = threading.Thread(
            target=self._listener_loop,
            args=(listener,),
            daemon=True,
            name="UDP-listener",
        )
        # Khởi chạy luồng phát broadcast định kỳ (UDP Broadcaster)
        self._broadcaster_thread = threading.Thread(
            target=self._broadcaster_loop,
            daemon=True,
            name="UDP-broadcaster",
        )
        self._listener_thread.start()
        self._broadcaster_thread.start()

    def stop(self) -> None:
        """Dừng phát và nhận UDP, đóng socket listener và thu hồi luồng."""
        self._stop_event.set()
        if self._listener_socket:
            self._listener_socket.close()
            self._listener_socket = None

        for worker in (self._listener_thread, self._broadcaster_thread):
            if worker and worker is not threading.current_thread():
                worker.join(timeout=2)

    def set_status(self, status: str) -> None:
        """Đổi trạng thái (online/away) và phát HELLO mới ngay lập tức."""
        if status not in ("online", "away"):
            raise ValueError("status phải là online hoặc away")
        with self._status_lock:
            self._status = status
        # Phát ngay một gói tin HELLO để các peer cập nhật tức thì
        self._send_single_broadcast()

    def _get_status(self) -> str:
        """Đọc trạng thái hiện tại an toàn giữa các luồng."""
        with self._status_lock:
            return self._status

    def _send_single_broadcast(self, sock: socket.socket | None = None) -> None:
        """Gửi một UDP datagram HELLO tới địa chỉ broadcast LAN."""
        own_socket = sock is None
        try:
            if own_socket:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.bind((self._source_ip, 0))
            # Mã hóa chuẩn hóa qua protocol.encode_discovery_hello
            data = encode_discovery_hello(
                self.peer_id,
                self.name,
                self.tcp_port,
                self._get_status(),
            )
            sock.sendto(data, (self.broadcast_ip, self.udp_port))
            with self._error_lock:
                self._broadcast_error = ""
        except (ValueError, OSError) as exc:
            reason = str(exc)
            with self._error_lock:
                if reason != self._broadcast_error and self.on_error:
                    self.on_error(f"UDP broadcast: {reason}")
                self._broadcast_error = reason
        finally:
            if own_socket and sock is not None:
                sock.close()

    def _broadcaster_loop(self) -> None:
        """Phát HELLO ngay khi khởi động và lặp lại định kỳ theo DISCOVERY_INTERVAL."""
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind((self._source_ip, 0))
            self._send_single_broadcast(sock)
            while not self._stop_event.wait(DISCOVERY_INTERVAL):
                self._send_single_broadcast(sock)

    def _listener_loop(self, sock: socket.socket) -> None:
        """Nhận UDP datagram liên tục và quét dọn các peer timeout."""
        while not self._stop_event.is_set():
            try:
                data, address = sock.recvfrom(BUFFER_SIZE + 1)
                # Lấy địa chỉ IP thực tế từ socket address[0]
                self._handle_packet(data, address[0])
            except socket.timeout:
                pass
            except OSError as exc:
                if not self._stop_event.is_set() and self.on_error:
                    self.on_error(f"UDP listener: {exc}")
                break

            # Quét và xóa các peer không gửi HELLO quá PEER_TIMEOUT (10 giây)
            for peer in self.registry.remove_expired_peers(PEER_TIMEOUT):
                self._notify("offline", peer)

    def _handle_packet(self, data: bytes, sender_ip: str) -> None:
        """Giải mã gói tin bằng decode_discovery_hello và cập nhật registry."""
        message = decode_discovery_hello(data)
        # Bỏ qua nếu gói tin không hợp lệ hoặc là echo của chính mình
        if message is None or message["peer_id"] == self.peer_id:
            return

        is_new, changed = self.registry.upsert_peer(
            message["peer_id"],
            message["name"],
            sender_ip,
            message["tcp_port"],
            message["status"],
        )
        peer = self.registry.get_peer(message["peer_id"])
        if is_new:
            self._notify("online", peer)
        elif changed:
            self._notify("status", peer)

    def _notify(self, event: str, peer: dict) -> None:
        """Gửi sự kiện phát hiện peer ra ngoài ứng dụng thông qua callback."""
        if self.on_peer_event:
            try:
                self.on_peer_event(event, peer)
            except Exception:
                pass  # Tránh để lỗi từ callback tầng trên làm gián đoạn luồng discovery


if __name__ == "__main__":
    import argparse
    import time
    import uuid

    def print_event(event_type: str, peer_info: dict) -> None:
        """Callback in thông tin sự kiện ra terminal khi chạy độc lập."""
        status = peer_info.get("status", "unknown")
        print(f"\n[DISCOVERY EVENT: {event_type.upper()}] "
              f"Peer: {peer_info.get('name')} (ID: {peer_info.get('peer_id')[:8]}) "
              f"tại {peer_info.get('ip')}:{peer_info.get('tcp_port')} [Status: {status}]")

    parser = argparse.ArgumentParser(description="Kiểm thử độc lập UDP Discovery")
    parser.add_argument("--name", default="Peer-Test", help="Tên hiển thị")
    parser.add_argument("--tcp-port", type=int, default=5001, help="Cổng TCP lắng nghe")
    parser.add_argument("--bcast", default=BROADCAST_IP, help="Địa chỉ Broadcast IP")
    parser.add_argument("--udp-port", type=int, default=UDP_PORT, help="Cổng UDP Discovery")
    args = parser.parse_args()

    test_reg = PeerRegistry()
    test_peer_id = uuid.uuid4().hex[:8]
    discovery_service = UDPDiscovery(
        peer_id=test_peer_id,
        name=args.name,
        tcp_port=args.tcp_port,
        registry=test_reg,
        broadcast_ip=args.bcast,
        udp_port=args.udp_port,
        on_peer_event=print_event,
    )

    print(f"=== Đang khởi động UDP Discovery cho '{args.name}' (ID: {test_peer_id}) ===")
    print(f"Lắng nghe cổng UDP: {args.udp_port} | Broadcast IP: {args.bcast}")
    print("Nhấn Ctrl+C để dừng kiểm thử.\n")

    try:
        discovery_service.start()
        while True:
            time.sleep(3)
            active_peers = test_reg.get_online_peers()
            if active_peers:
                print(f"--- Danh sách peer online hiện tại ({len(active_peers)}) ---")
                for p in active_peers:
                    print(f"  * {p['name']} ({p['peer_id'][:8]}) - {p['ip']}:{p['tcp_port']} [{p['status']}]")
    except KeyboardInterrupt:
        print("\nĐang dừng UDP Discovery...")
    finally:
        discovery_service.stop()
        print("Đã dừng UDP Discovery an toàn.")
