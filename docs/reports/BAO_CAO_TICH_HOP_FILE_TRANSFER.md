# Báo cáo tích hợp truyền file LAN Chat

Ngày 24/11/2026.

Chat riêng và chat nhóm đã hỗ trợ chia sẻ file. Kênh chat gửi một frame metadata riêng. Máy nhận dùng socket TCP khác để tự tải dữ liệu nhị phân từ máy chia sẻ, lưu vào `downloads/` và kiểm tra SHA-256 trước khi hoàn tất. Với file nhóm, host chuyển tiếp announcement và mỗi máy nhận tải trực tiếp từ người chia sẻ.

| File | Nội dung thay đổi |
| --- | --- |
| `protocol.py` | Builder và validator cho `FILE_ANNOUNCE`, `GROUP_FILE_ANNOUNCE`. Kiểm tra phạm vi, người gửi, tên file, địa chỉ IPv4, cổng, kích thước và SHA-256. |
| `tcp_transport.py` | Định tuyến file riêng trên socket chat riêng và kiểm tra người gửi khớp session. |
| `group_chat.py` | Định tuyến, lưu lịch sử và chuyển tiếp announcement nhóm. Host kiểm tra người gửi theo link và dùng IP quan sát từ kết nối TCP. |
| `file_transfer.py` | Dùng builder chung, đồng bộ khởi tạo server và theo dõi download. Đóng socket tải khi hủy. File tạm riêng cho mỗi lượt và tránh ghi đè khi tải song song. |
| `app.py` | Băm file và chia sẻ ở luồng nền. Tải tự động bằng `FileTransferManager`, hiển thị tiến độ, kết quả và lỗi qua Event Queue. Đóng manager khi thoát. |
| `chat_manager.py` | Lưu file trong lịch sử riêng, tính unread và cung cấp trạng thái file để hiển thị trong cả hai loại lịch sử. |
| `requirements.txt` | Thêm `prompt_toolkit` để thông báo nền xuất hiện phía trên prompt và giữ văn bản đang gõ. [Tài liệu prompt_toolkit](https://python-prompt-toolkit.readthedocs.io/en/stable/pages/reference.html#patch-stdout) |
| `tests/test_file_chat_integration.py` | Kiểm thử giao thức, CLI, tích hợp ba peer, lỗi TCP, chống tải lặp và dọn dẹp khi thoát. |

## Cách dùng

Cài phụ thuộc bằng `python -m pip install -r requirements.txt`, rồi chạy `app.py` như trước. Tất cả peer trong demo cần chạy bản mới.

| Lệnh | Điều kiện |
| --- | --- |
| `/sendfile "C:\Tài liệu\bao cao.pdf"` | Mở chat riêng bằng `/chat <peer_id>`. |
| `/group sendfile "C:\Tài liệu\bao cao.pdf"` | Mở nhóm bằng `/group open` hoặc vừa tạo nhóm. |

Máy nhận hiện thông báo chia sẻ, tiến độ và đường dẫn lưu hoặc lỗi. `/history` và `/group history` hiển thị trạng thái file cùng lịch sử cục bộ. Trạng thái “Đã chia sẻ” ghi nhận việc gửi announcement. Máy nhận báo “Đã tải” sau khi kiểm tra file.

## Kiểm thử và giới hạn

```text
python -B -m unittest -q tests.test_private_chat tests.test_group_chat
python -B -m unittest discover -s tests -p "test_*.py" -q
```

**30/30 unittest đạt**, gồm 21 bài cũ và 9 bài mới. Test TCP thật trên localhost xác nhận ba peer vẫn gửi nhận tin riêng và tin nhóm trong lúc hai lượt tải chạy đồng thời. Các test còn kiểm tra hai file trùng tên, frame sai phạm vi, lỗi gửi TCP, file không còn chia sẻ, dọn file tạm khi thoát và giữ dòng đang nhập khi thông báo tiến độ xuất hiện.

`python -B -m lan_chat.chat.chat_manager` và `python -B -m examples.integration_day2_demo --auto-test` cũng chạy thành công.

Cần chạy thử trên nhiều máy LAN. Máy nhận phải kết nối được đến cổng TCP tải file do hệ điều hành cấp trên máy gửi. Máy gửi cần tiếp tục chạy đến khi tải xong. Phiên bản này chưa có tiếp tục tải dở, xác nhận tải xong trả về người gửi hoặc lưu lịch sử sau khi thoát.
