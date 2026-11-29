"""Hệ thống truyền tệp tin mạng LAN (File Transfer) - Kiến trúc Hybrid On-Demand Pull.

Tác giả: Huy (Network Core & File Transfer)
Đồ án: LAN-CHAT-APPLICATION
Kiến trúc:
    1. Kênh Điều Khiển (Control Plane):
       Gửi metadata tệp (tên, kích thước, SHA-256, IP, port tải) qua tin nhắn Chat 1-1
       hoặc Group Chat (dưới 1 KB JSON, không làm phình dung lượng và không nghẽn chat).
    2. Kênh Dữ Liệu (Data Plane - On-Demand Pull):
       Bên gửi mở FileServer nhị phân tạm thời.
       Các bên nhận tự mở kết nối TCP riêng biệt kéo trực tiếp (Raw Binary Streaming)
       về thư mục downloads/ với tốc độ tối đa của card mạng (không qua Base64).
       Sau khi tải xong, tự động kiểm tra mã băm SHA-256 đảm bảo tính toàn vẹn 100%.
"""

from __future__ import annotations

from contextlib import contextmanager
import dataclasses
import hashlib
import json
import logging
import os
import socket
import struct
import tempfile
import threading
import time
from typing import Callable, Optional
import uuid

from lan_chat.protocol import (TYPE_FILE_ANNOUNCE, TYPE_GROUP_FILE_ANNOUNCE,
                      build_file_announcement)

# Cấu hình mặc định cho truyền file
DEFAULT_DOWNLOADS_DIR = "downloads"
FILE_CHUNK_SIZE = 64 * 1024  # 64 KB mỗi lần đọc/ghi socket
FILE_SOCKET_TIMEOUT = 15.0   # 15 giây timeout cho socket truyền file
FILE_MAGIC_HEADER = b"LANC_FILE_V1"

_download_paths_lock = threading.Lock()


@contextmanager
def _lock_partial(path):
    """Cả hai: giữ độc quyền phần tải dở giữa nhiều profile hoặc process."""
    locks_dir = os.path.join(tempfile.gettempdir(), "LAN-CHAT-file-locks")
    os.makedirs(locks_dir, exist_ok=True)
    lock_name = hashlib.sha256(os.path.normcase(os.path.abspath(path)).encode()).hexdigest() + ".lock"
    handle = open(os.path.join(locks_dir, lock_name), "a+b")
    acquired = False
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        acquired = True
        yield
    except OSError as exc:
        if not acquired:
            raise FileTransferError("Tệp đang được tải bởi một phiên khác") from exc
        raise
    finally:
        handle.close()


class FileTransferError(Exception):
    """Lỗi chung trong quá trình truyền file."""
    pass


class FileIntegrityError(FileTransferError):
    """Lỗi toàn vẹn dữ liệu: mã băm SHA-256 nhận được không khớp với file gốc."""
    pass


class FileNotFoundTransferError(FileTransferError):
    """Không tìm thấy tệp được yêu cầu trên File Server."""
    pass


@dataclasses.dataclass
class FileMetadata:
    """Chứa toàn bộ thông tin mô tả tệp tin để gửi qua kênh Chat."""
    transfer_id: str
    file_name: str
    file_size: int
    sha256: str
    sender_id: str
    sender_ip: str
    sender_port: int
    group_id: Optional[str] = None
    description: str = ""

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> FileMetadata:
        return cls(
            transfer_id=str(data["transfer_id"]),
            file_name=str(data["file_name"]),
            file_size=int(data["file_size"]),
            sha256=str(data["sha256"]),
            sender_id=str(data["sender_id"]),
            sender_ip=str(data["sender_ip"]),
            sender_port=int(data["sender_port"]),
            group_id=data.get("group_id"),
            description=str(data.get("description", "")),
        )


