"""Truyền tin TCP cho cả peer gửi và peer nhận."""

import socket
import threading
from typing import Callable

from config import DEFAULT_TCP_PORT, TCP_BIND_IP
from protocol import recv_frame, send_frame, validate_chat_message


def create_tcp_listener(port: int = DEFAULT_TCP_PORT,
                        bind_ip: str = TCP_BIND_IP, backlog: int = 5) -> socket.socket:
    """Server: bind và listen trước khi công bố cổng qua UDP."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((bind_ip, port))
        server.listen(backlog)
        server.settimeout(1.0)
        return server
    except OSError:
        server.close()
        raise


def accept_loop(listener: socket.socket, stop: threading.Event,
                on_connection: Callable[[socket.socket, tuple], None]) -> None:
    """Server: nhận từng kết nối và giao socket cho ứng dụng."""
    while not stop.is_set():
        try:
            conn, address = listener.accept()
        except socket.timeout:
            continue
        except OSError:
            if stop.is_set():
                break
            raise
        on_connection(conn, address)


def connect_to_peer(ip: str, port: int, timeout: float = 5.0) -> socket.socket:
    """Client: kết nối tới IP và cổng TCP trong registry."""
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
    """Cả hai: kiểm tra CHAT và gửi một frame TCP."""
    send_frame(conn, validate_chat_message(message))


def receive_loop(conn: socket.socket, stop: threading.Event,
                 on_message: Callable[[dict], None],
                 on_close: Callable[[socket.socket], None]) -> None:
    """Cả hai: đọc các frame, giải mã và báo tin cho ứng dụng."""
    try:
        while not stop.is_set():
            message = recv_frame(conn)
            if message is None:
                break
            on_message(validate_chat_message(message))
    except (OSError, EOFError, ValueError, UnicodeError) as exc:
        if not stop.is_set():
            on_message({"type": "ERROR", "content": str(exc)})
    finally:
        on_close(conn)


def close_connection(conn: socket.socket) -> None:
    """Cả hai: đóng socket và đánh thức receiver đang chờ recv."""
    try:
        conn.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    conn.close()