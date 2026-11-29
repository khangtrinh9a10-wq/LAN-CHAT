# Báo cáo Day 2 đồ án LAN Chat

Ngày tổng hợp: 24/11/2026.

Mốc đối chiếu: `BAO_CAO_DAY1.md`. Day 2 là mốc tổng hợp các chức năng bổ sung sau báo cáo Day 1, gồm quản lý hội thoại riêng, lịch sử, tin chưa đọc, hàng đợi gửi tin và phòng chat nhóm. Một số nội dung đã mở rộng sang các hạng mục dự kiến cho ngày 3 và ngày 5 trong kế hoạch sáu ngày.

## 1. Kết quả so với Day 1

Day 1 đã có UDP discovery kiêm heartbeat, Peer Registry, TCP listener, bắt tay ứng dụng `CHAT_OPEN`/`CHAT_ACCEPT`, chat riêng hai chiều trên cùng kết nối TCP, receiver thread và framing bằng header 4 byte. Các thành phần này là nền tảng của Day 2.

| Hạng mục | Trong báo cáo Day 1 | Phiên bản hiện tại |
| --- | --- | --- |
| Chat riêng TCP full duplex | Hai bên gửi và nhận trên cùng kết nối. | Tiếp tục sử dụng `ChatSession`; bổ sung lớp quản lý hội thoại và hàng đợi gửi. |
| Quản lý phiên | Tập trung vào một phòng hoạt động. | Lưu nhiều session theo `peer_id`, chuyển phòng và tái sử dụng kết nối đang sống. |
| Về sảnh | Chủ yếu dùng `/leave` để kết thúc chat. | Thêm `/back` để rời màn hình hội thoại và giữ kết nối chạy nền. |
| History chat riêng | Chưa triển khai. | Lưu tin gửi, tin nhận và thông báo hệ thống theo hội thoại; xem bằng `/history`. |
| Unread chat riêng | Chưa triển khai. | Đếm tin đến từ hội thoại đang chạy nền; hiển thị thông báo và nhãn `[Mới: N]` trong `/list`. |
| Trạng thái tin nhắn | CHAT cơ bản có người gửi và nội dung. | Tin do `ChatManager` tạo có thêm `msg_id`, `sender_name`, `timestamp`; lịch sử phân biệt tin của mình, tin nhận và thông báo hệ thống. |
| Hàng đợi gửi | Luồng ứng dụng gọi gửi qua session. | `SessionSender` có TX Queue và worker gửi riêng cho mỗi session chat riêng. |
| Event Queue | Chưa có lớp quản lý sự kiện hội thoại. | `ChatManager` phát sự kiện mở phòng, tin mới, unread và ngắt kết nối qua queue. |
| Chat nhóm | Chưa có trong Day 1. | Có phòng nhóm với host chuyển tiếp, mời peer, đồng bộ thành viên, nhắn nhóm, rời và đóng phòng. |
| History và unread nhóm | Chưa có. | Có lịch sử theo phòng, bộ đếm chưa đọc theo nhóm và bản lưu lịch sử khi rời hoặc đóng phòng. |
| Chọn nhóm | Chưa có. | Các lệnh nhóm nhận ID hoặc tên duy nhất, không phân biệt chữ hoa và chữ thường. |
| Kiểm thử | Tập trung vào discovery, framing và chat riêng. | Bổ sung kiểm thử `ChatManager`, chuyển peer, chat nhóm, history và unread. |

Khả năng giữ nhiều session đã có, nhưng việc nhận một kết nối riêng mới vẫn có điều kiện `busy`: khi `_active_session` đang được giữ, một lời mở chat riêng khác có thể bị từ chối. Vì vậy, chức năng multi-peer hiện hỗ trợ các phiên đã thiết lập chạy nền và chuyển qua lại; phần nhận kết nối mới chưa hoàn toàn độc lập với trạng thái đang chat.

## 2. Quản lý hội thoại riêng

### 2.1. Tách kết nối TCP khỏi màn hình hội thoại

Ứng dụng lưu các kết nối trong `_sessions: dict[str, ChatSession]` và các bộ gửi trong `_senders: dict[str, SessionSender]`. Một session còn sống có thể tiếp tục nhận tin dù người dùng đang xem hội thoại khác. `ChatManager` giữ ID hội thoại đang hiển thị, lịch sử và số tin chưa đọc.

