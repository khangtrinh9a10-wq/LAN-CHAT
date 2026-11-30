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

   Bình gửi hai tin cho An. An nhận thông báo có tin chưa đọc từ Bình; `/list` hiển thị số unread. Chọn lại `/chat <id_Binh>` để xem lịch sử và đánh dấu hội thoại đã đọc.

   Có thể chuyển trực tiếp bằng `/chat <peer_id>`; các session khác tiếp tục hoạt động nền.

3. **Xem lịch sử, đóng session và kết nối lại**

   Dùng `/history` hoặc `/history <peer_id>` để xem lịch sử riêng. `/leave` đóng session hiện tại, `/leave <peer_id>` đóng session được chỉ định. Dùng `/chat <peer_id>` để kết nối lại.

   Chat riêng lưu vào SQLite theo profile. Khi mở lại ứng dụng bằng cùng profile, lịch sử cục bộ được khôi phục; sau khi bắt tay TCP, các peer hỗ trợ tính năng sẽ đồng bộ thêm lịch sử và loại bản trùng.

### Bước 4: Test Truyền File 1–1 (`/sendfile`)

1. Mở chat riêng giữa An và Bình.

2. Tại An, chia sẻ file:

   ```text
   /sendfile sample.txt
   ```

   Đường dẫn có khoảng trắng có thể đặt trong ngoặc kép, ví dụ `/sendfile "C:\My Files\report.pdf"`.

3. Bình nhận thông báo chia sẻ metadata. Để tải, dùng:

   ```text
   /files
   /download <sender_id> <transfer_id>
   ```

   Thông báo nhận file và kết quả `/files` cung cấp lệnh tải với ID cụ thể. Người nhận chủ động bắt đầu lượt tải.

4. Bình quan sát tiến độ, kết quả kiểm tra SHA-256 và đường dẫn file đã lưu. File trùng tên được cấp tên khác để tránh ghi đè.

5. Nếu tải lỗi, dùng lại lệnh `/download` của file đó để thử lại. Downloader hỗ trợ resume từ phần `.part` còn hợp lệ. Nguồn chia sẻ cần còn hoạt động và còn đăng ký file.

Kiểm tra SHA-256 và thông báo tải hoàn tất được thực hiện ở bên nhận. GUI phía gửi hiển thị riêng tiến độ gửi bytes qua TCP.

### Bước 5: Test Group Chat & Truyền File Nhóm (`/group`)

1. **Tạo nhóm**

   Tại An, nhập:

   ```text
   /group create "Nhom Do An" <id_Binh> <id_Chi>
   ```

   CLI tự chấp nhận lời mời nhóm. Các thành viên thiết lập link TCP trực tiếp theo Full Mesh.

2. **Xem danh sách và mở nhóm**

   Tại Bình và Chi:

   ```text
   /group list
   /group open "Nhom Do An"
   ```

3. **Nhắn tin và chia sẻ file**

   Gửi văn bản ở mỗi terminal để kiểm tra hai thành viên còn lại nhận được. Chia sẻ file bằng:

   ```text
   /group sendfile sample.txt
   ```

   Metadata được gửi qua các link nhóm. Mỗi người nhận dùng `/files` và `/download <sender_id> <transfer_id>` để kéo bytes trực tiếp từ FileServer của người chia sẻ. Có thể tiếp tục chat trong lúc tải.

4. **Quản lý nhóm**

   | Lệnh | Chức năng |
   | --- | --- |
   | `/group members [group_id\|tên]` | Xem thành viên |
   | `/group history [group_id\|tên]` | Xem lịch sử tin nhắn và thông báo file |
   | `/group invite "Nhom Do An" <peer_id> [...]` | Mời thêm peer |
   | `/group back` | Rời màn hình nhóm và giữ các link nền |
   | `/group leave [group_id\|tên]` | Rời nhóm |
   | `/group close "Nhom Do An"` | Người tạo đóng nhóm cho các thành viên |

5. **Vào lại nhóm và người tạo rời nhóm**

   Cho một thành viên rời rồi mời lại. Kiểm tra lịch sử được đồng bộ, tin cũ được loại trùng và không tăng unread. File có metadata trong lịch sử sẽ có thể được chọn tải thủ công. Bản ghi cũ thiếu metadata cần được người gửi chia sẻ lại.

   Cho người tạo dùng `/group leave`, rồi thử chat giữa hai thành viên còn lại. Các link Full Mesh còn hoạt động tiếp tục truyền tin. Việc tải file phụ thuộc peer đang giữ và phục vụ file đó.

Lịch sử nhóm nằm trong RAM và archive của phiên chạy, được đồng bộ từ các thành viên còn bản sao.

---

## 4. Hướng dẫn Test Giao diện Đồ họa (GUI)

Trước khi dùng lại cổng/profile trong các ví dụ này, thoát các instance CLI đã mở ở phần 3. Sau đó mở ba terminal và chạy GUI với cổng TCP, profile và thư mục tải riêng:

