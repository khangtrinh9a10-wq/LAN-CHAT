"""Định dạng HELLO qua UDP và CHAT qua TCP của LAN Chat."""

import json
import socket
import struct

from config import BUFFER_SIZE, MAX_FRAME_SIZE

TYPE_CHAT = "CHAT"
TYPE_CHAT_OPEN = "CHAT_OPEN"
TYPE_CHAT_ACCEPT = "CHAT_ACCEPT"
TYPE_CHAT_REJECT = "CHAT_REJECT"
TYPE_CHAT_CLOSE = "CHAT_CLOSE"
TYPE_GROUP_INVITE = "GROUP_INVITE"
TYPE_GROUP_JOIN = "GROUP_JOIN"
TYPE_GROUP_DECLINE = "GROUP_DECLINE"
TYPE_GROUP_MEMBERS = "GROUP_MEMBERS"
TYPE_GROUP_CHAT = "GROUP_CHAT"
TYPE_GROUP_LEAVE = "GROUP_LEAVE"
TYPE_GROUP_CLOSE = "GROUP_CLOSE"
GROUP_MESSAGE_TYPES = frozenset((TYPE_GROUP_INVITE, TYPE_GROUP_JOIN,
                                 TYPE_GROUP_DECLINE, TYPE_GROUP_MEMBERS,
                                 TYPE_GROUP_CHAT, TYPE_GROUP_LEAVE,
                                 TYPE_GROUP_CLOSE))


def build_hello_message(peer_id: str, name: str, tcp_port: int,
                        status: str = "online") -> dict:
    """Cả hai: tạo HELLO hợp lệ để công bố peer qua UDP."""
    if not isinstance(peer_id, str) or not peer_id:
        raise ValueError("peer_id phải là chuỗi không rỗng")
    if not isinstance(name, str) or not name:
        raise ValueError("name phải là chuỗi không rỗng")
    if type(tcp_port) is not int or not 1 <= tcp_port <= 65535:
        raise ValueError("tcp_port phải là số nguyên từ 1 đến 65535")
    if status not in ("online", "away"):
        raise ValueError("status phải là online hoặc away")
    return {"type": "HELLO", "peer_id": peer_id, "name": name,
            "tcp_port": tcp_port, "status": status}


def encode_discovery_hello(peer_id: str, name: str, tcp_port: int,
                           status: str = "online") -> bytes:
    """Client: mã hóa một HELLO thành một UDP datagram JSON UTF-8."""
    data = json.dumps(build_hello_message(peer_id, name, tcp_port, status),
                      ensure_ascii=False).encode("utf-8")
    if len(data) > BUFFER_SIZE:
        raise ValueError("UDP HELLO vượt quá BUFFER_SIZE")
    return data


def decode_discovery_hello(data: bytes) -> dict | None:
    """Server: kiểm tra và giải mã HELLO nhận từ UDP; gói lỗi trả về None."""
    if not isinstance(data, bytes) or len(data) > BUFFER_SIZE:
        return None
    try:
        message = json.loads(data.decode("utf-8"))
        if not isinstance(message, dict) or message.get("type") != "HELLO":
            return None
        return build_hello_message(message.get("peer_id"), message.get("name"),
                                   message.get("tcp_port"), message.get("status", "online"))
    except (UnicodeError, json.JSONDecodeError, ValueError, TypeError):
        return None


def build_chat_message(sender_id: str, content: str) -> dict:
    """Client: tạo message CHAT từ người gửi và nội dung văn bản."""
    return validate_chat_message({"type": TYPE_CHAT, "sender_id": sender_id,
                                  "content": content})


def build_chat_control(message_type: str, peer_id: str, reason: str = "") -> dict:
    """Cả hai: tạo CHAT_OPEN, CHAT_ACCEPT, CHAT_REJECT hoặc CHAT_CLOSE."""
    message = {"type": message_type, "peer_id": peer_id}
    if message_type == TYPE_CHAT_REJECT:
        message["reason"] = reason
    return validate_tcp_message(message)


def validate_chat_message(message: dict) -> dict:
    """Cả hai: kiểm tra cấu trúc message CHAT trước khi gửi hoặc hiển thị."""
    if not isinstance(message, dict) or message.get("type") != TYPE_CHAT:
        raise ValueError("Thông điệp TCP phải có type CHAT")
    if not isinstance(message.get("sender_id"), str) or not message["sender_id"]:
        raise ValueError("sender_id phải là chuỗi không rỗng")
    if not isinstance(message.get("content"), str):
        raise ValueError("content phải là chuỗi")
    return message


