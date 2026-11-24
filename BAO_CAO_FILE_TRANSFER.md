# Báo cáo kiến trúc & Hướng dẫn tích hợp Truyền Tệp (File Transfer) - Huy

**Tác giả:** Trương Phát Huy (Chuyên trách: Network Core & File Transfer)  
**Đồ án:** LAN-CHAT-APPLICATION  
**Kiến trúc:** Hybrid Metadata Control + On-Demand Binary Stream Pull  
**Ngày thực hiện:** Ngày 4 & 5  

---

## 1. Mục tiêu & Nguyên lý Kiến trúc

Để giải quyết bài toán truyền file trong nhóm chat mà **không làm nghẽn kênh chat**, **không làm sập máy Host (Host bottleneck)** và **không tốn $O(N^2)$ socket như Full-Mesh**, nhóm chúng ta đã thống nhất triển khai theo mô hình **Hybrid "Tách đôi đường truyền" (Separation of Control Plane & Data Plane)** tương tự như Telegram, Discord và LocalSend.

```mermaid
flowchart TD
    subgraph ControlPlane["1. Kênh Điều Khiển (Control Plane - Kênh Chat hiện có)"]
        Huy[Huy - Người gửi] -->|Gửi JSON Metadata < 1KB| ChatChannel[Phòng Chat 1-1 / Host Fan-out Nhóm]
        ChatChannel --> Khang[Khang - Người nhận 1]
        ChatChannel --> Lam[Lâm - Người nhận 2]
    end

    subgraph DataPlane["2. Kênh Dữ Liệu Tệp (Data Plane - Raw Binary Streaming)"]
        Huy -->|Mở cổng TCP tạm thời| FileServer[(FileServer tại máy Huy)]
        Khang -.->|Tự mở socket riêng kéo binary| FileServer
        Lam -.->|Tự mở socket riêng kéo binary| FileServer
    end
```

### Các ưu điểm vượt trội đã đạt được:
1. **Kênh chat không bao giờ bị nghẽn (Zero Chat Blocking):** File không bị nhồi vào socket chat, kênh chat chỉ truyền đúng 1 bản tin JSON thông báo metadata ($< 1\text{ KB}$).
2. **Tốc độ truyền tối đa phần cứng (Max Throughput):** Truyền trực tiếp dữ liệu nhị phân nguyên bản (Raw Binary) qua TCP socket riêng, không mã hóa Base64 (tiết kiệm $33\%$ băng thông).
3. **Mô hình Kéo (Pull) độc lập:** Khang và Lâm mở luồng nền tự kéo song song từ Huy. Một người mạng lag không làm chậm người khác. Host nhóm không phải tải về rồi upload lại.
4. **Toàn vẹn dữ liệu 100% (SHA-256 Integrity):** Người nhận ghi vào file tạm `.part`, tính mã băm song song, kiểm tra SHA-256 khớp $100\%$ mới đổi tên sang file chính thức trong thư mục `downloads/`.

---

## 2. Cấu trúc Module `file_transfer.py`