def calculate_file_sha256(file_path: str, chunk_size: int = FILE_CHUNK_SIZE,
                          cancel_event: threading.Event | None = None) -> tuple[int, str]:
    """Tính toán kích thước tệp và mã băm SHA-256 theo từng chunk để không tốn RAM.
    
    Args:
        file_path: Đường dẫn tệp tin trên ổ đĩa.
        chunk_size: Kích thước mỗi khối đọc (mặc định 64 KB).
        
    Returns:
        tuple[file_size, sha256_hex_string]
    """
    if not os.path.isfile(file_path):
        raise FileNotFoundError(f"Không tìm thấy tệp tin: {file_path}")

    hasher = hashlib.sha256()
    total_bytes = 0

    with open(file_path, "rb") as f:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise FileTransferError("Đã hủy chuẩn bị tệp")
            chunk = f.read(chunk_size)
            if not chunk:
                break
            total_bytes += len(chunk)
            hasher.update(chunk)

    return total_bytes, hasher.hexdigest()


def get_unique_filepath(target_dir: str, file_name: str) -> str:
    """Tạo đường dẫn tệp không bị ghi đè trong thư mục downloads.
    
    Ví dụ: nếu 'tailieu.pdf' đã tồn tại, sẽ trả về 'downloads/tailieu (1).pdf'.
    """
    os.makedirs(target_dir, exist_ok=True)
    base_name, ext = os.path.splitext(file_name)
    target_path = os.path.join(target_dir, file_name)
    counter = 1

    while os.path.exists(target_path):
        target_path = os.path.join(target_dir, f"{base_name} ({counter}){ext}")
        counter += 1

    return target_path


def format_bytes(num_bytes: int | float) -> str:
    """Chuyển đổi số bytes thành chuỗi dung lượng thân thiện (KB, MB, GB)."""
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if abs(num_bytes) < 1024.0:
            return f"{num_bytes:3.1f} {unit}"
        num_bytes /= 1024.0
    return f"{num_bytes:.1f} PB"


def format_progress_bar(current: int, total: int, width: int = 20) -> str:
    """Tạo thanh tiến độ trực quan dạng văn bản.
    
    Ví dụ: '[==========>          ] 50.0% (25.0 MB / 50.0 MB)'
    """
    if total <= 0:
        percent = 1.0
    else:
        percent = max(0.0, min(1.0, current / total))
    filled = int(round(width * percent))
    bar = "=" * (filled - 1) + ">" if (filled > 0 and percent < 1.0) else "=" * filled
    bar = bar.ljust(width, " ")
    return f"[{bar}] {percent * 100:5.1f}% ({format_bytes(current)} / {format_bytes(total)})"


# ==============================================================================
# 1. PHÍA GỬI TỆP TIN: FileServer (Mini Dedicated Data-Plane Server)
# ==============================================================================

