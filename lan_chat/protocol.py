"""Định dạng HELLO qua UDP và CHAT qua TCP của LAN Chat."""

import ipaddress
import json
import math
from pathlib import PureWindowsPath
import re
import socket
import struct

from lan_chat.config import BUFFER_SIZE, MAX_FRAME_SIZE

UX_VERSION = 1
TYPE_TYPING = "TYPING"
TYPE_READ_RECEIPT = "READ_RECEIPT"
TYPE_GROUP_TYPING = "GROUP_TYPING"
TYPE_GROUP_READ_RECEIPT = "GROUP_READ_RECEIPT"
ACTIVITY_TYPES = (TYPE_TYPING, TYPE_READ_RECEIPT, TYPE_GROUP_TYPING, TYPE_GROUP_READ_RECEIPT)
TYPE_CHAT = "CHAT"
TYPE_CHAT_OPEN = "CHAT_OPEN"
TYPE_CHAT_ACCEPT = "CHAT_ACCEPT"
TYPE_CHAT_REJECT = "CHAT_REJECT"
TYPE_CHAT_CLOSE = "CHAT_CLOSE"
TYPE_CHAT_HISTORY = "CHAT_HISTORY"
PRIVATE_HISTORY_VERSION = 1
PRIVATE_HISTORY_CHUNK_SIZE = min(32768, (MAX_FRAME_SIZE - 2048) // 2)
MAX_PRIVATE_HISTORY_SIZE = 64 * 1024 * 1024
TYPE_TCP_PING = "TCP_PING"
TYPE_TCP_PONG = "TCP_PONG"
TYPE_GROUP_INVITE = "GROUP_INVITE"
TYPE_GROUP_JOIN = "GROUP_JOIN"
TYPE_GROUP_DECLINE = "GROUP_DECLINE"
TYPE_GROUP_MEMBERS = "GROUP_MEMBERS"
TYPE_GROUP_CHAT = "GROUP_CHAT"
TYPE_GROUP_HISTORY = "GROUP_HISTORY"
GROUP_HISTORY_CHUNK_SIZE = min(32768, (MAX_FRAME_SIZE - 512) // 2)
TYPE_GROUP_LEAVE = "GROUP_LEAVE"
TYPE_GROUP_CLOSE = "GROUP_CLOSE"
TYPE_GROUP_LINK = "GROUP_LINK"
TYPE_GROUP_LINK_ACCEPT = "GROUP_LINK_ACCEPT"
GROUP_MESH_VERSION = 1
TYPE_FILE_ANNOUNCE = "FILE_ANNOUNCE"
TYPE_GROUP_FILE_ANNOUNCE = "GROUP_FILE_ANNOUNCE"
FILE_ANNOUNCEMENT_TYPES = (TYPE_FILE_ANNOUNCE, TYPE_GROUP_FILE_ANNOUNCE)
GROUP_MESSAGE_TYPES = frozenset((TYPE_GROUP_INVITE, TYPE_GROUP_JOIN,
                                 TYPE_GROUP_DECLINE, TYPE_GROUP_MEMBERS,
                                 TYPE_GROUP_CHAT, TYPE_GROUP_LEAVE,
                                 TYPE_GROUP_CLOSE, TYPE_GROUP_FILE_ANNOUNCE, TYPE_GROUP_HISTORY,
                                 TYPE_GROUP_LINK, TYPE_GROUP_LINK_ACCEPT, TYPE_GROUP_TYPING, TYPE_GROUP_READ_RECEIPT))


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


def build_chat_control(message_type: str, peer_id: str, reason: str = "", *,
                       history_version: int | None = None, ux_version: int | None = None) -> dict:
    """Cả hai: tạo CHAT_OPEN, CHAT_ACCEPT, CHAT_REJECT hoặc CHAT_CLOSE."""
    message = {"type": message_type, "peer_id": peer_id}
    if ux_version is not None:
        message["ux_version"] = ux_version
    if history_version is not None:
        message["history_version"] = history_version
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
    if "file_metadata" in message:
        raise ValueError("CHAT không chứa file_metadata")
    return message


def validate_tcp_message(message: dict) -> dict:
    """Cả hai: kiểm tra message CHAT hoặc message điều khiển phiên."""
    if not isinstance(message, dict):
        raise ValueError("Thông điệp TCP phải là JSON object")
    message_type = message.get("type")
    if message_type == TYPE_CHAT:
        return validate_chat_message(message)
    if message_type in ACTIVITY_TYPES:
        return validate_activity_message(message)
    if message_type == TYPE_CHAT_HISTORY:
        return validate_private_history_frame(message)
    if message_type in (TYPE_TCP_PING, TYPE_TCP_PONG):
        token = message.get("token")
        if not isinstance(token, str) or not 1 <= len(token) <= 64:
            raise ValueError("Heartbeat TCP cần token hợp lệ")
        return message
    if message_type in FILE_ANNOUNCEMENT_TYPES:
        return validate_file_announcement(message)
    if isinstance(message_type, str) and message_type in GROUP_MESSAGE_TYPES:
        return validate_group_message(message)
    if message_type not in (TYPE_CHAT_OPEN, TYPE_CHAT_ACCEPT,
                            TYPE_CHAT_REJECT, TYPE_CHAT_CLOSE):
        raise ValueError("Loại thông điệp TCP không hợp lệ")
    if not isinstance(message.get("peer_id"), str) or not message["peer_id"]:
        raise ValueError("peer_id phải là chuỗi không rỗng")
    if "ux_version" in message and (type(message["ux_version"]) is not int or message["ux_version"] < 0):
        raise ValueError("Phiên bản UX không hợp lệ")
    if "history_version" in message and (type(message["history_version"]) is not int
                                          or message["history_version"] < 0):
        raise ValueError("Phiên bản đồng bộ lịch sử không hợp lệ")
    if message_type == TYPE_CHAT_REJECT and not isinstance(message.get("reason"), str):
        raise ValueError("CHAT_REJECT cần reason dạng chuỗi")
    return message


def build_activity_message(peer_id: str, *, active=None, msg_ids=None, group_id=None) -> dict:
    """Cả hai: tạo chỉ báo soạn tin hoặc xác nhận đã xem từ người nhận."""
    kind = TYPE_TYPING if active is not None else TYPE_READ_RECEIPT
    if group_id is not None:
        kind = TYPE_GROUP_TYPING if active is not None else TYPE_GROUP_READ_RECEIPT
    message = {"type": kind, "peer_id": peer_id}
    if group_id is not None:
        message["group_id"] = group_id
    message.update({"active": active} if active is not None else {"msg_ids": msg_ids})
    return validate_activity_message(message)


def validate_activity_message(message: dict) -> dict:
    """Cả hai: giới hạn dữ liệu UX và kiểm tra phạm vi riêng/nhóm."""
    if not isinstance(message.get("peer_id"), str) or not message["peer_id"]:
        raise ValueError("Thông báo UX thiếu peer_id")
    grouped = message["type"] in (TYPE_GROUP_TYPING, TYPE_GROUP_READ_RECEIPT)
    if grouped:
        if not isinstance(message.get("group_id"), str) or not message["group_id"]:
            raise ValueError("Thông báo UX nhóm thiếu group_id")
    elif "group_id" in message:
        raise ValueError("Thông báo UX riêng chứa group_id")
    if message["type"] in (TYPE_TYPING, TYPE_GROUP_TYPING):
        if type(message.get("active")) is not bool:
            raise ValueError("TYPING cần active kiểu bool")
    else:
        ids = message.get("msg_ids")
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 100
                or any(not isinstance(key, str) or not 1 <= len(key) <= 512 for key in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError("READ_RECEIPT cần tối đa 100 msg_id khác nhau")
    return message


def validate_private_history_frame(message: dict) -> dict:
    """Cả hai: kiểm tra định danh, thứ tự và kích thước chunk lịch sử riêng."""
    for key in ("peer_id", "recipient_id", "sync_id"):
        if not isinstance(message.get(key), str) or not 1 <= len(message[key]) <= 128:
            raise ValueError(f"CHAT_HISTORY thiếu {key} hợp lệ")
    if type(message.get("sequence")) is not int or message["sequence"] < 0:
        raise ValueError("CHAT_HISTORY cần sequence không âm")
    if type(message.get("final")) is not bool:
        raise ValueError("CHAT_HISTORY cần final dạng bool")
    data = message.get("data")
    if (not isinstance(data, str) or not 0 < len(data) <= PRIVATE_HISTORY_CHUNK_SIZE
            or not data.isascii()):
        raise ValueError("Chunk lịch sử riêng không hợp lệ")
    if "error" in message and (not isinstance(message["error"], str)
            or not 1 <= len(message["error"]) <= 512 or not message["final"]
            or message["sequence"] != 0 or data != "[]"):
        raise ValueError("Thông báo lỗi lịch sử riêng không hợp lệ")
    return message


def validate_private_history(history: list, first_id: str, second_id: str) -> list[dict]:
    """Cả hai: chỉ nhận bản ghi thuộc đúng hai peer, chuẩn hóa dữ liệu được chia sẻ."""
    if not isinstance(history, list):
        raise ValueError("Lịch sử riêng phải là danh sách")
    records = []
    participants = {first_id, second_id}
    for item in history:
        if not isinstance(item, dict) or "group_id" in item or "file_metadata" in item:
            raise ValueError("Lịch sử riêng chứa bản ghi sai phạm vi")
        if (not isinstance(item.get("sender_id"), str) or not isinstance(item.get("recipient_id"), str)
                or item["sender_id"] not in participants or item["recipient_id"] not in participants
                or item["sender_id"] == item["recipient_id"]):
            raise ValueError("Lịch sử riêng không khớp hai peer")
        for key in ("msg_id", "sender_name"):
            if not isinstance(item.get(key), str) or not 1 <= len(item[key]) <= 512:
                raise ValueError(f"Lịch sử riêng thiếu {key}")
        if item.get("kind") not in ("text", "file") or not isinstance(item.get("content"), str):
            raise ValueError("Nội dung lịch sử riêng không hợp lệ")
        timestamp = item.get("timestamp")
        try:
            valid_time = type(timestamp) in (int, float) and math.isfinite(timestamp) and timestamp >= 0
        except OverflowError:
            valid_time = False
        if not valid_time:
            raise ValueError("Timestamp lịch sử riêng không hợp lệ")
        record = {key: item[key] for key in ("msg_id", "sender_id", "recipient_id", "sender_name",
                                             "content", "timestamp", "kind")}
        if "transfer_id" in item:
            transfer_id = item["transfer_id"]
            if (record["kind"] != "file" or not isinstance(transfer_id, str)
                    or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", transfer_id)
                    or record["msg_id"] != f"file:{record['sender_id']}:{transfer_id}"):
                raise ValueError("Bản ghi tệp lịch sử không hợp lệ")
            record["transfer_id"] = transfer_id
        records.append(record)
    return records


def build_private_history_chunks(peer_id: str, recipient_id: str, sync_id: str, history: list[dict]):
    """Cả hai: chia snapshot lịch sử thành frame JSON nhỏ có sequence và final."""
    data = json.dumps(validate_private_history(history, peer_id, recipient_id), ensure_ascii=True,
                      separators=(",", ":"), allow_nan=False)
    if len(data) > MAX_PRIVATE_HISTORY_SIZE:
        raise ValueError("Lịch sử riêng vượt giới hạn đồng bộ 64 MiB")
    for sequence, start in enumerate(range(0, len(data), PRIVATE_HISTORY_CHUNK_SIZE)):
        yield validate_tcp_message({"type": TYPE_CHAT_HISTORY, "peer_id": peer_id,
            "recipient_id": recipient_id, "sync_id": sync_id, "sequence": sequence,
            "data": data[start:start + PRIVATE_HISTORY_CHUNK_SIZE],
            "final": start + PRIVATE_HISTORY_CHUNK_SIZE >= len(data)})


def _valid_membership_id(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) is not None


def validate_group_message(message: dict) -> dict:
    """Cả hai: kiểm tra dữ liệu điều khiển và tin nhắn phòng nhóm."""
    if not isinstance(message, dict):
        raise ValueError("Thông điệp nhóm phải là JSON object")
    message_type = message.get("type")
    if message_type in (TYPE_GROUP_TYPING, TYPE_GROUP_READ_RECEIPT):
        return validate_activity_message(message)
    if message_type == TYPE_GROUP_FILE_ANNOUNCE:
        return validate_file_announcement(message)
    if not isinstance(message_type, str) or message_type not in GROUP_MESSAGE_TYPES:
        raise ValueError("Loại thông điệp nhóm không hợp lệ")
    if not isinstance(message.get("group_id"), str) or not message["group_id"]:
        raise ValueError("group_id phải là chuỗi không rỗng")
    identity_key = "sender_id" if message_type == TYPE_GROUP_CHAT else "peer_id"
    if not isinstance(message.get(identity_key), str) or not message[identity_key]:
        raise ValueError(f"{identity_key} phải là chuỗi không rỗng")
    if "ux_version" in message and (type(message["ux_version"]) is not int or message["ux_version"] < 0):
        raise ValueError("Phiên bản UX nhóm không hợp lệ")
    if message_type in (TYPE_GROUP_INVITE, TYPE_GROUP_JOIN, TYPE_GROUP_LINK, TYPE_GROUP_LINK_ACCEPT):
        if type(message.get("mesh_version")) is not int or message["mesh_version"] != GROUP_MESH_VERSION:
            raise ValueError("Phiên bản giao thức nhóm không tương thích")
        if not _valid_membership_id(message.get("membership_id")):
            raise ValueError("Định danh lượt tham gia nhóm không hợp lệ")
    if message_type == TYPE_GROUP_INVITE:
        if not isinstance(message.get("group_name"), str) or not message["group_name"].strip():
            raise ValueError("GROUP_INVITE cần group_name")
        if not isinstance(message.get("creator_id"), str) or not message["creator_id"]:
            raise ValueError("GROUP_INVITE cần creator_id")
    elif message_type == TYPE_GROUP_MEMBERS:
        roster, retired = message.get("roster"), message.get("retired")
        if (not isinstance(roster, dict) or
                any(not _valid_membership_id(key) or not isinstance(peer, str) or not peer
                    for key, peer in roster.items()) or
                not isinstance(retired, list) or any(not _valid_membership_id(key) for key in retired)):
            raise ValueError("GROUP_MEMBERS có dữ liệu thành viên không hợp lệ")
    elif message_type == TYPE_GROUP_HISTORY:
        if type(message.get("sequence")) is not int or message["sequence"] < 0:
            raise ValueError("GROUP_HISTORY cần sequence không âm")
        if type(message.get("final")) is not bool:
            raise ValueError("GROUP_HISTORY cần final dạng bool")
        data = message.get("data")
        if not isinstance(data, str) or not 0 < len(data) <= GROUP_HISTORY_CHUNK_SIZE:
            raise ValueError("GROUP_HISTORY có dữ liệu không hợp lệ")
    elif message_type == TYPE_GROUP_CHAT:
        if "file_metadata" in message:
            raise ValueError("GROUP_CHAT không chứa file_metadata")
        if not isinstance(message.get("content"), str) or not message["content"].strip():
            raise ValueError("GROUP_CHAT cần content không rỗng")
        if not isinstance(message.get("msg_id"), str) or not message["msg_id"]:
            raise ValueError("GROUP_CHAT cần msg_id")
    elif message_type == TYPE_GROUP_DECLINE:
        if not isinstance(message.get("reason"), str):
            raise ValueError("GROUP_DECLINE cần reason")
    return message


def validate_group_history(history: list, group_id: str) -> list[dict]:
    """Cả hai: kiểm tra bản ghi lịch sử, chỉ giữ văn bản và thông báo tệp đã lưu."""
    if not isinstance(history, list):
        raise ValueError("Lịch sử nhóm phải là danh sách")
    records = []
    for item in history:
        if not isinstance(item, dict) or item.get("type") not in (TYPE_GROUP_CHAT, TYPE_GROUP_FILE_ANNOUNCE):
            raise ValueError("Bản ghi lịch sử nhóm không hợp lệ")
        if item.get("group_id", group_id) != group_id:
            raise ValueError("Lịch sử không khớp nhóm")
        if not isinstance(item.get("sender_id"), str) or not item["sender_id"]:
            raise ValueError("Lịch sử thiếu sender_id")
        if not isinstance(item.get("content"), str) or not item["content"].strip():
            raise ValueError("Lịch sử thiếu content")
        timestamp = item.get("timestamp")
        try:
            valid_time = type(timestamp) in (int, float) and math.isfinite(timestamp) and timestamp >= 0
        except OverflowError:
            valid_time = False
        if not valid_time:
            raise ValueError("Timestamp lịch sử không hợp lệ")
        key = "msg_id" if item["type"] == TYPE_GROUP_CHAT else "transfer_id"
        if not isinstance(item.get(key), str) or not item[key]:
            raise ValueError(f"Lịch sử thiếu {key}")
        record = {"type": item["type"], "group_id": group_id,
                  "sender_id": item["sender_id"], key: item[key],
                  "content": item["content"], "timestamp": timestamp}
        if item["type"] == TYPE_GROUP_FILE_ANNOUNCE and "file_metadata" in item:
            metadata = item["file_metadata"]
            validate_file_announcement({"type": TYPE_GROUP_FILE_ANNOUNCE,
                                        "group_id": group_id, "sender_id": item["sender_id"],
                                        "file_metadata": metadata})
            if metadata["transfer_id"] != item["transfer_id"]:
                raise ValueError("Metadata không khớp ID tệp trong lịch sử")
            record["file_metadata"] = dict(metadata)
        records.append(record)
    return records


def build_group_history_chunks(group_id: str, peer_id: str, history: list[dict]):
    """Cả hai: chia JSON lịch sử thành nhiều frame nhỏ, kể cả khi một tin rất dài."""
    data = json.dumps(validate_group_history(history, group_id), ensure_ascii=True,
                      separators=(",", ":"), allow_nan=False)
    for sequence, start in enumerate(range(0, len(data), GROUP_HISTORY_CHUNK_SIZE)):
        yield build_group_message(TYPE_GROUP_HISTORY, group_id, peer_id,
                                  sequence=sequence, data=data[start:start + GROUP_HISTORY_CHUNK_SIZE],
                                  final=start + GROUP_HISTORY_CHUNK_SIZE >= len(data))


def build_file_announcement(metadata: dict) -> dict:
    """Tạo frame điều khiển riêng từ metadata do FileTransferManager đăng ký."""
    message = {"type": TYPE_FILE_ANNOUNCE, "sender_id": metadata.get("sender_id"),
               "file_metadata": dict(metadata)}
    if metadata.get("group_id") is not None:
        message.update(type=TYPE_GROUP_FILE_ANNOUNCE, group_id=metadata["group_id"])
    return validate_file_announcement(message)


def validate_file_announcement(message: dict) -> dict:
    """Kiểm tra phạm vi, người gửi và metadata trước khi mở kết nối tải."""
    if not isinstance(message, dict) or message.get("type") not in FILE_ANNOUNCEMENT_TYPES:
        raise ValueError("Loại thông báo tệp không hợp lệ")
    meta = message.get("file_metadata")
    sender_id = message.get("sender_id")
    if not isinstance(meta, dict) or not isinstance(sender_id, str) or not sender_id.strip():
        raise ValueError("Thông báo tệp thiếu người gửi hoặc metadata")
    group_id = message.get("group_id")
    if message["type"] == TYPE_GROUP_FILE_ANNOUNCE:
        if not isinstance(group_id, str) or not group_id.strip():
            raise ValueError("Thông báo tệp nhóm cần group_id")
    elif group_id is not None:
        raise ValueError("Thông báo tệp riêng không có group_id")
    if meta.get("sender_id") != sender_id or meta.get("group_id") != group_id:
        raise ValueError("Người gửi hoặc group_id trong metadata không khớp")

    transfer_id, digest = meta.get("transfer_id"), meta.get("sha256")
    if not isinstance(transfer_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", transfer_id):
        raise ValueError("transfer_id không hợp lệ")
    if not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
        raise ValueError("SHA-256 không hợp lệ")
    name = meta.get("file_name")
    if (not isinstance(name, str) or not name or name.endswith((".", " "))
            or any(ch in '<>:"/\\|?*' or not ch.isprintable() for ch in name)
            or PureWindowsPath(name).is_reserved()):
        raise ValueError("Tên tệp phải là tên đơn hợp lệ, không chứa đường dẫn")
    size, port = meta.get("file_size"), meta.get("sender_port")
    if type(size) is not int or size < 0 or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Kích thước tệp hoặc cổng tải không hợp lệ")
    ip = meta.get("sender_ip")
    if not isinstance(ip, str):
        raise ValueError("Địa chỉ tải phải là IPv4")
    address = ipaddress.IPv4Address(ip)
    if address.is_unspecified or address.is_multicast or ip == "255.255.255.255":
        raise ValueError("Địa chỉ tải phải là IPv4 unicast")
    if not isinstance(meta.get("description", ""), str):
        raise ValueError("Mô tả tệp phải là chuỗi")
    return message


def describe_file(metadata: dict) -> str:
    """Tạo dòng lịch sử từ metadata tệp đã hợp lệ."""
    return f"[TỆP] {metadata['file_name']} ({metadata['file_size']:,} byte)"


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
