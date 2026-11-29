# LAN Chat

Ứng dụng chat P2P trên LAN bằng Python, UDP Discovery, TCP Full Duplex, nhóm Full Mesh và truyền file On-Demand Pull. Có giao diện CLI và PySide6.

## Cấu trúc thư mục

```text
LAN-CHAT/
├── app.py                     # Khởi chạy CLI
├── gui.py                     # Khởi chạy desktop
├── requirements.txt
├── lan_chat/
│   ├── app.py                 # ChatApp và điều phối CLI
│   ├── config.py              # Cấu hình dùng chung
│   ├── protocol.py            # Message, validator và TCP framing
│   ├── chat/
│   │   ├── chat_manager.py    # Hội thoại, unread, trạng thái tin
│   │   ├── chat_activity.py   # Typing và read receipt
│   │   ├── group_chat.py      # Phòng nhóm Full Mesh
│   │   └── private_history.py # Đồng bộ lịch sử riêng qua TCP
│   ├── network/
│   │   ├── tcp_transport.py   # Session, TX Queue, receiver, heartbeat
│   │   ├── udp_discovery.py   # UDP HELLO và presence
│   │   ├── peer_registry.py   # Peer đang hiện diện
│   │   └── network_config.py  # Chọn interface và broadcast
│   ├── transfer/
│   │   └── file_transfer.py   # FileServer, downloader, resume, SHA-256
│   ├── storage/
│   │   ├── history_store.py   # SQLite
│   │   └── peer_profile.py    # Danh tính và khóa profile
│   └── ui/
│       ├── gui.py            # Widget và cửa sổ PySide6
│       ├── gui_backend.py    # Cầu nối GUI và ChatApp
│       └── gui_theme.py      # Design tokens và stylesheet
├── tests/                    # Toàn bộ unit, integration và GUI test
├── examples/                 # Demo UDP và tích hợp socket
├── docs/
│   ├── reports/              # Báo cáo theo các mốc phát triển
│   ├── design/               # Tài liệu thiết kế
│   └── notes/                # Ghi chú học tập
└── downloads/                # Dữ liệu tải về, được Git bỏ qua
```

`lan_chat/storage/` chứa mã xử lý lưu trữ. Profile và SQLite của người dùng được lưu theo profile cục bộ, GUI cho phép chọn thư mục tải file bằng `--downloads-dir`.

## Khởi chạy

Chạy các lệnh dưới đây từ thư mục gốc dự án.

```powershell
python -m pip install -r requirements.txt

# Desktop
python gui.py --name Khang --port 5001 --profile khang

# CLI
python app.py --name Huy --port 5002 --profile huy
```

Có thể khởi chạy trực tiếp bằng module `python -m lan_chat.ui.gui` hoặc `python -m lan_chat.app`, kèm các tham số tương tự. Mỗi instance chạy đồng thời dùng một profile và cổng TCP riêng.

Ví dụ import khi viết mã trong dự án:

```python
from lan_chat.app import ChatApp
from lan_chat.transfer.file_transfer import FileTransferManager
from lan_chat.network.tcp_transport import ChatSession
```

## Kiểm thử và demo

```powershell
# Toàn bộ regression test
python -m unittest discover -v

# GUI offscreen
$env:QT_QPA_PLATFORM = "offscreen"
python -m unittest tests.test_gui_smoke -v

# Một nhóm test
python -m unittest tests.test_private_chat tests.test_group_chat -v

# Demo UDP, dùng hai terminal
python -m examples.udp_broadcast_demo listen
python -m examples.udp_broadcast_demo send --name Khang --tcp-port 5001

# Demo tích hợp tự động
python -m examples.integration_day2_demo --auto-test
```