Khi chạy `/chat <peer_id>`, ứng dụng tra registry và tìm session còn sống với peer đó. Nếu có, ứng dụng dùng lại socket. Nếu chưa có, ứng dụng mở TCP và thực hiện bắt tay ứng dụng trước khi tạo session. Chuyển sang peer khác đưa phiên cũ vào nền, thay vì đóng ngay socket của phiên cũ.

`/back` xóa lựa chọn hội thoại hiện tại và giữ TCP hoạt động. `/leave [peer_id]` gửi `CHAT_CLOSE`, đóng phiên đang chọn hoặc phiên được chỉ định. Lịch sử chat riêng vẫn nằm trong `ChatManager` sau khi phiên bị đóng.

Ví dụ, An mở chat với Bình rồi chạy `/back` và mở chat với Chi. Bình gửi thêm tin thì receiver của phiên An–Bình vẫn nhận được; tin được lưu vào lịch sử của Bình và tăng unread. Khi An chọn lại Bình, ứng dụng dùng lại kết nối nếu còn sống và đặt unread của hội thoại Bình về 0.

### 2.2. History và unread của chat riêng

`ChatManager.prepare_outgoing_message()` tạo tin gửi, gán ID và thời gian, rồi lưu bản ghi vào lịch sử. `on_message_received()` kiểm tra tin nhận, xác định hội thoại, chống trùng `msg_id` và cập nhật lịch sử cùng unread dưới `RLock`.

| Trường hợp | Cách xử lý |
| --- | --- |
| Tin đến thuộc hội thoại đang mở | Lưu lịch sử, giữ unread bằng 0 và hiển thị nội dung. |
| Tin đến thuộc hội thoại chạy nền | Lưu lịch sử, tăng unread và in `(Chưa đọc: N)`. |
| Mở hội thoại | Đặt unread về 0; việc mở lại session ở nền hiển thị lịch sử đã có. |
| Xem `/history [peer_id]` | Đọc bản sao lịch sử, không tự chuyển phòng và không đặt unread về 0. |
| Gửi tin của chính mình | Lưu vào lịch sử với dấu hiệu `is_me` và `is_self`; không tăng unread nhận vào. |
| Peer ngắt kết nối hoặc bị báo offline | Lưu thông báo hệ thống qua `on_peer_disconnected()`. |

Lịch sử là dữ liệu trong RAM, chưa được ghi vào tệp hoặc cơ sở dữ liệu. Bộ nhớ chống trùng của `ChatManager` giữ tối đa 1.000 ID gần nhất; nó không phải cơ chế xác nhận bên kia đã đọc tin. Trong CLI hiện tại, callback vẫn có thể in thông báo khi nhận lại tin trùng, dù `ChatManager` đã bỏ qua bản ghi và không tăng unread.

### 2.3. TX Queue và luồng gửi riêng

Luồng gửi chat riêng hiện thực hiện theo thứ tự:

```mermaid
flowchart TD
    A[Người dùng nhập tin] --> B[ChatManager tạo CHAT và lưu history]
    B --> C[Đưa message vào TX Queue của session]
    C --> D[Worker SessionSender lấy message]
    D --> E[ChatSession.send dùng send_lock]
    E --> F[Đóng frame và gửi bytes qua TCP]
    F --> G[Receiver bên kia đọc đủ frame]
    G --> H[ChatManager lưu tin và cập nhật unread]
    H --> I[CLI hiển thị nội dung hoặc thông báo]
```

Việc chờ gửi bytes trên đường gửi thông thường được chuyển sang worker, giúp luồng nhập lệnh không phải trực tiếp chờ `sendall()`. `send_lock` bảo vệ một frame trọn vẹn khi nhiều thao tác cùng cần gửi qua session.

Tin được lưu cục bộ trước khi worker gửi xong. Bản ghi trong history hoặc việc đưa tin vào TX Queue chưa chứng minh peer đích đã nhận tin; phiên bản hiện tại chưa có xác nhận giao tin ở tầng ứng dụng.

### 2.4. Hàng đợi sự kiện giao diện

`ChatManager` phát các sự kiện `CONVERSATION_OPENED`, `NEW_MESSAGE`, `UNREAD_UPDATED`, `SYSTEM_NOTICE` và `PEER_DISCONNECTED`. Queue cho phép lớp quản lý hội thoại cung cấp thay đổi trạng thái cho giao diện.

