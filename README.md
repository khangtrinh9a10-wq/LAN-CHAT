# LAN Chat Application

Ứng dụng chat và truyền tệp P2P trong mạng LAN, sử dụng **UDP Discovery**, **TCP Full-Duplex**, **Group Chat Full Mesh** và **File Transfer On-Demand Pull**. Hỗ trợ **giao diện đồ họa PySide6 (GUI)** và **giao diện dòng lệnh (CLI)**.

Mã nguồn được chia thành các module trong `lan_chat/` gồm `chat/`, `network/`, `transfer/`, `storage/` và `ui/`. Các file `app.py` và `gui.py` ở thư mục gốc dùng để khởi chạy; các bài kiểm thử tự động nằm trong `tests/`.

## Cấu trúc dự án

Cấu trúc dưới đây mô tả bản source nộp bài.

Mã nguồn được chia theo chức năng để dễ tìm và bảo trì. Hai tệp ở thư mục gốc dùng để khởi chạy; phần xử lý chính nằm trong `lan_chat/`.

```text
LAN-CHAT/
├── app.py                       # Khởi chạy giao diện dòng lệnh (CLI)
├── gui.py                       # Khởi chạy giao diện cửa sổ (GUI)
├── requirements.txt             # Các thư viện Python cần cài
├── README.md                    # Hướng dẫn cài đặt, chạy và kiểm thử
├── lan_chat/                    # Mã nguồn chính của ứng dụng
│   ├── app.py                   # ChatApp: điều phối chat, nhóm, tệp và CLI
│   ├── config.py                # Cổng mạng, thời gian chờ và giới hạn dữ liệu
│   ├── protocol.py              # Tạo, kiểm tra và đóng khung thông điệp
│   ├── network/                 # Tìm peer và quản lý kết nối mạng
│   │   ├── udp_discovery.py     # Phát/nhận HELLO để phát hiện peer
│   │   ├── peer_registry.py     # Lưu peer hiện diện và thông tin kết nối
│   │   ├── network_config.py    # Chọn card mạng và tính địa chỉ broadcast
│   │   └── tcp_transport.py     # TCP hai chiều, hàng đợi gửi và heartbeat
│   ├── chat/                    # Quản lý hội thoại và tương tác chat
│   │   ├── chat_manager.py      # Lịch sử riêng, unread và trạng thái tệp
│   │   ├── group_chat.py        # Nhóm Full Mesh và đồng bộ lịch sử nhóm
│   │   ├── private_history.py   # Đồng bộ lịch sử chat riêng qua TCP
│   │   └── chat_activity.py     # Tín hiệu đang soạn và xác nhận đã xem
│   ├── transfer/
│   │   └── file_transfer.py     # Chia sẻ, tải theo yêu cầu và tải tiếp tệp
│   ├── storage/                 # Dữ liệu lưu trên máy người dùng
│   │   ├── peer_profile.py      # Danh tính ổn định theo profile
│   │   └── history_store.py     # Lưu lịch sử chat riêng bằng SQLite
│   └── ui/                      # Giao diện PySide6
│       ├── gui.py               # Cửa sổ và các thành phần hiển thị
│       ├── gui_backend.py       # Chuyển tác vụ, trạng thái và sự kiện tới GUI
│       └── gui_theme.py         # Màu sắc, kiểu chữ, icon và định dạng
├── tests/                       # Kiểm thử tự động chức năng, mạng và GUI
└── downloads/                   # Tự tạo khi tải tệp, không cần có trong bản source
```

Cây trên trình bày các tệp và thư mục chính. Khi nộp, giữ các tệp `__init__.py` trong package và thư mục `tests/`, dù chúng được lược bớt trong cây cho gọn. Thư mục `downloads/` chứa dữ liệu tải về và được tạo khi cần; không cần đóng gói tệp tải thử hoặc tệp `.part`. Danh tính và cơ sở dữ liệu lịch sử theo profile nằm tại vùng dữ liệu người dùng, tách khỏi mã nguồn.


---

## 1. Install (Cài đặt)

Yêu cầu **Python 3.10+**. Mở PowerShell tại thư mục gốc dự án, nơi chứa `requirements.txt`, rồi chạy:

```powershell
# Tạo và kích hoạt môi trường ảo
python -m venv .venv
.\.venv\Scripts\Activate.ps1
# Cài PySide6 và prompt_toolkit
python -m pip install -r requirements.txt
```

