"""Demo gửi và nhận cùng định dạng UDP HELLO với ứng dụng LAN Chat."""

import argparse
import socket
import uuid

from lan_chat.config import BROADCAST_IP, BUFFER_SIZE, DEFAULT_TCP_PORT, UDP_PORT
from lan_chat.protocol import decode_discovery_hello, encode_discovery_hello
from lan_chat.network.network_config import detect_lan_interface


def send_demo_hello(name: str, tcp_port: int,
                    broadcast_ip: str = BROADCAST_IP) -> None:
    """Client: phát một HELLO JSON UTF-8 để kiểm tra UDP broadcast."""
    data = encode_discovery_hello(uuid.uuid4().hex, name, tcp_port)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        if broadcast_ip == "auto":
            interface = detect_lan_interface()
            broadcast_ip = str(interface.network.broadcast_address)
            sock.bind((str(interface.ip), 0))
        sock.sendto(data, (broadcast_ip, UDP_PORT))
    print(f"Đã phát HELLO tới {broadcast_ip}:{UDP_PORT}")


def listen_demo_hello() -> None:
    """Server: nhận UDP HELLO và in nội dung đã kiểm tra."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        sock.bind(("", UDP_PORT))
        print(f"Đang nghe UDP {UDP_PORT}")
        while True:
            data, address = sock.recvfrom(BUFFER_SIZE + 1)
            message = decode_discovery_hello(data)
            if message is not None:
                print(f"{address[0]}: {message}")


def main() -> None:
    """Cả hai: chọn chế độ gửi hoặc nhận HELLO khi chạy demo."""
    parser = argparse.ArgumentParser(description="Kiểm thử UDP HELLO JSON")
    parser.add_argument("role", choices=("send", "listen"))
    parser.add_argument("--name", default="Demo")
    parser.add_argument("--tcp-port", type=int, default=DEFAULT_TCP_PORT)
    parser.add_argument("--bcast", default=BROADCAST_IP)
    args = parser.parse_args()
    if args.role == "send":
        send_demo_hello(args.name, args.tcp_port, args.bcast)
    else:
        listen_demo_hello()


if __name__ == "__main__":
    main()
