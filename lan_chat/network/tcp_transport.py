"""Truyền tin TCP cho cả peer gửi và peer nhận."""

from __future__ import annotations

import queue
import socket
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable

from lan_chat.config import DEFAULT_TCP_PORT, TCP_BIND_IP
from lan_chat.protocol import (TYPE_CHAT, TYPE_CHAT_CLOSE, TYPE_CHAT_HISTORY, TYPE_TYPING, TYPE_READ_RECEIPT, TYPE_FILE_ANNOUNCE, TYPE_GROUP_CHAT,
                      TYPE_GROUP_FILE_ANNOUNCE, TYPE_TCP_PING, TYPE_TCP_PONG, recv_frame, send_frame,
                      validate_tcp_message)

TCP_HEARTBEAT_INTERVAL = 15.0
TCP_HEARTBEAT_TIMEOUT = 5.0
TCP_CLOSE_GRACE = 0.5
TX_QUEUE_LIMIT = 64
_USER_FRAMES = (TYPE_CHAT, TYPE_FILE_ANNOUNCE, TYPE_GROUP_CHAT, TYPE_GROUP_FILE_ANNOUNCE)


class SendQueueFull(OSError):
    """Kết nối đang có quá nhiều frame chờ gửi."""


class TCPWriter:
    """Gửi theo FIFO trên một socket và báo lỗi cho chủ kết nối."""

    def __init__(self, send: Callable[[dict], None],
                 on_error: Callable[[Exception, int, bool], None], name: str) -> None:
        self._send = send
        self._on_error = on_error
        self._queue = queue.Queue(maxsize=TX_QUEUE_LIMIT)
        self._lock = threading.Lock()
        self._stopped = False
        self.thread = threading.Thread(target=self._run, daemon=True, name=name)
        self.thread.start()

    def send(self, message: dict, done: threading.Event | None = None, *,
             result: Callable[[str | None], None] | None = None) -> None:
        """Đưa frame vào hàng đợi mà không chờ socket hoặc chờ chỗ trống."""
        with self._lock:
            if self._stopped:
                raise OSError("Luồng gửi TCP đã dừng")
            try:
                self._queue.put_nowait((message, done, result))
            except queue.Full:
                raise SendQueueFull("Hàng đợi gửi TCP đã đầy") from None

    def stop(self) -> int:
        """Xóa frame chưa gửi, đánh thức worker và trả số frame của người dùng bị bỏ."""
        with self._lock:
            if self._stopped:
                return 0
            self._stopped = True
            discarded = 0
            while True:
                try:
                    message, done, result = self._queue.get_nowait()
                except queue.Empty:
                    break
                discarded += message["type"] in _USER_FRAMES
                if result is not None:
                    result("Kết nối đóng trước khi gửi")
                if done is not None:
                    done.set()
            self._queue.put_nowait(None)
            return discarded

    def _run(self) -> None:
        while (item := self._queue.get()) is not None:
            message, done, result = item
            user_frame = int(message["type"] in _USER_FRAMES)
            try:
                self._send(message)
            except OSError as exc:
                if result is not None:
                    result(str(exc))
                self._on_error(exc, user_frame + self.stop(), True)
                return
            except ValueError as exc:
                if result is not None:
                    result(str(exc))
                # Validation/framing thất bại trước khi ghi bytes. Socket còn dùng được.
                self._on_error(exc, user_frame, False)
            else:
                if result is not None:
                    result(None)
            finally:
                if done is not None:
                    done.set()