def validate_tcp_message(message: dict) -> dict:
    """Cả hai: kiểm tra message CHAT hoặc message điều khiển phiên."""
    if not isinstance(message, dict):
        raise ValueError("Thông điệp TCP phải là JSON object")
    message_type = message.get("type")
    if message_type == TYPE_CHAT:
        return validate_chat_message(message)
    if message_type in (TYPE_GROUP_INVITE, TYPE_GROUP_JOIN,
                        TYPE_GROUP_DECLINE, TYPE_GROUP_MEMBERS,
                        TYPE_GROUP_CHAT, TYPE_GROUP_LEAVE, TYPE_GROUP_CLOSE):
        return validate_group_message(message)
    if message_type not in (TYPE_CHAT_OPEN, TYPE_CHAT_ACCEPT,
                            TYPE_CHAT_REJECT, TYPE_CHAT_CLOSE):
        raise ValueError("Loại thông điệp TCP không hợp lệ")
    if not isinstance(message.get("peer_id"), str) or not message["peer_id"]:
        raise ValueError("peer_id phải là chuỗi không rỗng")
    if message_type == TYPE_CHAT_REJECT and not isinstance(message.get("reason"), str):
        raise ValueError("CHAT_REJECT cần reason dạng chuỗi")
    return message


def validate_group_message(message: dict) -> dict:
    """Cả hai: kiểm tra dữ liệu điều khiển và tin nhắn phòng nhóm."""
    if not isinstance(message, dict):
        raise ValueError("Thông điệp nhóm phải là JSON object")
    message_type = message.get("type")
    if message_type not in (TYPE_GROUP_INVITE, TYPE_GROUP_JOIN,
                            TYPE_GROUP_DECLINE, TYPE_GROUP_MEMBERS,
                            TYPE_GROUP_CHAT, TYPE_GROUP_LEAVE, TYPE_GROUP_CLOSE):
        raise ValueError("Loại thông điệp nhóm không hợp lệ")
    if not isinstance(message.get("group_id"), str) or not message["group_id"]:
        raise ValueError("group_id phải là chuỗi không rỗng")
    identity_key = "sender_id" if message_type == TYPE_GROUP_CHAT else "peer_id"
    if not isinstance(message.get(identity_key), str) or not message[identity_key]:
        raise ValueError(f"{identity_key} phải là chuỗi không rỗng")
    if message_type == TYPE_GROUP_INVITE:
        if not isinstance(message.get("group_name"), str) or not message["group_name"].strip():
            raise ValueError("GROUP_INVITE cần group_name")
    elif message_type == TYPE_GROUP_MEMBERS:
        members = message.get("members")
        if (not isinstance(members, list)
                or any(not isinstance(peer_id, str) or not peer_id for peer_id in members)
                or len(members) != len(set(members))):
            raise ValueError("GROUP_MEMBERS cần danh sách peer_id duy nhất")
    elif message_type == TYPE_GROUP_CHAT:
        if not isinstance(message.get("content"), str) or not message["content"].strip():
            raise ValueError("GROUP_CHAT cần content không rỗng")
        if not isinstance(message.get("msg_id"), str) or not message["msg_id"]:
            raise ValueError("GROUP_CHAT cần msg_id")
    elif message_type == TYPE_GROUP_DECLINE:
        if not isinstance(message.get("reason"), str):
            raise ValueError("GROUP_DECLINE cần reason")
    return message


def build_group_message(message_type: str, group_id: str,
                        peer_id: str, **fields) -> dict:
    """Cả hai: tạo message điều khiển hoặc CHAT cho phòng nhóm."""
    identity_key = "sender_id" if message_type == TYPE_GROUP_CHAT else "peer_id"
    if identity_key in fields or "type" in fields or "group_id" in fields:
        raise ValueError("Không được ghi đè trường định danh của message nhóm")
    return validate_group_message({"type": message_type, "group_id": group_id,
                                   identity_key: peer_id, **fields})


def send_frame(sock: socket.socket, message: dict) -> None:
    """Client: gửi JSON UTF-8 kèm header 4 byte độ dài qua TCP."""
    payload = json.dumps(message, ensure_ascii=False).encode("utf-8")
    if not payload or len(payload) > MAX_FRAME_SIZE:
        raise ValueError("Kích thước TCP frame không hợp lệ")
    sock.sendall(struct.pack("!I", len(payload)) + payload)


def recv_exact(sock: socket.socket, count: int) -> bytes | None:
    """Server: lặp recv đến khi đủ byte hoặc phát hiện đóng kết nối."""
    if count < 0:
        raise ValueError("Số byte cần nhận không được âm")
    data = bytearray()
    while len(data) < count:
        chunk = sock.recv(min(BUFFER_SIZE, count - len(data)))
        if not chunk:
            if not data:
                return None
            raise EOFError("Kết nối đóng giữa chừng")
        data.extend(chunk)
    return bytes(data)


def recv_frame(sock: socket.socket) -> dict | None:
    """Server: đọc đủ một TCP frame và giải mã JSON thành dict."""
    header = recv_exact(sock, 4)
    if header is None:
        return None
    length = struct.unpack("!I", header)[0]
    if not 0 < length <= MAX_FRAME_SIZE:
        raise ValueError("Độ dài TCP frame không hợp lệ")
    payload = recv_exact(sock, length)
    if payload is None:
        raise EOFError("Kết nối đóng trước khi nhận payload")
    message = json.loads(payload.decode("utf-8"))
    if not isinstance(message, dict):
        raise ValueError("TCP payload phải là JSON object")
    return message
