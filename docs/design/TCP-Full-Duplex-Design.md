| File | Giữ lại | Thêm hoặc thay đổi |
| --- | --- | --- |
| `config.py`, `peer_registry.py`, `udp_discovery.py` | Cấu hình, phát hiện peer, heartbeat và danh sách peer | Không cần đổi cho chat hai chiều. |
| `protocol.py` | `send_frame()`, `recv_exact()`, `recv_frame()` và định dạng **4 byte độ dài + JSON** | Thêm cách tạo/kiểm tra `CHAT_OPEN`, `CHAT_ACCEPT`; bộ kiểm tra tin nhận không thể chỉ chấp nhận `CHAT` như hiện nay. |
| `tcp_transport.py` | `create_tcp_listener()`, `connect_to_peer()`, `send_message()`, `close_connection()` | Điều chỉnh luồng nhận để chuyển cả **socket/session** cùng message cho ứng dụng. Kết nối đến cần đọc `CHAT_OPEN` trước khi bắt đầu receiver thread thông thường. |
| `app.py` | Giao diện `/list`, `/chat`, `/leave`, `/status`, phần khởi động listener | Thay `_active` và `_active_peer` bằng `active_session` chứa **peer ID + socket**. Khi B `accept()` kết nối từ A, B cũng tạo session để có thể gửi trả lời trên socket đó. |