Trong `app.py`, queue đã được tạo và truyền vào `ChatManager`, nhưng CLI vẫn hiển thị trực tiếp qua callback và `_print()`, chưa có vòng lặp tiêu thụ toàn bộ sự kiện queue. Script `integration_day2_demo.py` có luồng đọc queue riêng để minh họa cách tích hợp này. Do đó, Event Queue đã có ở tầng quản lý trạng thái, còn việc dùng queue làm luồng hiển thị thống nhất của ứng dụng chính cần hoàn thiện.

## 3. Phòng chat nhiều người

### 3.1. Kiến trúc host chuyển tiếp

Peer tạo nhóm trở thành host của phòng. Mỗi thành viên nối tới host bằng một TCP socket dành riêng cho nhóm. Host chuyển tiếp tin đến các thành viên còn lại; các thành viên không cần mở TCP trực tiếp với nhau. Host là một peer trong ứng dụng, không phải máy chủ trung tâm cố định của toàn bộ hệ thống.

```mermaid
flowchart TD
    A[An tạo nhóm Socket và làm host] --> B[TCP riêng cho nhóm với Bình]
    A --> C[TCP riêng cho nhóm với Chi]
    B --> D[Bình gửi GROUP_CHAT tới An]
    D --> E[An kiểm tra người gửi và msg_id]
    E --> F[An lưu tin và chuyển tiếp tới Chi]
    F --> G[Chi lưu history và cập nhật unread]
    A --> H[Chat riêng dùng các socket độc lập]
```

`GroupChatManager` quản lý các `GroupRoom`. Mỗi phòng có `group_id`, tên, `host_id`, danh sách thành viên, các `GroupLink`, lịch sử và tập `seen_ids`. Socket chat nhóm không thay thế session chat riêng.

### 3.2. Tạo phòng và tham gia

1. Host chạy `/group create "Socket" <id-Bình> <id-Chi>`. Lệnh yêu cầu ít nhất hai peer khác nhau ngoài host, lấy thông tin từ registry.
2. Host tạo `group_id` và dùng các worker mời peer song song.
3. Sau khi mở TCP, host gửi frame đầu `GROUP_INVITE` có ID nhóm, tên nhóm và ID host.
4. Peer nhận tự động chấp nhận lời mời hợp lệ bằng `GROUP_JOIN`, hoặc trả `GROUP_DECLINE` khi không thể nhận.
5. Mỗi kết nối đã tham gia được giao cho một receiver thread. Host phát `GROUP_MEMBERS` để đồng bộ thành viên.
6. Người nhận dùng `/group open <ID hoặc tên>` để mở màn hình nhóm. Việc tham gia qua lời mời và việc mở màn hình là hai trạng thái riêng.

Nếu một lời mời thất bại, các thành viên đã vào vẫn có thể giữ phòng. Nếu không có ai tham gia, thao tác tạo phòng báo lỗi. Khi một số lời mời thất bại, số thành viên thực tế có thể ít hơn số dự kiến lúc tạo.

Phiên bản hiện tại chỉ mời người tại thời điểm tạo phòng. Chưa có lệnh thêm một peer mới vào phòng đã tồn tại hoặc loại một thành viên cụ thể khỏi phòng.

### 3.3. Gửi và nhận tin nhóm

Thành viên gửi `GROUP_CHAT` tới host. Host kiểm tra `sender_id` có khớp peer gắn với socket thành viên hay không, lưu tin nếu `msg_id` chưa xuất hiện, rồi chuyển tiếp đến các thành viên khác. Host không gửi bản sao trở lại link của người vừa gửi. Tin của chính host được phát đến các thành viên.

Mỗi link có `send_lock` để tránh bytes của hai frame bị ghi xen nhau. Lịch sử và tập ID đã nhận được bảo vệ bằng lock của phòng. Các máy giữ lịch sử theo thứ tự chúng ghi nhận; hệ thống chưa đặt số thứ tự chung cho toàn bộ nhóm, nên không bảo đảm mọi máy có cùng thứ tự khi nhiều người gửi đồng thời.

### 3.4. History và unread nhóm

Bộ đếm nhóm nằm trong `_group_unread_counts` của `ChatApp`, tách khỏi unread chat riêng trong `ChatManager`. Một tin nhóm mới khi phòng chạy nền làm tăng tổng unread của phòng đó, bất kể thành viên nào gửi.