Nếu dùng CMD, kích hoạt bằng `.\.venv\Scripts\activate.bat`.

Nếu PowerShell chặn chạy script kích hoạt, có thể dùng trực tiếp Python trong môi trường ảo:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe gui.py --name An --port 5001 --profile an
```

Các lệnh `python` bên dưới giả định môi trường ảo đã được kích hoạt. Nếu chưa kích hoạt, thay `python` bằng `.\.venv\Scripts\python.exe`.

### Mở tường lửa Windows (Nếu test giữa 2–3 máy tính thật trong LAN)

Ứng dụng nhận UDP HELLO qua cổng `9999`, nhận kết nối chat qua cổng `--port` và mở **cổng TCP động do hệ điều hành cấp** cho FileServer.

Trên mỗi máy, mở PowerShell bằng **Run as Administrator** tại thư mục gốc dự án sau khi đã tạo môi trường ảo. Lệnh dưới lấy đường dẫn tuyệt đối của đúng Python trong `.venv` rồi tạo rule cho mạng **Private**. Nếu chạy bằng Python khác, đặt `$pythonExe` thành đường dẫn tuyệt đối tới trình Python đó.

```powershell
$pythonExe = (Resolve-Path '.\.venv\Scripts\python.exe').Path
New-NetFirewallRule -DisplayName "LAN-CHAT Python UDP" -Direction Inbound -Action Allow -Program $pythonExe -Protocol UDP -LocalPort 9999 -Profile Private
New-NetFirewallRule -DisplayName "LAN-CHAT Python TCP" -Direction Inbound -Action Allow -Program $pythonExe -Protocol TCP -Profile Private
```

Rule TCP theo chương trình bao phủ cả cổng chat và cổng FileServer. Các máy cần truy cập được nhau trong LAN; cấu hình broadcast phải phù hợp với interface đang sử dụng.

---

## 2. Run (Khởi chạy nhanh)

### A. Chạy Giao diện Đồ họa (GUI)

```powershell
python gui.py --name An --port 5001 --profile an
```

### B. Chạy Giao diện Dòng lệnh (CLI)

```powershell
python app.py --name An --port 5001 --profile an
```

> **Các tham số khởi chạy**
>
> - `--name <tên>` là tên hiển thị, bắt buộc khi chạy.
> - `--port <số_cổng>` là cổng TCP chat, mặc định `5001`. Các instance trên cùng máy dùng cổng riêng.
> - `--profile <tên_profile>` chọn danh tính cục bộ, mặc định `default`. Mỗi instance chạy đồng thời trên cùng máy dùng profile riêng. Tên profile dài 1–48 ký tự, gồm chữ thường, số, dấu gạch ngang hoặc gạch dưới và bắt đầu bằng chữ hoặc số.
> - `--broadcast <IP|auto>` mặc định là `auto`, chọn interface và tính broadcast từ IPv4/subnet. Máy có nhiều card mạng hoặc VPN có thể chỉ định broadcast của card LAN cần dùng.
> - `--downloads-dir <path>` là tùy chọn của **GUI**, chọn thư mục lưu file tải về. GUI và CLI mặc định tải vào `downloads/` tương đối với thư mục đang chạy.
Dùng lại cùng profile để giữ `peer_id` và lịch sử chat riêng trong SQLite. Trên Windows, profile được lưu tại `%LOCALAPPDATA%\LAN-CHAT\profiles\<profile>`. Hai người có cùng tên hiển thị nhưng khác `peer_id` là hai peer độc lập.

Có thể khởi chạy bằng module với các tham số tương tự:

```powershell
python -m lan_chat.ui.gui --name An --port 5001 --profile an
python -m lan_chat.app --name Binh --port 5002 --profile binh
```

Hai ví dụ GUI và CLI là hai cách chạy thay thế cho cùng một peer. Khi chuyển cách chạy mà dùng lại cổng và profile, hãy thoát phiên cũ bằng `/quit` hoặc đóng cửa sổ GUI và chờ ứng dụng dừng. Mỗi instance chạy đồng thời trên cùng máy cần cổng TCP và profile riêng. Trên hai máy khác nhau, cổng TCP có thể trùng nhau.

### C. Chạy thử trên ít nhất hai máy trong LAN

1. Cài thư viện trên từng máy, kết nối cùng LAN/Wi-Fi và cấu hình firewall như phần 1.
2. Mở PowerShell tại thư mục dự án trên từng máy rồi chạy:

   ```powershell
   # Máy 1
   python gui.py --name An --port 5001 --profile an
   ```

   ```powershell
   # Máy 2
   python gui.py --name Binh --port 5002 --profile binh
   ```

3. Chờ nhận HELLO, chọn peer trên sidebar và thử nhắn tin hai chiều. Có thể thay `gui.py` bằng `app.py` trên từng máy để thử CLI, rồi dùng `/list` và `/chat <peer_id>`.
4. Chia sẻ một tệp, chủ động tải ở bên nhận, kiểm tra phần trăm tiến độ và tệp lưu trong `downloads/`. Trong lúc tải, tiếp tục nhắn tin để kiểm tra chat vẫn hoạt động. Có thể chọn tệp lớn hơn để dễ quan sát.
5. Đóng một peer, kiểm tra máy còn lại báo ngắt TCP và chuyển presence sang Offline khi HELLO hết hạn. Mở lại cùng profile, kiểm tra danh tính và lịch sử chat riêng được giữ.

Nếu không thấy peer, kiểm tra card LAN, broadcast, tường lửa và tính năng cách ly thiết bị trên Wi-Fi. Khi chỉ định `--broadcast`, dùng địa chỉ phù hợp với mạng của từng máy. Thử nhiều instance trên một máy hữu ích cho phát triển; demo cuối theo đề cần ít nhất hai máy tính.

---

## 3. Hướng dẫn Test Giao diện Dòng lệnh (CLI)

Mở **3 cửa sổ terminal** tại thư mục gốc dự án. Tạo một file mẫu để thử chia sẻ:

```powershell
"File kiem thu LAN Chat" | Out-File -Encoding utf8 sample.txt
```

Cú pháp CLI của phiên bản này dùng `/chat <peer_id>` để chọn peer và `/sendfile <path>` để chia sẻ tệp. Đây là cách sử dụng tương ứng với các thao tác `/chat <name|number>` và `/send <file>` được mô tả trong đề; khi thử chương trình, nhập theo cú pháp trong README.

Dùng `/help` để xem các lệnh; dùng `/quit` để thoát và giải phóng tài nguyên.

### Bước 1: Khởi động 3 Peer (An, Bình, Chi)

- **Terminal 1 (An)**

  ```powershell
  python app.py --name An --port 5001 --profile an
  ```

- **Terminal 2 (Bình)**

  ```powershell
  python app.py --name Binh --port 5002 --profile binh
  ```

- **Terminal 3 (Chi)**

  ```powershell
  python app.py --name Chi --port 5003 --profile chi
  ```

HELLO được phát định kỳ mỗi 3 giây. Khi nhận được HELLO, terminal hiển thị thông báo `[UDP] ... status: online`. Nếu chưa thấy nhau, kiểm tra broadcast, interface và quyền firewall.

### Bước 2: Test Discovery & Đổi trạng thái (`online` / `away`)

1. Tại Terminal 1, gõ `/list` để xem `peer_id`, tên, IP, cổng TCP và presence của Bình, Chi. Ghi lại ID của từng peer từ dòng khởi động `Đang chạy: ... ID ...` trên terminal tương ứng để dùng trong các bước tiếp theo.

2. Tại Terminal 2, gõ:

   ```text
   /status away
   ```

   Terminal 1 và 3 cập nhật trạng thái qua các đợt HELLO tiếp theo. Dùng `/status online` để trở lại Online.

3. Khi một peer ngừng phát HELLO quá 10 giây, presence chuyển Offline. Session TCP còn mở sẽ được kiểm tra riêng bằng heartbeat.

### Bước 3: Test Chat riêng 1–1, Chuyển phòng (`/back`), Unread & History

1. **Kết nối và nhắn tin hai chiều**

   Tại An, nhập `/chat <id_Binh>`. Tại Bình, nhập `/chat <id_An>` để chọn hội thoại với An. Gõ văn bản và nhấn Enter ở mỗi bên để kiểm tra gửi/nhận trên kết nối TCP Full-Duplex.

2. **Giữ kết nối nền và đếm unread**

   Tại An, chuyển sang Chi:

   ```text
   /back
   /chat <id_Chi>
   ```
