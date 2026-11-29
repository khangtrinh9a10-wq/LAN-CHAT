# Báo cáo thay đổi cơ chế nhận file

Ngày cập nhật 29/11/2026.

## 1. Kết quả

Chat riêng và chat nhóm chỉ nhận metadata khi có người chia sẻ file. Người nhận chủ động tải bằng CLI hoặc nút trên GUI.

- CLI dùng `/files` để xem các file nhận trong phiên và `/download <sender_id> <transfer_id>` để tải hoặc thử lại.
- GUI hiển thị file card ở trạng thái chờ tải. Người dùng nhấn **Tải xuống**, hoặc **Tải lại** khi tải lỗi.
- Thông báo chia sẻ tiếp tục được lưu vào lịch sử và tính unread theo cơ chế hiện có.

## 2. Thay đổi cấu trúc

| Thành phần | Trước thay đổi | Sau thay đổi |
| --- | --- | --- |
| ChatApp | Constructor có auto_download_files; _offer_file chọn tự tải hoặc thông báo | _offer_file lưu metadata rồi phát FILE_OFFER |
| Danh sách file nhận | GUI quản lý các file offer qua Event Queue | ChatApp bổ sung _file_offers để CLI tra cứu metadata theo cặp sender_id và transfer_id |
| CLI | Nhận thông báo rồi tự bắt đầu tải | /files liệt kê file, /download chủ động gọi API tải |
| GUI | MainWindow bật checkbox tự tải khi khởi động | File card chờ thao tác Tải xuống |
| Khởi tạo GUI backend | Truyền cấu hình auto_download_files | Khởi tạo ChatApp theo cơ chế tải thủ công dùng chung |
| Lượt tải | download_file gọi FileTransferManager.fetch_file | API tải, worker, callback tiến độ, resume và kiểm tra SHA-256 tiếp tục phục vụ thao tác tải do người dùng yêu cầu |

Đã loại bỏ tham số `auto_download_files`, thuộc tính tương ứng, setter `set_auto_download_files()`, checkbox và handler tự tải. Các điểm gọi và test trong project đã được cập nhật.

### Luồng mới

```mermaid
flowchart TD
    A["Nhận FILE_ANNOUNCE hoặc GROUP_FILE_ANNOUNCE"] --> B["Lưu lịch sử và cập nhật unread"]
    B --> C["_offer_file lưu metadata theo sender_id và transfer_id"]
    C --> D["FILE_OFFER qua Event Queue"]
    D --> E["CLI thông báo lệnh tải"]
    D --> F["GUI hiển thị file card chờ tải"]
    E --> G["Người dùng nhập /files và /download"]
    F --> H["Người dùng nhấn Tải xuống"]
    G --> I["download_offered_file tra metadata"]
    I --> J["download_file"]
    H --> J
    J --> K["FileTransferManager.fetch_file trên worker"]
    K --> L["TCP PULL riêng tới FileServer"]
    L --> M["Tiến độ và kiểm tra SHA-256"]
    M --> N["Hoàn tất hoặc báo lỗi qua Event Queue"]
    N --> O["Thử lại khi người dùng yêu cầu"]
```

Metadata vẫn được truyền qua TCP chat riêng hoặc các link nhóm Full Mesh. Kết nối kéo bytes được mở khi người dùng yêu cầu tải. Kiến trúc sử dụng Hybrid Metadata Control / On-Demand Pull.

## 3. API và đồng bộ thread

| Hàm hoặc dữ liệu | Trách nhiệm |
| --- | --- |
| _file_offers | Giữ metadata, nguồn chia sẻ và unread tại thời điểm nhận trong RAM |
| _offer_file(metadata, source, unread) | Đăng ký file offer và gửi thông báo chờ tải |
| get_file_offers() | Trả bản sao danh sách và metadata để bên gọi có thể đọc an toàn |
| download_offered_file(sender_id, transfer_id) | Tra đúng file đã nhận, báo lỗi nếu không tồn tại, cho phép tải lại sau lỗi |
| download_file(...) | Khởi động lượt tải bất đồng bộ và phát các sự kiện tiến độ, hoàn tất hoặc lỗi |

`_connections_lock` bảo vệ việc đăng ký, tra cứu, sao chép và dọn danh sách offer. Khóa gồm cả người gửi và ID file, nên hai người gửi có cùng transfer_id vẫn có hai bản ghi riêng.

Cơ chế `ChatManager.begin_file_download()` kiểm tra trạng thái dưới lock để chặn nhiều lượt tải đồng thời của cùng một file. Khi dừng ứng dụng, danh sách offer được dọn cùng quá trình giải phóng tài nguyên.

Các sự kiện sử dụng gồm FILE_OFFER, FILE_RECEIVED, FILE_PROGRESS, FILE_COMPLETE và FILE_ERROR. FILE_RECEIVED được phát khi bắt đầu tải sau yêu cầu người dùng. GUI tiếp tục đưa thao tác qua worker của GuiBackend, rồi cập nhật widget từ Event Queue trên Qt thread.

## 4. File đã chỉnh sửa

| File | Nội dung |
| --- | --- |
| app.py | Bỏ tự tải, lưu danh sách offer, bổ sung API tra cứu và lệnh CLI, cập nhật trợ giúp, dọn offer khi dừng |
| gui.py | Bỏ checkbox và handler tự tải, cập nhật hướng dẫn tải file |
| gui_backend.py | Cập nhật constructor ChatApp |
| tests/test_file_chat_integration.py | Kiểm thử tải thủ công, CLI, chống trùng giữa các thread và điều chỉnh các kịch bản truyền file |
| tests/test_gui_smoke.py | Kiểm tra private/group file chờ tải và hoàn tất sau thao tác người dùng |
| tests/test_ux_features.py | Bổ sung bước yêu cầu tải cho kịch bản lỗi mạng và resume |
| test_group_chat.py | Cập nhật test theo API mới |
| BAO_CAO_TAI_FILE_THU_CONG.md | Báo cáo thay đổi |

## 5. Kết quả kiểm thử

**93/93 test thành công**, gồm 78 test trong tests và 15 test ở thư mục gốc. Bộ kiểm thử chạy bằng Python 3.10, GUI dùng Qt offscreen và các peer kết nối TCP localhost.

Các tình huống đã kiểm tra gồm nhận file riêng/nhóm chỉ phát offer và chưa có downloader hoặc file trên đĩa, tải sau khi đổi hội thoại, sao chép metadata an toàn, ID không tồn tại, lệnh CLI sai cú pháp, chống trùng metadata và yêu cầu tải đồng thời từ 10 thread, tải lại sau lỗi, resume, SHA-256, hai lượt tải trong lúc chat, đóng ứng dụng khi đang tải, GUI ba peer, reconnect và lịch sử.

Các lệnh kiểm thử tương đương:

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
python -m unittest discover -s tests -v
python -m unittest tests.test_private_chat tests.test_group_chat -v
```

## 6. Giới hạn

Danh sách metadata chờ tải nằm trong RAM của phiên chạy. Sau khi khởi động lại, bản ghi lịch sử có thể còn nhưng danh sách offer dùng để tải cần được nhận lại từ phía chia sẻ. Khả năng tải phụ thuộc FileServer của nguồn còn hoạt động và lượt chia sẻ còn hợp lệ.

Kiểm thử mạng thực hiện trên localhost. Chưa kiểm thử thay đổi này trên nhiều máy LAN vật lý.