Ví dụ, người dùng đang xem chat riêng với Hào; Huy gửi ba tin trong nhóm Socket. Ba thông báo nhóm lần lượt hiển thị `(Chưa đọc: 1)`, `(Chưa đọc: 2)` và `(Chưa đọc: 3)`. `/group list` hiển thị nhãn `[Mới: 3]` cạnh nhóm Socket. `/group open Socket` in lịch sử và đặt bộ đếm của riêng nhóm Socket về 0.

`/group history` đọc phòng nhóm đang mở; thêm ID hoặc tên để đọc phòng chỉ định. Lệnh xem history không xóa unread và không chuyển phòng. History chứa tin gửi và tin nhận, hiển thị người gửi là `Tôi` khi trùng ID cục bộ.

Khi rời hoặc đóng phòng, callback lưu snapshot vào `_group_history_archive`. Người dùng vẫn có thể chạy `/group history <group_id>` trong cùng lần chạy chương trình. Lịch sử chỉ gồm những tin máy đó đã ghi nhận; chưa có giao thức tải lại history từ host. Sau khi tắt chương trình, history và unread mất.

### 3.5. Rời phòng và đóng nhóm

| Thao tác hoặc sự kiện | Kết quả |
| --- | --- |
| `/group back` hoặc `/back` khi đang xem nhóm | Rời màn hình nhóm, giữ socket nhóm; khôi phục hội thoại riêng đang giữ nếu có. |
| Thành viên chạy `/group leave` | Gửi `GROUP_LEAVE`, đóng link tới host và rời phòng; host cập nhật danh sách thành viên. |
| Host chạy `/group leave` | Gửi `GROUP_CLOSE` và đóng các link, kết thúc phòng ở các thành viên. |
| Thành viên mất kết nối | Host loại link và cập nhật danh sách thành viên. |
| Thành viên mất kết nối tới host | Thành viên đóng phòng cục bộ; chưa có bầu host thay thế. |

Các lệnh `open`, `members` và `leave` nhận ID hoặc tên duy nhất. Tên dùng `casefold()` để so sánh không phân biệt chữ hoa và chữ thường; tên có khoảng trắng cần dấu ngoặc kép. Nếu có nhiều phòng cùng tên, người dùng phải dùng ID. Lệnh history cũng tra cả phòng còn tham gia và bản lưu phòng đã đóng.

## 4. Phân công các file cập nhật

| File | Thành phần chính | Đóng góp trong Day 2 |
| --- | --- | --- |
| `chat_manager.py` | `ChatManager`, `_histories`, `_unread_counts`, `_seen_msg_set` | Quản lý history, unread, chống trùng, thông báo hệ thống và sự kiện UI của hội thoại. |
| `app.py` | `SessionSender`, `_sessions`, `select_peer()`, `back()`, `leave()` | Giữ và chuyển session chat riêng; gửi qua queue; phân biệt rời màn hình với đóng TCP. |
| `app.py` | `create_group()`, `open_group()`, `leave_group()`, `resolve_group_id()` | Tích hợp nhóm vào CLI và nhận tên hoặc ID nhóm. |
| `app.py` | `get_group_history()`, `get_group_unread_count()`, `_on_group_event()` | Hiển thị history, unread nhóm và lưu bản sao history khi phòng đóng. |
| `group_chat.py` | `GroupRoom`, `GroupLink`, `GroupChatManager` | Quản lý phòng nhóm, mời peer, receiver, chuyển tiếp tin và đồng bộ thành viên. |
| `protocol.py` | Các hằng `TYPE_GROUP_*`, `build_group_message()`, `validate_group_message()` | Bổ sung giao thức nhóm, tiếp tục dùng framing hiện có. |
| `tcp_transport.py` | `ChatSession`, `receive_loop()`, `send_message()` | Cung cấp transport cho phiên riêng; nhóm dùng các hàm gửi frame và kết nối của tầng này. |
| `integration_day2_demo.py` | `IntegrationPeerNode`, `PeerConnection`, chế độ `--auto-test` | Demo tích hợp riêng với TX Queue và consumer UI; không phải điểm chạy chính `app.py`. |
| `tests/test_chat_manager.py` | Kiểm thử trạng thái hội thoại | Kiểm tra history, unread, sự kiện, ngắt kết nối và nhiều thread nhận tin trùng. |
| `tests/test_multi_peer_switching.py` | Kiểm thử chuyển peer | Kiểm tra về sảnh, chuyển trực tiếp giữa peer và tái sử dụng session. |
| `test_group_chat.py` | Kiểm thử nhóm ba peer | Kiểm tra chat đồng thời, rời nhóm, tên nhóm, unread, history và chat riêng cùng tồn tại. |

