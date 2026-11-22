"""Giao thức UDP Discovery và TCP Message dùng chung cho LAN-CHAT.

UDP Discovery: một gói UDP chứa một JSON UTF-8 HELLO, không cần framing.
TCP Message: 4 byte độ dài (big-endian) + JSON UTF-8 có độ dài tương ứng.

Định dạng HELLO tương thích với udp_discovery.py của Huy.
"""

import json
import socket
import struct

from config import BUFFER_SIZE, MAX_FRAME_SIZE


# Các loại thông điệp được sử dụng ở giai đoạn đầu.
TYPE_HELLO = "HELLO"
TYPE_ECHO = "ECHO"
TYPE_CHAT = "CHAT"
TYPE_GROUP_CHAT = "GROUP_CHAT"
TYPE_FILE_REQUEST = "FILE_REQUEST"
TYPE_FILE_RESPONSE = "FILE_RESPONSE"

# Các trạng thái mà UDP Discovery của Huy đang hỗ trợ.
STATUS_ONLINE = "online"
STATUS_AWAY = "away"


def build_hello_message(
    peer_id: str,
    name: str,
    tcp_port: int,
    status: str = STATUS_ONLINE,
) -> dict:
    """Tạo gói HELLO có đúng tên trường mà udp_discovery.py của Huy sử dụng."""
    if not isinstance(peer_id, str) or not peer_id:
        raise ValueError("peer_id phải là chuỗi không rỗng")
    if not isinstance(name, str) or not name:
        raise ValueError("name phải là chuỗi không rỗng")
    if type(tcp_port) is not int or not 1 <= tcp_port <= 65535:
        raise ValueError("tcp_port phải là số nguyên từ 1 đến 65535")
    if status not in (STATUS_ONLINE, STATUS_AWAY):
        raise ValueError("status phải là 'online' hoặc 'away'")

    return {
        "type": TYPE_HELLO,
        "peer_id": peer_id,
        "name": name,
        "tcp_port": tcp_port,
        "status": status,
    }


def build_echo_message(sender_id: str, content: str) -> dict:
    """Tạo thông điệp ECHO đơn giản để kiểm tra kết nối TCP ngày 1."""
    if not isinstance(content, str):
        raise TypeError("content phải là chuỗi ký tự")

    return build_tcp_message(TYPE_ECHO, sender_id, content=content)


def build_tcp_message(message_type: str, sender_id: str, **fields) -> dict:
    """Tạo thông điệp TCP cơ bản; các loại message có thể thêm trường riêng.

    Ví dụ: build_tcp_message("CHAT", "khang-5001", content="Xin chào")
    """
    if not isinstance(message_type, str) or not message_type:
        raise ValueError("message_type phải là chuỗi không rỗng")
    if not isinstance(sender_id, str) or not sender_id:
        raise ValueError("sender_id phải là chuỗi không rỗng")
    if "type" in fields or "sender_id" in fields:
        raise ValueError("Không được ghi đè type hoặc sender_id")

    return {"type": message_type, "sender_id": sender_id, **fields}


def encode_json(message: dict) -> bytes:
    """Mã hóa một Python dict thành JSON UTF-8 bytes, chưa thêm header TCP."""
    if not isinstance(message, dict):
        raise TypeError("message phải là kiểu dict")

    return json.dumps(message, ensure_ascii=False).encode("utf-8")


def decode_json(data: bytes) -> dict:
    """Giải mã một JSON UTF-8 bytes hoàn chỉnh thành Python dict."""
    if not isinstance(data, bytes):
        raise TypeError("data phải là kiểu bytes")

    message = json.loads(data.decode("utf-8"))
    if not isinstance(message, dict):
        raise ValueError("Thông điệp JSON phải là một object")

    return message


def encode_discovery_hello(
    peer_id: str,
    name: str,
    tcp_port: int,
    status: str = STATUS_ONLINE,
) -> bytes:
    """Tạo gói UDP HELLO tương thích với UDPDiscovery của Huy."""
    message = build_hello_message(peer_id, name, tcp_port, status)
    return encode_json(message)


def decode_discovery_hello(data: bytes) -> dict | None:
    """Đọc gói UDP HELLO; trả về None nếu gói không hợp lệ.

    IP của peer không nằm trong JSON: lấy từ địa chỉ nguồn của recvfrom().
    """
    if not isinstance(data, bytes) or len(data) > BUFFER_SIZE:
        return None

    try:
        message = decode_json(data)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError):
        return None

    if message.get("type") != TYPE_HELLO:
        return None

    peer_id = message.get("peer_id")
    name = message.get("name")
    tcp_port = message.get("tcp_port")
    status = message.get("status", STATUS_ONLINE)

    if not isinstance(peer_id, str) or not peer_id:
        return None
    if not isinstance(name, str) or not name:
        return None
    if type(tcp_port) is not int or not 1 <= tcp_port <= 65535:
        return None
    if status not in (STATUS_ONLINE, STATUS_AWAY):
        status = STATUS_ONLINE

    return build_hello_message(peer_id, name, tcp_port, status)


def send_frame(sock: socket.socket, message: dict) -> None:
    """Gửi một TCP frame: 4 byte độ dài + nội dung JSON UTF-8.

    Không dùng hàm này cho UDP Broadcast hoặc gửi dữ liệu file thô.
    """
    payload = encode_json(message)
    if len(payload) > MAX_FRAME_SIZE:
        raise ValueError("Thông điệp TCP vượt quá MAX_FRAME_SIZE")

    header = struct.pack("!I", len(payload))
    sock.sendall(header + payload)


def recv_exact(sock: socket.socket, n: int) -> bytes | None:
    """Đọc chính xác n byte từ TCP socket.

    Trả về None nếu peer đóng kết nối trước khi có dữ liệu nào.
    Nếu đã nhận một phần dữ liệu mà kết nối đóng thì báo lỗi EOFError.
    """
    if n < 0:
        raise ValueError("Số byte cần đọc không được âm")

    data = bytearray()
    while len(data) < n:
        chunk = sock.recv(min(n - len(data), BUFFER_SIZE))
        if not chunk:
            if not data:
                return None
            raise EOFError("Kết nối đóng khi chưa nhận đủ byte")
        data.extend(chunk)

    return bytes(data)


def recv_frame(sock: socket.socket) -> dict | None:
    """Nhận và giải mã đúng một TCP frame.

    Trả về None khi kết nối đóng bình thường giữa hai frame.
    """
    header = recv_exact(sock, 4)
    if header is None:
        return None

    (length,) = struct.unpack("!I", header)
    if length == 0 or length > MAX_FRAME_SIZE:
        raise ValueError("Độ dài TCP frame không hợp lệ")

    payload = recv_exact(sock, length)
    if payload is None:
        raise EOFError("Kết nối đóng trước khi nhận nội dung TCP frame")

    return decode_json(payload)