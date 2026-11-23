"""Truyền tin TCP cho cả peer gửi và peer nhận."""

import socket
import threading
from dataclasses import dataclass, field
from typing import Callable

from config import DEFAULT_TCP_PORT, TCP_BIND_IP
from protocol import (GROUP_MESSAGE_TYPES, TYPE_CHAT_CLOSE, recv_frame, send_frame,
                      validate_tcp_message)


@dataclass(eq=False)
class ChatSession:
    """Cả hai: giữ peer và một socket TCP dùng để gửi, nhận hai chiều."""

    peer_id: str
    conn: socket.socket
    direction: str
    send_lock: threading.Lock = field(default_factory=threading.Lock)
    closed: threading.Event = field(default_factory=threading.Event)

    def send(self, message: dict) -> None:
        """Cả hai: gửi trọn một frame, tránh nhiều luồng ghi xen nhau."""
        with self.send_lock:
            if self.closed.is_set():
                raise OSError("Phiên chat đã đóng")
            send_message(self.conn, message)

    def close(self) -> None:
        """Cả hai: đóng phiên và đánh thức luồng nhận đang chờ."""
        if not self.closed.is_set():
            self.closed.set()
            close_connection(self.conn)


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
    """Cả hai: kiểm tra message rồi gửi một frame TCP."""
    send_frame(conn, validate_tcp_message(message))


def receive_loop(session: ChatSession, stop: threading.Event,
                 on_message: Callable[[ChatSession, dict], None],
                 on_close: Callable[[ChatSession], None]) -> None:
    """Cả hai: một luồng đọc frame cho mỗi phiên chat đã bắt tay."""
    try:
        while not stop.is_set() and not session.closed.is_set():
            message = recv_frame(session.conn)
            if message is None:
                break
            message = validate_tcp_message(message)
            if message["type"] == TYPE_CHAT_CLOSE:
                if message["peer_id"] != session.peer_id:
                    raise ValueError("CHAT_CLOSE không khớp peer")
            elif message["type"] == "CHAT":
                if message["sender_id"] != session.peer_id:
                    raise ValueError("CHAT không khớp peer")
            elif message["type"] in GROUP_MESSAGE_TYPES:
                pass  # Ứng dụng kiểm tra vai trò host/member và group_id.
            else:
                raise ValueError("Thông điệp bắt tay xuất hiện sau khi mở chat")
            on_message(session, message)
            if message["type"] == TYPE_CHAT_CLOSE:
                break
    except (OSError, EOFError, ValueError, UnicodeError) as exc:
        if not stop.is_set() and not session.closed.is_set():
            on_message(session, {"type": "ERROR", "content": str(exc)})
    finally:
        on_close(session)


def close_connection(conn: socket.socket) -> None:
    """Cả hai: đóng socket và đánh thức receiver đang chờ recv."""
    try:
        conn.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    conn.close()