`config.py`, `peer_registry.py` và `udp_discovery.py` tiếp tục cung cấp cấu hình, registry và heartbeat đã mô tả ở Day 1. Khi UDP báo offline, `app.py` nay gọi thêm `ChatManager.on_peer_disconnected()` để lưu thông báo; callback này chưa tự đóng socket TCP theo timeout UDP. Script demo tích hợp có cách xử lý offline riêng, không nên suy rộng hành vi đó cho ứng dụng chính.

## 5. Giao thức được mở rộng

Framing vẫn là `4 byte unsigned big-endian biểu diễn số byte payload + JSON UTF-8`. Header luôn dài 4 byte; giới hạn payload hiện là 1 MiB. Một frame có thể phải được nhận qua nhiều lần `recv()`, nên `recv_exact()` vẫn chịu trách nhiệm đọc đủ dữ liệu.

Ví dụ CHAT do `ChatManager` tạo:

```json
{
  "type": "CHAT",
  "sender_id": "id-an",
  "sender_name": "An",
  "content": "Bình làm xong UDP chưa?",
  "msg_id": "tin-rieng-001",
  "timestamp": 1795478400.0
}
```

Giao thức nhóm dùng các loại riêng:

| Loại | Trường chính ngoài `type` | Chức năng |
| --- | --- | --- |
| `GROUP_INVITE` | `group_id`, `peer_id`, `group_name` | Host mời peer vào nhóm trên socket mới. |
| `GROUP_JOIN` | `group_id`, `peer_id` | Thành viên chấp nhận. |
| `GROUP_DECLINE` | `group_id`, `peer_id`, `reason` | Từ chối lời mời. |
| `GROUP_MEMBERS` | `group_id`, `peer_id`, `members` | Host công bố danh sách thành viên. |
| `GROUP_CHAT` | `group_id`, `sender_id`, `msg_id`, `content` | Tin nhắn văn bản nhóm. |
| `GROUP_LEAVE` | `group_id`, `peer_id` | Thành viên rời nhóm. |
| `GROUP_CLOSE` | `group_id`, `peer_id` | Host đóng nhóm. |

Ví dụ tin nhóm:

```json
{
  "type": "GROUP_CHAT",
  "group_id": "id-nhom-socket",
  "sender_id": "id-huy",
  "msg_id": "tin-nhom-001",
  "content": "Tối nay cả nhóm test ba máy nhé"
}
```

Tin nhóm hiện không có `timestamp` như CHAT do `ChatManager` tạo. Cả hai định dạng đều truyền JSON qua TCP frame; socket là đối tượng cục bộ tại từng máy, không được đóng vào message để gửi qua mạng.

## 6. Thiết kế đa luồng và lock

| Luồng hoặc worker | Công việc |
| --- | --- |
| Main | Nhập lệnh và điều phối thao tác người dùng. |
| UDP broadcaster và listener | Phát HELLO, nhận HELLO và quét peer quá hạn như Day 1. |
| TCP acceptor | Chờ kết nối mới. |
| TCP handshake worker | Xử lý frame mở đầu của từng socket; phân luồng sang chat riêng hoặc nhóm. |
| TCP receiver của chat riêng | Đọc frame liên tục cho từng session. |
| `SessionSender` của chat riêng | Lấy message từ TX Queue và gửi qua session. |
| Group invite workers | Mời nhiều peer song song khi tạo phòng. |
| Group receiver | Host có receiver cho mỗi link thành viên; member có receiver cho link tới host. |

| Lock | Dữ liệu hoặc thao tác bảo vệ |
| --- | --- |
| `PeerRegistry._lock` | Thông tin peer và thời điểm nhận HELLO. |
| `ChatManager._lock` | History, unread, ID đã thấy và hội thoại riêng đang mở. |
| `ChatApp._connections_lock` | Session, sender, phòng nhóm đang chọn, unread nhóm và archive history nhóm. |
| `ChatSession.send_lock` | Gửi trọn một frame qua socket chat riêng. |
| `GroupChatManager._lock` | Danh sách phòng và worker nhóm. |
| `GroupRoom.lock` | Link, thành viên, lịch sử và ID tin của một nhóm. |
| `GroupLink.send_lock` | Gửi trọn frame qua một socket nhóm. |
| `ChatApp._print_lock` | Tránh các lệnh in của ứng dụng ghi chồng cùng lúc. |