class FileServer:
    """Máy chủ truyền tệp nhị phân độc lập chạy trên máy người gửi.
    
    - Lắng nghe trên cổng ephemeral (port=0) do HĐH cấp tự động.
    - Quản lý danh sách các tệp đang được chia sẻ (Mapping transfer_id -> File Path).
    - Hỗ trợ nhiều người nhận kéo file đồng thời (Multi-client threading).
    - Stream trực tiếp Raw Binary qua socket, không qua Base64, tốc độ tối đa.
    """

    def __init__(self, bind_ip: str = "0.0.0.0", port: int = 0) -> None:
        self.bind_ip = bind_ip
        self.requested_port = port
        self.actual_port: int = 0
        self._server_sock: Optional[socket.socket] = None
        self._stop_event = threading.Event()
        self._accept_thread: Optional[threading.Thread] = None

        # Lock bảo vệ bảng tệp chia sẻ: transfer_id -> {path, metadata}
        self._lock = threading.Lock()
        self._shared_files: dict[str, dict] = {}
        self._active_connections: set[socket.socket] = set()

        # Callbacks
        self.on_transfer_progress: Optional[Callable[[str, str, int, int], None]] = None
        self.on_transfer_complete: Optional[Callable[[str, str, str], None]] = None
        self.on_transfer_error: Optional[Callable[[str, str, str, str], None]] = None
        self.on_upload_event: Optional[Callable[[str, FileMetadata, tuple, int], None]] = None

    def start(self) -> int:
        """Khởi động server truyền file và trả về cổng thực tế đang lắng nghe."""
        self._server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self._server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._server_sock.bind((self.bind_ip, self.requested_port))
            self._server_sock.listen(10)
            self._server_sock.settimeout(1.0)
        except OSError:
            self._server_sock.close()
            self._server_sock = None
            raise

        self.actual_port = self._server_sock.getsockname()[1]
        self._stop_event.clear()

        self._accept_thread = threading.Thread(
            target=self._accept_loop,
            daemon=True,
            name=f"FileServer-Accept-{self.actual_port}",
        )
        self._accept_thread.start()
        return self.actual_port

    def register_file(
        self,
        file_path: str,
        sender_id: str,
        sender_ip: str,
        transfer_id: Optional[str] = None,
        group_id: Optional[str] = None,
        description: str = "",
    ) -> FileMetadata:
        """Đăng ký một tệp tin lên server để sẵn sàng cho các peer kéo về."""
        abs_path = os.path.abspath(file_path)
        if not os.path.isfile(abs_path):
            raise FileNotFoundError(f"Tệp tin không tồn tại: {file_path}")

        file_size, sha256_hex = calculate_file_sha256(abs_path, cancel_event=self._stop_event)
        file_name = os.path.basename(abs_path)

        if not transfer_id:
            transfer_id = uuid.uuid4().hex

        metadata = FileMetadata(
            transfer_id=transfer_id,
            file_name=file_name,
            file_size=file_size,
            sha256=sha256_hex,
            sender_id=sender_id,
            sender_ip=sender_ip,
            sender_port=self.actual_port,
            group_id=group_id,
            description=description,
        )

        with self._lock:
            if self._stop_event.is_set():
                raise FileTransferError("FileServer đã dừng")
            self._shared_files[transfer_id] = {
                "path": abs_path,
                "metadata": metadata,
                "bytes_sent_total": 0,
            }

        return metadata

    def unregister_file(self, transfer_id: str) -> None:
        """Hủy đăng ký một tệp tin khi không còn muốn chia sẻ."""
        with self._lock:
            self._shared_files.pop(transfer_id, None)

    def _accept_loop(self) -> None:
        """Vòng lặp chấp nhận các kết nối kéo tệp từ các peer."""
        while not self._stop_event.is_set():
            try:
                conn, addr = self._server_sock.accept()
            except socket.timeout:
                continue
            except OSError as exc:
                self._report_error("", "", self.bind_ip, exc)
                break

            with self._lock:
                if self._stop_event.is_set():
                    conn.close()
                    return
                self._active_connections.add(conn)

            worker = threading.Thread(
                target=self._handle_client,
                args=(conn, addr),
                daemon=True,
                name=f"FileServer-Worker-{addr[0]}:{addr[1]}",
            )
            worker.start()

    def _handle_client(self, conn: socket.socket, addr: tuple) -> None:
        """Xử lý yêu cầu kéo file từ một client kết nối tới."""
        transfer_id = ""
        file_name = ""
        response_started = False
        metadata = None
        bytes_sent = 0
        try:
            conn.settimeout(FILE_SOCKET_TIMEOUT)

            # 1. Đọc frame yêu cầu từ client (Header 4-byte độ dài + JSON UTF-8)
            raw_len = self._recv_exact(conn, 4)
            if len(raw_len) != 4:
                raise EOFError("Client đóng kết nối trước khi gửi đủ yêu cầu tải tệp")
            req_len = struct.unpack("!I", raw_len)[0]
            if not 0 < req_len <= 65536:
                raise ValueError("Header yêu cầu tệp quá lớn")

            raw_req = self._recv_exact(conn, req_len)
            if len(raw_req) != req_len:
                raise EOFError("Client đóng kết nối giữa yêu cầu tải tệp")
            request = json.loads(raw_req.decode("utf-8"))
            if not isinstance(request, dict) or request.get("action") != "PULL":
                raise ValueError("Yêu cầu tải tệp không hợp lệ")
            requested_id = request.get("transfer_id")
            if not isinstance(requested_id, str) or not requested_id:
                raise ValueError("transfer_id phải là chuỗi không rỗng")
            transfer_id = requested_id

            # 2. Kiểm tra tính hợp lệ của transfer_id
            with self._lock:
                file_entry = self._shared_files.get(transfer_id)

            if not file_entry:
                raise FileNotFoundTransferError("Tệp tin không tồn tại hoặc đã bị hủy")

            file_path = file_entry["path"]
            metadata: FileMetadata = file_entry["metadata"]
            file_name = metadata.file_name
            offset = request.get("offset", 0)
            if type(offset) is not int or not 0 <= offset <= metadata.file_size:
                raise FileTransferError("Offset tải tiếp không hợp lệ")

            # 3. Phản hồi xác nhận sẵn sàng truyền file
            resp = {
                "status": "OK",
                "transfer_id": metadata.transfer_id,
                "file_name": metadata.file_name,
                "file_size": metadata.file_size,
                "sha256": metadata.sha256,
                "offset": offset,
            }
            # 4. Bắt đầu stream dữ liệu nhị phân nguyên bản (Raw Binary Stream)
            last_percent = -10
            with open(file_path, "rb") as f:
                if os.fstat(f.fileno()).st_size != metadata.file_size:
                    raise FileTransferError("Kích thước tệp đã thay đổi. Hãy chia sẻ lại.")
                f.seek(offset)
                bytes_sent = offset
                response_started = True
                self._send_json(conn, resp)
                while bytes_sent < metadata.file_size and not self._stop_event.is_set():
                    chunk = f.read(min(FILE_CHUNK_SIZE, metadata.file_size - bytes_sent))
                    if not chunk:
                        raise EOFError(f"Tệp dừng giữa chừng ({bytes_sent}/{metadata.file_size} byte)")
                    conn.sendall(chunk)
                    bytes_sent += len(chunk)
                    percent = bytes_sent * 100 // metadata.file_size
                    if self.on_upload_event and percent >= last_percent + 10:
                        self.on_upload_event("FILE_SENDING", metadata, addr, bytes_sent)
                        last_percent = percent

                    if self.on_transfer_progress:
                        self.on_transfer_progress(
                            transfer_id, metadata.file_name, bytes_sent, metadata.file_size
                        )

            if bytes_sent == metadata.file_size and self.on_transfer_complete:
                self.on_transfer_complete(transfer_id, metadata.file_name, addr[0])
            if bytes_sent == metadata.file_size and self.on_upload_event:
                self.on_upload_event("FILE_SENT", metadata, addr, bytes_sent)

        except (OSError, ValueError, EOFError, FileTransferError) as exc:
            if not self._stop_event.is_set() and not response_started and not isinstance(exc, EOFError):
                try:
                    error_text = str(exc) if isinstance(exc, FileTransferError) else "Không thể chuẩn bị tệp"
                    self._send_json(conn, {"status": "ERROR", "message": error_text})
                except OSError:
                    pass
            self._report_error(transfer_id, file_name, addr[0], exc)
            if metadata is not None and self.on_upload_event:
                self.on_upload_event("FILE_SEND_FAILED", metadata, addr, bytes_sent)
        finally:
            with self._lock:
                self._active_connections.discard(conn)
            _close_file_socket(conn)

    def _report_error(self, transfer_id: str, file_name: str, peer_ip: str, exc: Exception) -> None:
        if self._stop_event.is_set():
            return
        if self.on_transfer_error is not None:
            self.on_transfer_error(transfer_id, file_name, peer_ip, str(exc))
        else:
            logging.getLogger(__name__).warning("Lỗi gửi tệp %s tới %s: %s",
                                                file_name or transfer_id, peer_ip, exc)

    def _recv_exact(self, conn: socket.socket, num_bytes: int) -> bytes:
        """Đọc chính xác num_bytes từ socket."""
        buf = bytearray()
        while len(buf) < num_bytes:
            chunk = conn.recv(num_bytes - len(buf))
            if not chunk:
                break
            buf.extend(chunk)
        return bytes(buf)

    def _send_json(self, conn: socket.socket, data: dict) -> None:
        """Gửi gói tin JSON có tiền tố 4 byte độ dài."""
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        header = struct.pack("!I", len(payload))
        conn.sendall(header + payload)

    def stop(self) -> None:
        """Dừng server truyền tệp và giải phóng toàn bộ socket."""
        self._stop_event.set()
        if self._server_sock:
            try:
                self._server_sock.close()
            except OSError:
                pass

        with self._lock:
            conns = list(self._active_connections)
            self._active_connections.clear()
            self._shared_files.clear()

        for c in conns:
            _close_file_socket(c)

        if self._accept_thread and self._accept_thread.is_alive():
            self._accept_thread.join(timeout=1.0)


