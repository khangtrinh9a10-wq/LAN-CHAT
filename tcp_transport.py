"""Tầng truyền dữ liệu TCP của ứng dụng LAN-CHAT.

Mỗi peer có thể mở TCP Server để chờ kết nối và đồng thời chủ động
kết nối tới peer khác bằng IP, TCP port lấy từ Peer Registry.

Ngày 1: hỗ trợ TCP Server, TCP Client và TCP Echo để chạy thử.
Việc nhận nhiều peer đồng thời bằng các luồng sẽ bổ sung ở ngày 3.
"""

import argparse
import socket

from config import DEFAULT_TCP_PORT, TCP_BIND_IP
from protocol import build_echo_message, recv_frame, send_frame


def create_tcp_listener(
    port: int = DEFAULT_TCP_PORT,
    bind_ip: str = TCP_BIND_IP,
    backlog: int = 5,
) -> socket.socket:
    """Tạo TCP Server: socket() -> bind() -> listen().

    Trả về listening socket để gọi accept().
    Có thể dùng port=0 khi kiểm thử để hệ điều hành tự chọn cổng trống.
    """
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # Cho phép dùng lại cổng sau khi tắt và chạy lại chương trình.
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((bind_ip, port))
        server.listen(backlog)
        return server
    except OSError:
        server.close()
        raise


def connect_to_peer(ip: str, port: int, timeout: float = 5.0) -> socket.socket:
    """Tạo TCP Client và kết nối tới IP, port của một peer.

    Chỉ áp dụng timeout cho bước kết nối; sau đó socket hoạt động blocking.
    """
    conn = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        conn.settimeout(timeout)
        conn.connect((ip, port))
        conn.settimeout(None)
        return conn
    except OSError:
        conn.close()
        raise


def send_message(conn: socket.socket, message: dict) -> None:
    """Gửi một thông điệp JSON qua TCP bằng Message Framing."""
    send_frame(conn, message)


def receive_message(conn: socket.socket) -> dict | None:
    """Nhận một thông điệp JSON; trả về None nếu peer đã ngắt kết nối."""
    return recv_frame(conn)


def run_echo_server(port: int = DEFAULT_TCP_PORT) -> None:
    """Chạy TCP Echo Server thử nghiệm, xử lý từng kết nối lần lượt."""
    with create_tcp_listener(port=port) as server:
        print(f"[SERVER] Đang lắng nghe TCP tại cổng {port}")

        while True:
            conn, addr = server.accept()
            print(f"[SERVER] Peer kết nối từ {addr[0]}:{addr[1]}")

            with conn:
                try:
                    while True:
                        message = receive_message(conn)
                        if message is None:
                            break

                        print(f"[NHẬN] {message}")
                        # Echo: trả lại đúng thông điệp mà peer vừa gửi.
                        send_message(conn, message)
                except (OSError, EOFError, ValueError, UnicodeError) as exc:
                    print(f"[SERVER] Lỗi kết nối hoặc thông điệp: {exc}")

            print(f"[SERVER] Peer {addr[0]} đã ngắt kết nối")


def run_echo_client(ip: str, port: int, name: str) -> None:
    """Kết nối tới TCP Echo Server và gửi nhiều tin nhắn thử nghiệm."""
    with connect_to_peer(ip, port) as conn:
        print(f"[CLIENT] Đã kết nối tới {ip}:{port}")

        while True:
            content = input("Nhập tin nhắn (/quit để thoát): ")
            if content.strip().lower() == "/quit":
                break
            if not content:
                continue

            message = build_echo_message(name, content)
            send_message(conn, message)

            reply = receive_message(conn)
            if reply is None:
                print("[CLIENT] Server đã đóng kết nối")
                break
            print(f"[ECHO] {reply.get('content', reply)}")


def main() -> None:
    """Giao diện dòng lệnh tối giản để tự chạy thử TCP ngày 1."""
    parser = argparse.ArgumentParser(description="LAN-CHAT: kiểm thử TCP Echo")
    commands = parser.add_subparsers(dest="mode", required=True)

    server_cmd = commands.add_parser("server", help="Chạy TCP Echo Server")
    server_cmd.add_argument("--port", type=int, default=DEFAULT_TCP_PORT)

    client_cmd = commands.add_parser("client", help="Chạy TCP Echo Client")
    client_cmd.add_argument("--ip", required=True, help="IPv4 của máy chạy Server")
    client_cmd.add_argument("--port", type=int, default=DEFAULT_TCP_PORT)
    client_cmd.add_argument("--name", default="Khang")

    args = parser.parse_args()
    try:
        if args.mode == "server":
            run_echo_server(args.port)
        else:
            run_echo_client(args.ip, args.port, args.name)
    except KeyboardInterrupt:
        print("\n[THOÁT] Đã dừng chương trình")
    except (OSError, EOFError, ValueError, UnicodeError) as exc:
        print(f"[LỖI] {exc}")


if __name__ == "__main__":
    main()