Project đã có multi-threading thực tế. Tuy nhiên, đường gửi nhóm chưa dùng TX Queue riêng cho từng link: `_fan_out()` gửi lần lượt và có thể chậm nếu một socket bị nghẽn. Tạo nhóm cũng chờ các worker mời hoàn tất trong giới hạn timeout. Vì vậy, chưa thể coi mọi thao tác trên CLI đều không chặn.

## 7. Lệnh sử dụng và kịch bản demo

Các ký hiệu trong dấu `<...>` là giá trị cần thay khi chạy, không gõ nguyên dấu ngoặc.

| Lệnh | Ý nghĩa hiện tại |
| --- | --- |
| `/list` | Xem peer và unread của chat riêng. |
| `/chat <peer_id>` | Mở hoặc chọn lại session chat riêng; đặt unread của hội thoại đó về 0. |
| `/back` | Rời màn hình hiện tại và giữ kết nối; khi từ nhóm trở về có thể khôi phục chat riêng đang giữ. |
| `/leave [peer_id]` | Đóng phiên chat riêng, không phải lệnh rời nhóm. |
| `/history [peer_id]` | Xem lịch sử riêng; bỏ đối số để xem hội thoại riêng đang mở. |
| `/group create "Tên nhóm" <peer_id1> <peer_id2> [...]` | Tạo nhóm và mời các peer ban đầu. |
| `/group list` | Xem phòng đang tham gia, số thành viên và nhãn unread. |
| `/group open <ID hoặc tên>` | Mở màn hình nhóm, in history và xóa unread của nhóm. |
| `/group members [ID hoặc tên]` | Xem thành viên; bỏ đối số để dùng nhóm đang mở. |
| `/group history [ID hoặc tên]` | Xem history nhóm, gồm phòng đã rời hoặc đóng nếu còn bản lưu trong RAM. |
| `/group back` | Rời màn hình nhóm và giữ link nhóm. |
| `/group leave [ID hoặc tên]` | Rời nhóm; host dùng lệnh này sẽ đóng cả phòng. |
| `/status online` hoặc `/status away` | Đổi trạng thái hiện diện và phát HELLO, như Day 1. |
| `/help`, `/group`, `/quit` | Xem lệnh chung, xem lệnh nhóm hoặc thoát chương trình. |

Khởi động ba terminal hoặc ba máy LAN:

```text
python app.py --name An --port 5001
python app.py --name Binh --port 5002
python app.py --name Chi --port 5003
```

Kịch bản chat riêng: An dùng `/list`, mở Bình bằng `/chat`, gửi tin rồi `/back`. An mở Chi; Bình gửi tin cho An để kiểm tra thông báo unread. An chọn lại Bình và kiểm tra bộ đếm về 0, sau đó xem `/history`. Kết nối cũ với Bình được dùng lại nếu còn sống.

Kịch bản nhóm: An tạo nhóm Socket với ID của Bình và Chi. Bình mở `/group open Socket`, còn Chi để nhóm chạy nền. An và Bình gửi tin để kiểm tra Chi nhận các thông báo tăng unread. Chi dùng `/group list`, `/group history Socket` rồi `/group open Socket` để so sánh hành vi xem lịch sử và xóa unread. Bình rời nhóm để kiểm tra thành viên cập nhật; An rời nhóm để kiểm tra phòng đóng. Cuối cùng chạy `/group history Socket` để xem bản lưu sau khi đóng phòng.

## 8. Kết quả kiểm thử ngày 24 tháng 11 năm 2026

Các lệnh sau đã được chạy lại trên phiên bản hiện tại khi tổng hợp Day 2:

```text
python -B -m unittest -q tests.test_private_chat tests.test_group_chat
python -B -m unittest discover -s tests -p "test_*.py" -q
python -B -m lan_chat.chat.chat_manager
```

