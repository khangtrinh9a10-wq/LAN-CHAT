# Báo cáo triển khai phòng chat nhóm LAN Chat

## 1. Mục tiêu và phạm vi

Phiên bản này bổ sung phòng chat nhiều người qua TCP vào ứng dụng LAN Chat. Private Chat 1–1, UDP discovery, heartbeat, Peer Registry và định dạng frame TCP hiện có tiếp tục hoạt động. Phòng nhóm có `group_id` riêng, tên nhóm, host và danh sách thành viên. Khi một peer tạo nhóm, peer đó làm host chuyển tiếp tin đến các thành viên còn lại. Mỗi thành viên kết nối với host qua một socket TCP dành riêng cho nhóm; các socket Private Chat không bị thay thế.

Phòng nhóm yêu cầu người tạo chọn ít nhất hai peer từ `/list`. Lời mời được tự động chấp nhận nếu `group_id` chưa tồn tại ở máy được mời. Nếu một lời mời lỗi, các peer đã tham gia vẫn giữ phòng; nếu không ai tham gia, thao tác tạo nhóm báo lỗi.

## 2. Kiến trúc kết nối

Mô hình triển khai là **host fan-out**. Với An là host, Bình và Chi là thành viên, An giữ hai kết nối TCP: An–Bình và An–Chi. Bình và Chi không cần kết nối trực tiếp với nhau. Tin của Bình đi tới An; An kiểm tra, lưu và chuyển tiếp tới Chi. Tin do An tạo được gửi thẳng tới cả Bình lẫn Chi. Mỗi TCP frame vẫn có 4 byte độ dài big-endian và JSON UTF-8 như Private Chat.

```mermaid
flowchart LR
    B[Bình] <-->|TCP nhóm riêng| A[An - host]
    A <-->|TCP nhóm riêng| C[Chi]
    B -. Không cần kết nối trực tiếp .- C
```

Khi tạo nhóm, host mở các lời mời song song bằng các worker thread. `GROUP_INVITE` là frame đầu trên mỗi socket mới, gồm `group_id`, `peer_id` của host và `group_name`. Thành viên trả `GROUP_JOIN` với `peer_id` của mình. Sau khi kết nối, host phát `GROUP_MEMBERS` cho các thành viên. Lời mời bị trùng có thể trả `GROUP_DECLINE`. Các message nhóm không đi qua receiver của Private Chat: socket nhóm được giao cho `GroupChatManager` và một receiver thread riêng.

## 3. Giao thức nhóm

| Loại message | Trường chính | Vai trò |
| --- | --- | --- |
| `GROUP_INVITE` | `group_id`, `peer_id`, `group_name` | Host mời thành viên trên kết nối mới. |
| `GROUP_JOIN` | `group_id`, `peer_id` | Thành viên xác nhận tham gia. |
| `GROUP_DECLINE` | `group_id`, `peer_id`, `reason` | Từ chối lời mời không hợp lệ hoặc trùng. |
| `GROUP_MEMBERS` | `group_id`, `peer_id` của host, `members` | Host đồng bộ danh sách thành viên. |
| `GROUP_CHAT` | `group_id`, `sender_id`, `msg_id`, `content` | Gửi văn bản nhóm. Host chuyển tiếp tin từ thành viên khác. |
| `GROUP_LEAVE` | `group_id`, `peer_id` | Thành viên rời nhóm. |
| `GROUP_CLOSE` | `group_id`, `peer_id` của host | Host đóng nhóm cho mọi thành viên. |

Ví dụ một tin của Bình:

```json
{"type":"GROUP_CHAT","group_id":"abc123","sender_id":"id-binh","msg_id":"tin-001","content":"Mình đã xong phần UDP"}
```

`msg_id` được tạo riêng cho từng tin. Mỗi phòng giữ tập ID đã thấy để không lưu và hiển thị lại cùng một tin nếu bản sao được nhận lặp. Host kiểm tra `sender_id` của tin thành viên có khớp với socket đang nhận hay không; thành viên chỉ nhận tin nhóm qua socket nối host. Giao thức hiện chưa có xác thực mật mã, nên những kiểm tra này không thay thế cơ chế xác thực danh tính trên mạng không tin cậy.

## 4. Mô hình luồng và thread safety

`GroupChatManager` quản lý ánh xạ `group_id → GroupRoom`. Mỗi `GroupRoom` có danh sách socket của thành viên, tập thành viên, lịch sử tin và tập `msg_id`. Host có một receiver thread cho từng thành viên; mỗi thành viên có một receiver thread đọc socket nối host. Các lời mời được mở bằng nhiều worker thread để một peer chậm không chặn lời mời tới peer khác. TCP acceptor của ứng dụng cũng giao từng kết nối mới cho handler riêng.

| Lock | Dữ liệu hoặc thao tác được bảo vệ |
| --- | --- |
| `GroupChatManager._lock` | Ánh xạ phòng nhóm và danh sách worker thread. |
| `GroupRoom.lock` | Socket thành viên, danh sách thành viên, lịch sử và tập `msg_id` đã thấy. |
| `GroupLink.send_lock` | Toàn bộ một lần gửi frame trên một socket, tránh bytes của hai frame bị ghi xen nhau. |
| `ChatApp._connections_lock` | Phòng nhóm đang được chọn và trạng thái các session riêng tư. |
| `ChatApp._print_lock` | Các dòng thông báo từ nhiều receiver thread. |