```powershell
# Terminal 1
python gui.py --name An --port 5001 --profile an --downloads-dir downloads/an

# Terminal 2
python gui.py --name Binh --port 5002 --profile binh --downloads-dir downloads/binh

# Terminal 3
python gui.py --name Chi --port 5003 --profile chi --downloads-dir downloads/chi
```

### Các kịch bản kiểm tra trên cửa sổ GUI:

1. **Discovery, presence và danh sách hội thoại**

   Kiểm tra sidebar hiển thị peer, avatar, Online/Away/Offline, preview, thời gian và unread. Rê chuột vào peer để xem ID, IP và cổng TCP.

   Đổi Online/Away ở cuối thanh navigation. Dùng ô tìm kiếm hoặc bộ lọc **Tất cả / Chưa đọc / Nhóm** để kiểm tra danh sách. Tổng unread xuất hiện cạnh tiêu đề **Hội thoại** khi có tin chưa đọc.

2. **Chat riêng, nhiều session và draft**

   Chọn Bình trên cửa sổ An để mở TCP. Chi cũng có thể mở chat riêng với An trong lúc session An–Bình đang hoạt động. Header hiển thị presence và trạng thái TCP.

   Nhấn Enter để gửi hoặc bấm nút tròn tím có icon máy bay giấy. Shift+Enter xuống dòng. Kiểm tra bubble, timestamp, trạng thái gửi, typing indicator và xác nhận đã xem khi bên nhận đang xem tin trong cửa sổ hoạt động.

   Chuyển sang peer khác khi đang gõ để kiểm tra draft được giữ. Tin đến từ hội thoại nền cập nhật preview và unread.

   Nút mũi tên **Về sảnh** nằm ở đầu header hội thoại. **Ngắt TCP** đóng session riêng; **Kết nối lại** mở session mới khi peer hiện diện.

3. **Nhóm, lời mời và lịch sử**

   Nhấn **+ Nhóm**, nhập tên và chọn peer. Mặc định GUI tự nhận lời mời. Để kiểm tra duyệt thủ công, mở **Lời mời nhóm** ở thanh navigation và bỏ chọn **Tự động nhận lời mời nhóm** trước khi gửi lời mời.

   Chọn nhóm để chat. Xem thành viên và thao tác mời/rời/đóng nhóm qua panel thông tin hoặc menu **Nhóm** trên header. Người tạo có quyền đóng phòng.

   Mời peer sau khi nhóm đã có tin và file. Kiểm tra lịch sử cùng nút tải file được khôi phục âm thầm. Cho một thành viên rời rồi vào lại để kiểm tra lịch sử không trùng.

4. **Đính kèm, tải file thủ công và retry**

   Nhấn icon kẹp giấy cạnh ô nhập hoặc kéo thả file vào hội thoại. File card hiển thị tên, dung lượng và trạng thái chờ tải ở bên nhận.

   Nhấn **Tải xuống** để bắt đầu tải. Theo dõi progress; khi hoàn tất và SHA-256 hợp lệ, nút đổi thành **Mở thư mục**. Nếu có lỗi, dùng **Tải lại** để thử resume. Ảnh được xem trước khi có file cục bộ hợp lệ.

   Mục **Tệp** trên thanh navigation hiển thị danh sách chia sẻ và các lượt truyền trong phiên chạy. Có thể chat và chuyển phòng trong lúc tải.

5. **Thông tin hội thoại, thông báo và resize**

   Nhấn icon thông tin ở header để xem endpoint/session của peer, thành viên nhóm và các file được chia sẻ. Khi cửa sổ hẹp, thông tin mở trong dialog riêng.

   Kiểm tra toast, banner lỗi và mục **Thông báo** khi có kết nối, lời mời hoặc lỗi tải. Thu/phóng cửa sổ để kiểm tra bubble, composer nhiều dòng và các nút vẫn sử dụng được.

---

## 5. Automated Tests (Chạy bộ Unit & Integration Test tự động)

Chạy từ thư mục gốc dự án. Test bao phủ Discovery, nhiều session, Full Mesh, history/unread, SQLite, đồng bộ lịch sử, truyền file thủ công, retry/resume, SHA-256, TCP Error Handling và GUI.

```powershell
# Toàn bộ regression test
python -m unittest discover -v

# Chat riêng và chat nhóm
python -m unittest tests.test_private_chat tests.test_group_chat -v

# File Transfer và tích hợp chat
python -m unittest tests.test_file_transfer tests.test_file_chat_integration tests.test_ux_features -v

# GUI smoke test dùng Qt offscreen
$env:QT_QPA_PLATFORM = "offscreen"
python -m unittest tests.test_gui_smoke -v
```

Nếu có bài test báo `skipped`, đọc lý do và kiểm tra các thư viện trong `requirements.txt` đã được cài vào đúng Python đang chạy. Test mô phỏng hoặc TCP localhost không thay thế bước demo trên hai máy thật ở phần 2.C.