| Bộ kiểm thử | Kết quả | Phạm vi |
| --- | --- | --- |
| `test_private_chat.py` | 3 bài đạt | Hai chiều trên cùng kết nối, từ chối khi busy, xử lý mở chat đồng thời. |
| `test_group_chat.py` | 5 bài đạt | Ba peer chat đồng thời; rời và đóng nhóm; tên trùng hoặc không tồn tại; unread, history sau khi rời; chat riêng vẫn hoạt động cùng nhóm. |
| `tests/test_chat_manager.py` | 5 bài đạt | Tin gửi, cách ly hội thoại, unread, mở phòng, thông báo ngắt kết nối và chống trùng khi nhiều thread xử lý. |
| `tests/test_multi_peer_switching.py` | 2 bài đạt | Về sảnh, chuyển trực tiếp giữa peer và dùng lại session. |
| Tự kiểm tra trong `chat_manager.py` | Hoàn tất, mã thoát 0 | Các kiểm tra bổ sung về sự kiện, bản sao lịch sử và truy cập đa luồng. |

Tổng cộng **15 bài unittest đạt**, cùng phần tự kiểm tra của `ChatManager`. Các bài chat riêng, chuyển peer và nhóm dùng socket giả lập để kiểm chứng logic trong tiến trình. Kết quả này chưa thay thế kiểm thử tích hợp qua UDP và TCP trên nhiều máy LAN, kiểm thử CLI tương tác hoặc ảnh Wireshark.

`integration_day2_demo.py` có chế độ `--auto-test` riêng, chưa chạy lại trong đợt tổng hợp này. Phần được đặt tên là file chunks trong script thực chất dùng message `CHAT` chứa nội dung giả lập để kiểm tra frame gửi đồng thời; nó chưa truyền và ghi một tệp thật.

## 9. Phần đã đạt và công việc tiếp theo

So với kế hoạch sáu ngày, hệ thống đã có chat riêng hai chiều và các lệnh cơ bản của ngày 2; mở rộng thêm history, unread, receiver cho nhiều phiên và một phần Event Queue của ngày 3; đồng thời có phòng nhóm với host fan-out thuộc ngày 5. Multi-peer vẫn còn giới hạn nhận chat khi busy, Event Queue chưa điều khiển toàn bộ CLI, còn truyền tệp và kiểm thử nghiệm thu trên nhiều máy chưa hoàn tất.

| Phần còn lại | Hướng xử lý tiếp theo |
| --- | --- |
| Nhận kết nối riêng mới khi đang chat | Quản lý điều kiện nhận theo từng peer và bắt tay, thay vì phụ thuộc một `_active_session` chung. |
| Event Queue trong ứng dụng chính | Thêm consumer và thống nhất đường hiển thị; xử lý queue để tránh tích lũy sự kiện không được đọc. |
| Nhập liệu khi tin đến | Dùng cơ chế giữ và vẽ lại prompt; print lock hiện chưa giữ được dòng `input()` đang gõ. |
| Gửi nhóm khi peer chậm | Bổ sung TX Queue theo link, giới hạn queue và cách báo lỗi gửi. |
| Thêm hoặc loại thành viên nhóm | Bổ sung lệnh và giao thức cho phòng đã tồn tại; hiện việc mời chỉ diễn ra lúc tạo. |
| Lịch sử lâu dài | Ghi tệp hoặc cơ sở dữ liệu; nếu cần đồng bộ history giữa máy phải bổ sung giao thức riêng. |
| Truyền tệp | Xây metadata, chunks, tiến độ, thư mục nhận và xử lý tệp nhận dở; hàm tạo thông báo tệp chưa đáp ứng việc truyền tệp. |
| Giao tin và thứ tự nhóm | Bổ sung xác nhận ở tầng ứng dụng nếu cần trạng thái đã nhận; thêm thứ tự từ host nếu cần lịch sử đồng nhất khi gửi đồng thời. |
| Kiểm thử nghiệm thu | Chạy nhiều máy LAN, thử mất mạng, peer chậm và thoát đột ngột; ghi lại UDP HELLO và TCP handshake bằng Wireshark. |

Mã hiện tại chưa mã hóa nội dung hoặc xác thực danh tính bằng mật mã. Kết quả Day 2 là bản LAN Chat có quản lý hội thoại riêng và phòng nhóm hoạt động ở mức thử nghiệm, với history, unread và thiết kế đa luồng; các hạng mục trên xác định phần cần hoàn thiện trước khi nghiệm thu.