class TCPHeartbeat:
    """Kiểm tra một kết nối TCP bằng PING/PONG, dùng chung cho chat riêng và nhóm."""

    def __init__(self, send: Callable[[dict], None], on_lost: Callable[[OSError], None],
                 name: str) -> None:
        self._send = send
        self._on_lost = on_lost
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._probe_requested = False
        self._pending: str | None = None
        self._deadline = 0.0
        self.thread = threading.Thread(target=self._run, daemon=True, name=name)

    def probe(self) -> None:
        """Đánh thức monitor để kiểm tra sớm, chẳng hạn khi mất UDP HELLO."""
        with self._lock:
            if self._pending is None:
                self._probe_requested = True
                self._wake.set()

    def handle(self, message: dict) -> bool:
        """Trả lời PING và xác nhận PONG ứng với probe của socket này."""
        if message["type"] == TYPE_TCP_PING:
            self._send({"type": TYPE_TCP_PONG, "token": message["token"]})
        elif message["type"] == TYPE_TCP_PONG:
            with self._lock:
                if message["token"] == self._pending:
                    self._pending = None
                    self._wake.set()
        else:
            return False
        return True

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _run(self) -> None:
        next_probe = time.monotonic() + TCP_HEARTBEAT_INTERVAL
        while not self._stop.is_set():
            token = None
            with self._lock:
                self._wake.clear()
                now = time.monotonic()
                if self._pending is not None:
                    wait = self._deadline - now
                    expired = wait <= 0
                else:
                    expired = False
                    wait = next_probe - now
                    if self._probe_requested or wait <= 0:
                        self._probe_requested = False
                        self._pending = token = uuid.uuid4().hex
                        wait = TCP_HEARTBEAT_TIMEOUT
                        self._deadline = now + wait
                        next_probe = now + TCP_HEARTBEAT_INTERVAL
            if self._stop.is_set():
                break
            if expired:
                self._on_lost(TimeoutError("Peer không phản hồi heartbeat TCP"))
                break
            if token is not None:
                try:
                    self._send({"type": TYPE_TCP_PING, "token": token})
                except OSError as exc:
                    if not self._stop.is_set():
                        self._on_lost(exc)
                    break
            self._wake.wait(wait)


@dataclass(eq=False)
class ChatSession:
    """Cả hai: giữ peer và một socket TCP dùng để gửi, nhận hai chiều."""

    peer_id: str
    conn: socket.socket
    direction: str
    send_lock: threading.Lock = field(default_factory=threading.Lock)
    closed: threading.Event = field(default_factory=threading.Event)
    heartbeat: TCPHeartbeat | None = field(default=None, init=False)
    history_sync: object | None = field(default=None, init=False)
    ux_enabled: bool = field(default=False, init=False)
    read_announced: set[str] = field(default_factory=set, init=False)
    activity_lock: threading.Lock = field(default_factory=threading.Lock, init=False)
    _close_lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    def send(self, message: dict) -> None:
        """Cả hai: gửi trọn một frame, tránh nhiều luồng ghi xen nhau."""
        with self.send_lock:
            if self.closed.is_set():
                raise OSError("Phiên chat đã đóng")
            send_message(self.conn, message)

    def close(self) -> None:
        """Cả hai: đóng phiên và đánh thức luồng nhận đang chờ."""
        with self._close_lock:
            if self.heartbeat is not None:
                self.heartbeat.stop()
            if self.closed.is_set():
                return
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
            if session.heartbeat is not None and session.heartbeat.handle(message):
                continue
            if message["type"] == TYPE_CHAT_CLOSE:
                if message["peer_id"] != session.peer_id:
                    raise ValueError("CHAT_CLOSE không khớp peer")
            elif message["type"] in (TYPE_TYPING, TYPE_READ_RECEIPT):
                if not session.ux_enabled or message["peer_id"] != session.peer_id:
                    raise ValueError("Thông báo UX không khớp phiên chat riêng")
            elif message["type"] == TYPE_CHAT_HISTORY:
                if message["peer_id"] != session.peer_id:
                    raise ValueError("CHAT_HISTORY không khớp phiên chat riêng")
            elif message["type"] in (TYPE_CHAT, TYPE_FILE_ANNOUNCE):
                if message["sender_id"] != session.peer_id:
                    raise ValueError("Người gửi không khớp phiên chat riêng")
            else:
                raise ValueError("Loại thông điệp không hợp lệ trên phiên chat riêng")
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