Code chỉ giữ lock của phòng khi lấy bản sao danh sách link hoặc cập nhật trạng thái. Việc `sendall()` được thực hiện sau khi đã thả lock của phòng, tránh giữ lock chung trong lúc một peer nhận chậm. Một socket nhóm chỉ có một receiver thread đọc, nên các frame không bị hai thread tranh nhau.

## 5. Giao diện chạy thử

Khởi động ít nhất ba peer trên cùng LAN hoặc ba terminal với các cổng TCP khác nhau:

```text
python app.py --name An --port 5001
python app.py --name Binh --port 5002
python app.py --name Chi --port 5003
```

Trên máy An, dùng `/list` để lấy `peer_id` của Bình và Chi. Các lệnh nhóm:

| Lệnh | Chức năng |
| --- | --- |
| `/group create "Đồ án" <id-Bình> <id-Chi>` | Tạo nhóm và mời hai peer; tên có khoảng trắng cần dấu ngoặc kép. |
| `/group list` | Liệt kê các phòng đang tham gia và số tin chưa đọc của từng phòng. |
| `/group open <group_id|tên>` | Mở phòng đã tham gia, hiển thị lịch sử và đặt số tin chưa đọc về 0. |
| `/group history [group_id|tên]` | Xem lịch sử phòng đang mở hoặc phòng chỉ định, kể cả sau khi rời phòng. |
| `/group members [group_id|tên]` | Xem các thành viên của phòng. |
| Văn bản thường khi đang mở nhóm | Gửi `GROUP_CHAT` tới phòng hiện tại. |
| `/group back` hoặc `/back` | Về sảnh, vẫn giữ kết nối nhóm. |
| `/group leave [group_id|tên]` | Thành viên rời nhóm; nếu host dùng lệnh này, cả phòng đóng. Bỏ đối số để rời phòng đang mở. |

Người được mời nhận thông báo kèm `group_id` và dùng `/group open <group_id>` để vào xem. Có thể đang giữ một Private Chat trong nền rồi mở phòng nhóm. Khi đang xem nhóm, tin riêng đến được lưu và tăng bộ đếm chưa đọc; `/group back` khôi phục cuộc chat riêng đang mở. Lệnh gửi tin riêng tiếp tục dùng session TCP cũ. `/chat`, `/leave` và các lệnh Private Chat giữ ý nghĩa cũ.

Tin nhóm đến khi phòng không đang mở làm tăng bộ đếm chưa đọc của riêng phòng đó; thông báo hiển thị `(Chưa đọc: N)` và `/group list` hiển thị `[Mới: N]`. Xem `/group history` không xóa bộ đếm; `/group open` xóa bộ đếm và in lại lịch sử. Tin do chính mình gửi không tăng bộ đếm. Khi rời hoặc đóng phòng, ứng dụng lưu bản sao lịch sử nhóm để có thể xem bằng `/group history <group_id>`.

Ví dụ, nếu `/group list` hiển thị phòng tên `Socket`, có thể gõ `/group leave Socket`. Tên không phân biệt chữ hoa, chữ thường; tên có khoảng trắng cần đặt trong dấu ngoặc kép. Nếu nhiều phòng cùng tên, phải dùng `group_id` từ `/group list`. Chỉ các phòng còn tham gia trên máy hiện tại mới có thể mở hoặc rời.

## 6. Kiểm thử và giới hạn

`test_group_chat.py` kiểm tra ba peer gửi tin đồng thời, host fan-out, danh sách thành viên sau khi một người rời, đóng nhóm từ host, và việc Private Chat vẫn hoạt động khi nhóm tồn tại. Bài thử còn kiểm tra unread nhóm tăng khi phòng chạy nền, về 0 khi mở phòng, không đổi khi chỉ xem history, và vẫn đọc được lịch sử sau khi rời phòng. Tin riêng tăng unread khi đang xem nhóm và trở về cuộc chat riêng không tạo socket mới. Các bài `test_private_chat.py` và các bài kiểm tra `chat_manager.py`/chuyển phòng hiện có cũng đã qua. Kiểm thử TCP thật trên `127.0.0.1` với ba peer xác nhận cả ba nhận đủ ba tin và nhóm đóng ở mọi máy. Bài thử localhost nạp registry trực tiếp để tập trung kiểm tra TCP nhóm; UDP discovery và chương trình trên hai máy LAN thực tế vẫn cần kiểm thử khi demo.

Host hiện là điểm chuyển tiếp duy nhất: nếu host mất kết nối, các thành viên còn lại sẽ đóng phòng. Lịch sử nhóm và số tin chưa đọc chỉ nằm trong bộ nhớ và mất khi thoát chương trình. Lời mời được tự động chấp nhận, chưa có giao diện đồng ý hoặc từ chối. Việc gửi tới các link hiện lặp lần lượt; một socket nhận quá chậm có thể làm thao tác gửi nhóm chậm theo. Giao diện `input()` vẫn có thể bị chen dòng khi tin đến. Chưa có mã hóa nội dung, xác thực danh tính hoặc lưu tệp. Các mục này cần xử lý trước khi coi sản phẩm là bản đồ án hoàn chỉnh.