Huy đã xây dựng hoàn chỉnh và đóng gói toàn bộ logic mạng vào file [file_transfer.py](file:///c:/Study/LAN-CHAT-APPLICATION/file_transfer.py) mà **hoàn toàn không sửa đổi bất kỳ file nào của Khang** (`config.py`, `protocol.py`, `tcp_transport.py`, `group_chat.py` vẫn giữ nguyên 100%).

### Các thành phần chính trong `file_transfer.py`:

| Lớp / Hàm | Vai trò kỹ thuật |
| :--- | :--- |
| `FileMetadata` | `dataclass` chứa thông tin tệp: `transfer_id`, `file_name`, `file_size`, `sha256`, `sender_ip`, `sender_port`, `group_id`. |
| `calculate_file_sha256(path)` | Đọc file theo chunk $64\text{ KB}$ để tính size và SHA-256 mà không làm tràn bộ nhớ RAM khi file lớn hàng trăm MB. |
| `get_unique_filepath(dir, name)` | Tự động đổi tên `tailieu (1).pdf` nếu trong `downloads/` đã có file trùng tên, chống ghi đè mất file cũ. |
| `format_progress_bar(cur, total)` | Trả về thanh tiến độ đẹp mắt: `[==========> ] 50.0% (25.0 MB / 50.0 MB)`. |
| `FileServer` | Máy chủ đa luồng (Multi-client threading), lắng nghe trên cổng ephemeral (`port=0`), phục vụ nhiều người nhận kéo file cùng lúc. |
| `FileDownloader` | Client kéo raw binary stream, ghi file `.part`, kiểm tra SHA-256 và ném lỗi `FileIntegrityError` nếu dữ liệu hỏng. Có cả bản sync và async. |
| `FileTransferManager` | **Facade điều phối cấp cao** cung cấp giao diện đơn giản nhất để Khang và Lâm ghép nối vào ứng dụng. |

---

## 3. Hướng dẫn ghép nối (Dành cho Khang, Lâm & AI tiếp nhận)

Huy đã thiết kế `FileTransferManager` làm điểm chạm duy nhất (Facade Pattern), các bạn chỉ cần gọi theo mẫu sau:

### 3.1. Khởi tạo `FileTransferManager` trong `ChatApp` (hoặc Controller)

```python
from file_transfer import FileTransferManager

class ChatApp:
    def __init__(self, name, port, broadcast_ip):
        ...
        # Khởi tạo trình quản lý truyền file của Huy
        self.file_manager = FileTransferManager(
            self_peer_id=self.peer_id,
            self_ip="127.0.0.1",          # Hoặc lấy LAN IP thực tế từ UDP Discovery
            downloads_dir="downloads",
        )
```

### 3.2. Dành cho Lâm: Xử lý lệnh người dùng gửi file (`/sendfile`)

Khi người dùng gõ lệnh gửi file trong phòng chat 1–1 hoặc phòng chat nhóm:

```python
# Ví dụ khi người dùng gõ: /group sendfile "tailieu.pdf"
file_path = "tailieu.pdf"

# 1. Gọi Huy chuẩn bị bản tin thông báo (tự động tính SHA-256 và mở cổng FileServer tạm)
announcement_packet = app.file_manager.prepare_file_announcement(
    file_path=file_path,
    group_id=active_group_id,       # Hoặc None nếu là chat 1-1
    description="Tài liệu đồ án",
)

# 2. Gửi packet JSON này qua kênh Chat của Khang như tin nhắn bình thường
# (Packet này rất nhẹ, chỉ gồm metadata, không chứa nội dung file)
app.group_manager.send_group_chat(active_group_id, json.dumps(announcement_packet))
# Hoặc nếu là chat 1-1: app.send_chat(json.dumps(announcement_packet))

print(f"[FILE] Đang chia sẻ '{os.path.basename(file_path)}' cho cả nhóm...")
```

### 3.3. Dành cho Khang & Lâm: Xử lý khi nhận được tin nhắn thông báo tệp

Khi máy thành viên (Khang/Lâm) nhận được frame chat có `file_metadata`:

```python
# Trong hàm on_message hoặc on_group_chat:
if message.get("type") in ("GROUP_FILE_ANNOUNCE", "FILE_ANNOUNCE") or "file_metadata" in message:
    meta = message["file_metadata"]
    print(f"\n[FILE MỚI] {message['sender_id']} vừa gửi: {meta['file_name']} ({format_bytes(meta['file_size'])})")
    print(f"  Mã băm SHA-256: {meta['sha256'][:16]}...")
    print(f"  Đang tự động tải về thư mục 'downloads/' trong luồng nền...")

    # Callback cập nhật tiến độ cho Lâm hiển thị ra console
    def on_progress(current, total):
        bar = format_progress_bar(current, total)
        print(f"\r  Tiến độ: {bar}", end="", flush=True)

    # Callback khi tải xong thành công
    def on_complete(saved_path):
        print(f"\n[FILE] Đã tải xong '{meta['file_name']}' -> Lưu tại: {saved_path} (Toàn vẹn 100%)")

    # Callback khi có lỗi (mất mạng, hash sai)
    def on_error(exc):
        print(f"\n[FILE LỖI] Không thể tải '{meta['file_name']}': {exc}")

    # Kéo file bất đồng bộ trong nền (Không làm nghẽn giao diện hay dòng gõ lệnh chat)
    app.file_manager.fetch_file(
        file_metadata_dict=meta,
        on_progress=on_progress,
        on_complete=on_complete,
        on_error=on_error,
    )
```

---

## 4. Kết quả kiểm thử tự động (Test Suite)

Module đã đi kèm bộ kiểm thử toàn diện tại [tests/test_file_transfer.py](file:///c:/Study/LAN-CHAT-APPLICATION/tests/test_file_transfer.py) với **6/6 test cases đạt 100% Passed**:

1. `test_sha256_calculation_and_format`: Đảm bảo hàm băm stream khớp chính xác tuyệt đối với `hashlib`.
2. `test_unique_filepath_avoids_overwrite`: Đảm bảo cơ chế tự đổi tên `(1)`, `(2)` khi trùng tên file tải về.
3. `test_single_file_transfer_end_to_end`: Truyền file nhị phân lớn ($2\text{ MB}$) qua socket TCP, kiểm tra hash SHA-256 trước và sau khi nhận.
4. `test_multi_receiver_concurrent_pull`: **Mô phỏng Khang và Lâm cùng lúc kết nối kéo file từ Huy**, cả 2 file đều toàn vẹn và hoàn tất song song.
5. `test_corrupted_file_raises_integrity_error`: Giả lập dữ liệu bị sai lệch, hệ thống tự động phát hiện `FileIntegrityError` và dọn dẹp file rác `.part`.
6. `test_file_transfer_manager_facade`: Kiểm tra luồng cấp cao tạo announcement và kéo async qua `FileTransferManager`.

Đồng thời, toàn bộ các bài test cũ của nhóm:
* `test_group_chat.py`: **5/5 Passed**
* `test_private_chat.py`: **3/3 Passed**
* `test_chat_manager.py`: **5/5 Passed**
* `test_multi_peer_switching.py`: **2/2 Passed**

$\rightarrow$ **Tổng cộng 21/21 Unit Tests trong toàn dự án đều XANH (PASSED)!**

---

## 5. Trạng thái Git trước khi Push

Các file mới tạo của Huy:
* `file_transfer.py` (Core truyền file Hybrid On-Demand Pull)
* `tests/test_file_transfer.py` (Bộ test tự động 6 ca kiểm thử)
* `BAO_CAO_FILE_TRANSFER.md` (Báo cáo kiến trúc này)

Tất cả các file của Khang đều **hoàn toàn nguyên vẹn**. Huy có thể commit và push lên nhánh GitHub an toàn để Khang và Lâm kéo về ghép nối!