# ==============================================================================
# 2. PHÍA NHẬN TỆP TIN: FileDownloader (On-Demand Binary Stream Puller)
# ==============================================================================

def _close_file_socket(sock: socket.socket) -> None:
    """Đánh thức kết nối tải đang đợi và giải phóng socket."""
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    sock.close()


class _DownloadCancellation(threading.Event):
    """Hủy worker tải và đánh thức socket đang chờ I/O."""

    def __init__(self) -> None:
        super().__init__()
        self._socket_lock = threading.Lock()
        self._socket: socket.socket | None = None

    def attach(self, sock: socket.socket) -> None:
        with self._socket_lock:
            if self.is_set():
                raise FileTransferError("Đã hủy tải tệp")
            self._socket = sock

    def detach(self) -> None:
        with self._socket_lock:
            self._socket = None

    def set(self) -> None:
        with self._socket_lock:
            super().set()
            if self._socket is not None:
                _close_file_socket(self._socket)


class FileDownloader:
    """Luồng kéo tệp tin nhị phân trực tiếp từ FileServer của người gửi.
    
    - Kết nối thẳng tới IP:Port của người gửi (không qua Host, không làm phiền kênh chat).
    - Tải nhị phân trực tiếp vào file tạm `.part`.
    - Tính mã băm SHA-256 song song trong lúc nhận dữ liệu.
    - So khớp SHA-256 sau khi nhận xong:
        + Nếu khớp: Đổi tên thành file chính thức trong downloads/.
        + SHA-256 sai: xóa phần tải dở và báo FileIntegrityError.
        + Khi resume=True: giữ phần đã nhận nếu mất mạng, gửi offset khi tải lại.
    """

    @staticmethod
    def download_sync(
        metadata: FileMetadata | dict,
        target_dir: str = DEFAULT_DOWNLOADS_DIR,
        on_progress: Optional[Callable[[int, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        resume: bool = False,
    ) -> str:
        """Tải tệp tin đồng bộ (Blocking). Trả về đường dẫn tệp hoàn tất trên đĩa."""
        raw_metadata = metadata if isinstance(metadata, dict) else metadata.to_dict()
        metadata = FileMetadata.from_dict(build_file_announcement(raw_metadata)["file_metadata"])
        os.makedirs(target_dir, exist_ok=True)
        part_path = None
        guard = None
        offset = 0
        hasher = hashlib.sha256()
        if resume:
            identity = f"{metadata.sender_id}:{metadata.transfer_id}:{metadata.sha256}"
            part_path = os.path.join(target_dir, hashlib.sha256(identity.encode()).hexdigest() + ".part")

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(FILE_SOCKET_TIMEOUT)

        try:
            if resume:
                guard = _lock_partial(part_path)
                guard.__enter__()
                offset = os.path.getsize(part_path) if os.path.exists(part_path) else 0
                if offset > metadata.file_size:
                    with open(part_path, "wb"):
                        pass
                    offset = 0
            if offset:
                with open(part_path, "rb") as prefix:
                    remaining = offset
                    while remaining:
                        if cancel_event is not None and cancel_event.is_set():
                            raise FileTransferError("Đã hủy tải tệp")
                        block = prefix.read(min(FILE_CHUNK_SIZE, remaining))
                        if not block:
                            raise FileTransferError("Phần tải dở đã thay đổi")
                        hasher.update(block)
                        remaining -= len(block)
            if isinstance(cancel_event, _DownloadCancellation):
                cancel_event.attach(sock)
            sock.connect((metadata.sender_ip, metadata.sender_port))

            # 1. Gửi yêu cầu kéo tệp (Header 4 byte + JSON UTF-8)
            req = {"action": "PULL", "transfer_id": metadata.transfer_id, "offset": offset}
            req_bytes = json.dumps(req).encode("utf-8")
            sock.sendall(struct.pack("!I", len(req_bytes)) + req_bytes)

            # 2. Đọc phản hồi từ File Server
            raw_len = bytearray()
            while len(raw_len) < 4:
                chunk = sock.recv(4 - len(raw_len))
                if not chunk:
                    raise FileTransferError("Server đóng kết nối trước khi gửi phản hồi")
                raw_len.extend(chunk)

            resp_len = struct.unpack("!I", bytes(raw_len))[0]
            if not 0 < resp_len <= 65536:
                raise FileTransferError("Độ dài phản hồi tệp không hợp lệ")
            raw_resp = bytearray()
            while len(raw_resp) < resp_len:
                chunk = sock.recv(resp_len - len(raw_resp))
                if not chunk:
                    raise FileTransferError("Dữ liệu phản hồi JSON không đầy đủ")
                raw_resp.extend(chunk)

            response = json.loads(raw_resp.decode("utf-8"))
            if not isinstance(response, dict):
                raise FileTransferError("Phản hồi tệp phải là JSON object")
            if response.get("status") != "OK":
                raise FileNotFoundTransferError(response.get("message", "Lỗi tải tệp"))

            accepted = response.get("offset", 0)
            if type(accepted) is not int or accepted not in (0, offset):
                raise FileTransferError("Server phản hồi offset tải tiếp không hợp lệ")
            if "file_size" in response and response["file_size"] != metadata.file_size:
                raise FileTransferError("Kích thước tệp trên server đã thay đổi")
            if "sha256" in response and (not isinstance(response["sha256"], str)
                                           or response["sha256"].lower() != metadata.sha256.lower()):
                raise FileIntegrityError("SHA-256 metadata trên server không khớp")
            if accepted == 0:
                hasher = hashlib.sha256()
            offset = accepted
            # 3. Stream dữ liệu nhị phân về đĩa và tính SHA-256
            bytes_received = offset
            if on_progress:
                on_progress(bytes_received, metadata.file_size)
            partial = (open(part_path, "ab" if offset else "wb") if resume else
                       tempfile.NamedTemporaryFile(mode="wb", dir=target_dir, suffix=".part", delete=False))
            with partial as f:
                part_path = f.name
                while bytes_received < metadata.file_size:
                    if cancel_event and cancel_event.is_set():
                        raise FileTransferError("Người dùng đã hủy quá trình tải tệp")

                    remaining = metadata.file_size - bytes_received
                    read_size = min(FILE_CHUNK_SIZE, remaining)
                    chunk = sock.recv(read_size)
                    if not chunk:
                        raise FileTransferError(
                            f"Kết nối bị ngắt giữa chừng ({bytes_received}/{metadata.file_size} bytes)"
                        )

                    f.write(chunk)
                    hasher.update(chunk)
                    bytes_received += len(chunk)

                    if on_progress:
                        on_progress(bytes_received, metadata.file_size)

            # 4. Kiểm tra toàn vẹn mã băm SHA-256
            calculated_hash = hasher.hexdigest()
            if calculated_hash.lower() != metadata.sha256.lower():
                raise FileIntegrityError(
                    f"SHA-256 không khớp! File bị lỗi dữ liệu.\n"
                    f"Kỳ vọng: {metadata.sha256}\nThực tế: {calculated_hash}"
                )

            # 5. Đổi tên từ .part thành tên file hoàn tất
            with _download_paths_lock:
                if cancel_event is not None and cancel_event.is_set():
                    raise FileTransferError("Đã hủy tải tệp")
                final_path = get_unique_filepath(target_dir, metadata.file_name)
                os.rename(part_path, final_path)
            return final_path

        except Exception as exc:
            if part_path is not None and (not resume or isinstance(exc, FileIntegrityError)
                                         or (cancel_event is not None and cancel_event.is_set())):
                try:
                    os.remove(part_path)
                except OSError:
                    pass
            raise
        finally:
            if isinstance(cancel_event, _DownloadCancellation):
                cancel_event.detach()
            sock.close()
            if guard is not None:
                guard.__exit__(None, None, None)

    @staticmethod
    def download_async(
        metadata: FileMetadata | dict,
        target_dir: str = DEFAULT_DOWNLOADS_DIR,
        on_progress: Optional[Callable[[int, int], None]] = None,
        on_complete: Optional[Callable[[str], None]] = None,
        on_error: Optional[Callable[[Exception], None]] = None,
        resume: bool = False,
    ) -> tuple[threading.Thread, threading.Event]:
        """Tải tệp tin bất đồng bộ trên một worker thread riêng để không chặn UI/CLI."""
        cancel_event = _DownloadCancellation()

        def _worker():
            try:
                saved_path = FileDownloader.download_sync(
                    metadata,
                    target_dir=target_dir,
                    on_progress=on_progress,
                    cancel_event=cancel_event, resume=resume,
                )
            except Exception as exc:
                if on_error:
                    on_error(exc)
            else:
                if on_complete:
                    on_complete(saved_path)

        thread = threading.Thread(
            target=_worker,
            daemon=True,
            name=f"FileDownloader-{getattr(metadata, 'file_name', 'file')}",
        )
        thread.start()
        return thread, cancel_event


# ==============================================================================
# 3. FACADE ĐIỀU PHỐI CHUNG: FileTransferManager
# ==============================================================================

class FileTransferManager:
    """Quản lý cấp cao các thao tác truyền tệp cho ứng dụng LAN Chat.
    
    Đây là điểm ghép nối duy nhất để Khang (Backend) và Lâm (CLI) sử dụng:
    - Huy đã đóng gói trọn vẹn toàn bộ nghiệp vụ mạng, socket và kiểm tra toàn vẹn.
    - Khang và Lâm chỉ cần gọi các hàm tiện ích trong class này.
    """

    def __init__(
        self,
        self_peer_id: str,
        self_ip: str,
        downloads_dir: str = DEFAULT_DOWNLOADS_DIR,
    ) -> None:
        self.self_peer_id = self_peer_id
        self.self_ip = self_ip
        self.downloads_dir = downloads_dir
        self.server = FileServer(bind_ip="0.0.0.0", port=0)
        self._server_started = False
        self._closed = False
        self._lock = threading.Lock()
        self._active_downloads: dict[tuple[str, str], tuple[threading.Thread, threading.Event]] = {}

    def ensure_server_running(self) -> int:
        """Đảm bảo FileServer đã khởi chạy, trả về port đang lắng nghe."""
        with self._lock:
            if self._closed:
                raise FileTransferError("Trình quản lý tệp đã dừng")
            if not self._server_started:
                self.server.start()
                self._server_started = True
            return self.server.actual_port

    def prepare_file_announcement(
        self,
        file_path: str,
        group_id: Optional[str] = None,
        description: str = "",
        *,
        sender_ip: str | None = None,
    ) -> dict:
        """Đăng ký tệp và tạo frame thông báo riêng cho kênh chat."""
        self.ensure_server_running()
        metadata = self.server.register_file(
            file_path=file_path,
            sender_id=self.self_peer_id,
            sender_ip=sender_ip if sender_ip is not None else self.self_ip,
            group_id=group_id,
            description=description,
        )

        try:
            return build_file_announcement(metadata.to_dict())
        except ValueError:
            self.server.unregister_file(metadata.transfer_id)
            raise

    def fetch_file(
        self,
        file_metadata_dict: dict,
        on_progress: Optional[Callable[[int, int], None]] = None,
        on_complete: Optional[Callable[[str], None]] = None,
        on_error: Optional[Callable[[Exception], None]] = None,
        resume: bool = False,
    ) -> tuple[threading.Thread, threading.Event]:
        """Tự động tải tệp tin chạy ngầm về thư mục downloads/ khi nhận được thông báo."""
        meta = build_file_announcement(file_metadata_dict)["file_metadata"]
        key = (meta["sender_id"], meta["transfer_id"])

        def finish(callback, result):
            with self._lock:
                self._active_downloads.pop(key, None)
            if callback is not None:
                callback(result)

        with self._lock:
            if self._closed:
                raise FileTransferError("Trình quản lý tệp đã dừng")
            if key in self._active_downloads:
                return self._active_downloads[key]
            download = FileDownloader.download_async(
                metadata=meta, target_dir=self.downloads_dir, resume=resume,
                on_progress=on_progress,
                on_complete=lambda path: finish(on_complete, path),
                on_error=lambda error: finish(on_error, error),
            )
            self._active_downloads[key] = download
            return download

    def cancel_download(self, transfer_id: str) -> bool:
        """Hủy một lượt tải tệp đang diễn ra."""
        with self._lock:
            events = [event for (_, item_id), (_, event) in self._active_downloads.items()
                      if item_id == transfer_id]
        for event in events:
            event.set()
        return bool(events)

    def close(self) -> None:
        """Dọn dẹp và đóng toàn bộ server truyền file."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            downloads = list(self._active_downloads.values())
            server_started = self._server_started
        for _, event in downloads:
            event.set()
        if server_started:
            self.server.stop()
        deadline = time.monotonic() + 2
        for thread, _ in downloads:
            if thread is not threading.current_thread():
                thread.join(timeout=max(0, deadline - time.monotonic()))
