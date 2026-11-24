"""Các thông số cấu hình mạng dùng chung cho ứng dụng LAN-CHAT.

Đây là các giá trị mặc định. Mỗi peer có thể chọn TCP port riêng khi chạy.
Không gán cứng địa chỉ IP của các peer khác trong file cấu hình.
"""

# Cổng UDP dùng chung để các peer phát hiện nhau trong mạng LAN.
UDP_PORT = 9999

# Cổng TCP mặc định; có thể thay đổi khi khởi chạy từng peer.
DEFAULT_TCP_PORT = 5001

# Địa chỉ IPv4 cục bộ để TCP Server lắng nghe trên mọi card mạng.
# Các peer khác vẫn phải kết nối bằng IP LAN thực tế của máy này.
TCP_BIND_IP = "0.0.0.0"

# Tự tính broadcast từ IPv4/subnet card LAN khi khởi động discovery.
# Có thể thay bằng IPv4 cụ thể hoặc truyền --broadcast khi chạy.
BROADCAST_IP = "auto"

# Chu kỳ gửi thông báo HELLO và thời gian chờ peer, tính bằng giây.
DISCOVERY_INTERVAL = 3
PEER_TIMEOUT = 10

# Số byte nhận tối đa trong một lần đọc socket.
BUFFER_SIZE = 4096

# Giới hạn phần JSON của một TCP frame (1 MiB), không phải giới hạn file gửi.
MAX_FRAME_SIZE = 1024 * 1024
