áo cáo thiết kế LAN Chat bằng UDP Discovery và TCP Message

## 1. Phạm vi hiện tại

Ứng dụng thử nghiệm cho phép nhiều peer trong LAN tự phát hiện nhau bằng UDP, chọn một peer từ danh sách và trao đổi tin nhắn văn bản qua TCP. Mỗi peer vừa lắng nghe kết nối đến vừa có thể chủ động kết nối ra. Giao thức được xây trên Socket API của Python, không dùng thư viện chat có sẵn.

Phiên bản này tập trung vào discovery, registry, kết nối TCP và chat văn bản. Truyền tệp, lưu lịch sử, đếm tin chưa đọc và giữ nguyên dòng đang gõ khi tin đến thuộc các bước tiếp theo của đồ án.

## 2. Luồng hoạt động

1. Peer tạo TCP listening socket bằng `bind()` và `listen()`. Chỉ sau khi thành công, peer mới khởi động UDP discovery và công bố cổng TCP của mình.
2. UDP broadcaster gửi HELLO định kỳ 3 giây một lần. UDP listener của các peer khác đọc datagram, kiểm tra cấu trúc rồi lưu tên, địa chỉ IP nguồn, cổng TCP, trạng thái và thời điểm nhận vào Peer Registry.
3. Nếu một peer im lặng quá 10 giây, registry xóa peer đó và phát sự kiện offline.
4. Người dùng chạy `/list`, chọn `peer_id` bằng `/chat <peer_id>`. Ứng dụng lấy IP và cổng TCP mới nhất từ registry rồi gọi `connect()`.
5. TCP stack của hai hệ điều hành thực hiện bắt tay SYN, SYN-ACK, ACK. TCP acceptor ở máy nhận gọi `accept()` và tạo receiver thread cho socket mới.
6. Tin nhắn được tạo thành JSON, mã hóa UTF-8, thêm header 4 byte độ dài rồi gửi bằng `sendall()`.
7. Receiver đọc đủ 4 byte header và đúng số byte payload, giải mã JSON, kiểm tra kiểu `CHAT` rồi hiển thị nội dung.

```mermaid
flowchart TD
    A[Tạo TCP listener] --> B[Khởi động UDP listener và broadcaster]
    B --> C[Nhận HELLO và cập nhật Peer Registry]
    C --> D[Chọn peer từ danh sách]
    D --> E[TCP connect và accept]
    E --> F[Tạo CHAT message]
    F --> G[Framing: 4 byte độ dài + JSON UTF-8]
    G --> H[Gửi bytes bằng sendall]
    H --> I[Đọc đủ header và payload]
    I --> J[Giải mã và hiển thị tin]
```

## 3. Phân công module

| File | Trách nhiệm |
| --- | --- |
| `config.py` | Cổng, địa chỉ broadcast, chu kỳ HELLO, timeout và giới hạn frame. |
| `protocol.py` | Tạo, kiểm tra, mã hóa HELLO và CHAT; đóng và mở TCP frame. |
| `peer_registry.py` | Danh sách peer trong bộ nhớ, bảo vệ bằng lock, xóa peer quá hạn. |
| `udp_discovery.py` | UDP listener, broadcaster, cập nhật registry và sự kiện online/offline/status. |
| `tcp_transport.py` | TCP listener, kết nối ra, accept loop, receive loop, gửi frame và đóng socket. |
| `app.py` | Điều phối khởi động, chọn peer, gửi CHAT, hiển thị tin và giao diện dòng lệnh. |
| `udp_broadcast_demo.py` | Thử phát và nhận UDP HELLO cùng định dạng JSON với ứng dụng. |

## 4. Định dạng giao thức

Mỗi UDP datagram chứa đúng một JSON UTF-8 HELLO. Ví dụ:

```json
{"type":"HELLO","peer_id":"a1b2","name":"An","tcp_port":5001,"status":"online"}
```

`peer_id` là UUID tạo khi chương trình chạy. IP không nằm trong JSON; bên nhận dùng địa chỉ nguồn do `recvfrom()` cung cấp. `status` chỉ nhận `online` hoặc `away`, cổng TCP phải là số nguyên từ 1 đến 65535.

Mỗi TCP message là một frame: `4 byte unsigned big-endian` ghi số byte payload, kế đó là JSON UTF-8. Giới hạn payload là 1 MiB. Ví dụ payload:

```json
{"type":"CHAT","sender_id":"a1b2","content":"Xin chào"}
```

TCP là luồng byte nên một lệnh `recv()` không tương ứng một message. `recv_exact()` lặp đến khi nhận đủ header và payload; kết nối đóng giữa frame được xem là lỗi.

## 5. Mô hình luồng và dữ liệu dùng chung

Mỗi tiến trình là một peer ngang hàng và đảm nhiệm cả vai trò client lẫn server. Luồng chính đọc lệnh, chọn đối tác và gửi tin. UDP broadcaster phát HELLO ngay sau khi khởi động, sau đó chờ 3 giây giữa các lần phát. UDP listener nhận HELLO, cập nhật registry và quét peer quá hạn. TCP acceptor chờ kết nối mới. Mỗi kết nối TCP có một receiver thread riêng, nhờ đó tin đến vẫn được đọc khi luồng chính đang chờ nhập lệnh.

| Thành phần | Công việc | Dữ liệu dùng chung |
| --- | --- | --- |
| Main | Đọc lệnh, chọn peer, tạo và gửi CHAT | Peer Registry, kết nối đang chọn |
| UDP broadcaster | Gửi HELLO định kỳ hoặc ngay khi đổi status | Trạng thái của peer hiện tại |
| UDP listener | Nhận HELLO, cập nhật peer, phát sự kiện online/offline | Peer Registry |
| TCP acceptor | `accept()` và tạo receiver cho socket mới | Tập socket đang mở |
| TCP receiver | Đọc frame, kiểm tra CHAT, gọi callback hiển thị | Tập socket, print lock |

`PeerRegistry` dùng lock cho mọi thao tác đọc và ghi. Tập socket đang mở và socket chat hiện tại cũng được bảo vệ bằng lock. `last_seen` dùng đồng hồ `time.monotonic()` để việc tính timeout không bị ảnh hưởng khi giờ hệ thống thay đổi. Callback giao diện dùng print lock để tránh hai thread in đè lên nhau. Tuy nhiên, `input()` hiện có thể bị chen dòng khi thông báo đến: print lock chỉ bảo vệ lệnh `print()`, chưa giữ lại phần người dùng đang gõ. Muốn đáp ứng đầy đủ yêu cầu nhập liệu của đề cần bổ sung `prompt_toolkit` hoặc cơ chế đọc từng phím và vẽ lại prompt.

### 5.1. Thứ tự khởi động

`app.py` tạo TCP listening socket trước khi gọi `UDPDiscovery.start()`. Nếu `bind()` hoặc `listen()` thất bại, chương trình không phát HELLO quảng bá một cổng chưa sẵn sàng. `UDPDiscovery.start()` bind UDP socket ngay trong hàm khởi động, vì vậy lỗi chiếm cổng được trả về cho ứng dụng. Sau khi các listener sẵn sàng, các thread nhận và phát mới chạy. Mỗi peer sử dụng một TCP port riêng; cổng UDP là cổng discovery dùng chung.

### 5.2. Vai trò client và server trong chat

Khi người dùng chọn `/chat <peer_id>`, peer đó đóng vai trò TCP client và gọi `connect()` tới IP, cổng đã lưu trong registry. Peer đích có listener đóng vai trò TCP server và nhận socket qua `accept()`. Sau khi kết nối, cùng một socket TCP cho phép gửi dữ liệu theo cả hai chiều. Phiên bản giao diện hiện tại gửi qua kết nối mà người dùng chủ động chọn; tin từ kết nối đến vẫn được receiver hiển thị. Nếu muốn trả lời qua chính kết nối đến mà không chạy `/chat` ở phía nhận, cần bổ sung cơ chế gắn socket đến với danh tính peer và chọn nó làm kết nối gửi.

### 5.3. Đồng bộ và đóng kết nối

Một receiver đọc duy nhất trên mỗi socket, tránh hai thread cùng lấy dữ liệu của một frame. Khi `/leave` hoặc `/quit`, ứng dụng gọi `shutdown()` rồi `close()` để đánh thức receiver đang chờ `recv()`. Receiver xóa socket khỏi tập kết nối khi kết thúc. Khi mất kết nối, ứng dụng không dùng lại socket đã đóng; người dùng có thể chọn peer và kết nối lại nếu peer vẫn hiện diện.

## 6. Chạy thử

Trên hai máy cùng LAN, chạy cùng chương trình với cổng TCP phù hợp:

```text
python app.py --name An --port 5001
python app.py --name Binh --port 5002
```

Trên một máy có thể mở hai terminal với hai cổng TCP khác nhau. Nếu broadcast mặc định không đi qua giao diện mạng đang thử, truyền `--broadcast` bằng địa chỉ broadcast của subnet.

### 6.1. Các lệnh trong giao diện

| Lệnh | Chức năng |
| --- | --- |
| `/help` | Hiển thị danh sách lệnh có thể sử dụng. |
| `/list` | Hiển thị các peer đã phát hiện, gồm `peer_id`, tên, IP, cổng TCP và trạng thái. |
| `/chat <peer_id>` | Chọn peer trong danh sách và mở kết nối TCP đến peer đó để gửi tin. |
| Văn bản thông thường | Gửi một tin nhắn `CHAT` qua kết nối đang chọn. Nếu chưa chọn peer, ứng dụng báo lỗi. |
| `/leave` | Đóng kết nối của cuộc chat đang chọn. Ứng dụng vẫn chạy và tiếp tục phát hiện peer qua UDP. |
| `/status online` | Đặt trạng thái của chính mình là `online` và phát ngay HELLO để các peer khác cập nhật. |
| `/status away` | Đặt trạng thái của chính mình là `away` (vắng mặt nhưng vẫn chạy) và phát ngay HELLO. |
| `/quit` | Thoát ứng dụng, dừng UDP discovery và đóng các socket TCP. |

`/status` chỉ chấp nhận `online` hoặc `away`; không có lệnh `/status offline`. Peer khác sẽ hiển thị `status: offline` khi không nhận HELLO từ máy này quá thời gian chờ 10 giây, chẳng hạn sau khi chương trình thoát hoặc mất kết nối mạng.

Khi kiểm chứng trên hai máy, cần cho phép chương trình nhận UDP cổng 9999 và TCP cổng đã chọn qua tường lửa. Nên ghi lại gói UDP HELLO và TCP SYN, SYN-ACK, ACK bằng Wireshark để đưa vào báo cáo nộp.

Có thể thử riêng định dạng UDP bằng `python udp_broadcast_demo.py listen` ở một terminal và `python udp_broadcast_demo.py send --name An --tcp-port 5001` ở terminal khác.

## 7. Kiểm thử đã thực hiện

Đã phân tích cú pháp các file Python sau khi triển khai. Kiểm thử trực tiếp các hàm giao thức cho thấy HELLO có `peer_id` là list, `name` là số, hoặc `tcp_port` bằng `True`/`0` đều bị từ chối; registry vẫn rỗng sau các gói này. HELLO hợp lệ được lưu với IP nguồn mà UDP listener cung cấp.

Với một socket giả lập trả về tối đa hai byte trong mỗi lần `recv()`, `recv_frame()` ghép đúng frame chứa tiếng Việt và emoji. Khi dữ liệu dừng giữa header hoặc payload, hàm báo `EOFError`; khi socket đóng giữa hai frame, hàm trả `None`. Các trường hợp này kiểm tra trực tiếp logic phân định message mà không phụ thuộc vào việc hệ điều hành chia luồng TCP thành bao nhiêu phần.

Đã thử kết nối TCP thật qua `127.0.0.1` trong môi trường thực thi hiện tại. Bước `connect()` bị Windows từ chối với `WinError 10013`, nên **chưa xác nhận được** luồng `connect()` → `accept()` → gửi/nhận giữa hai socket thật ở môi trường này. Cần chạy demo trên máy của nhóm và trên ít nhất hai máy cùng LAN. Ảnh Wireshark cho UDP broadcast và SYN, SYN-ACK, ACK cũng cần được bổ sung vào bản báo cáo nộp.

| Tình huống cần chạy khi demo | Kết quả mong đợi |
| --- | --- |
| Hai peer cùng mạng, khác TCP port | Mỗi bên thấy bên kia trong `/list` sau HELLO |
| Peer dừng phát HELLO hơn 10 giây | Peer còn lại xóa khỏi registry và báo offline |
| Chuyển `/status away`, rồi `online` | Trạng thái đổi trên máy còn lại |
| Chọn peer và gửi hai tin liên tiếp | Receiver giải mã đúng hai frame, giữ đúng thứ tự |
| Đóng peer khi đang chat | Receiver thoát, socket được dọn dẹp, ứng dụng còn hoạt động |
| Gửi HELLO sai kiểu hoặc TCP frame bị cắt | Dữ liệu lỗi bị bỏ qua hoặc báo lỗi; listener chính tiếp tục chạy |

## 8. Giới hạn và hướng phát triển

Giao diện hiện dùng `input()` nên chưa giữ nguyên nội dung đang gõ khi tin đến. Peer ID là UUID tạo lúc chạy nên thay đổi mỗi lần khởi động. Kết nối TCP đến được nhận và tin của nó được hiển thị, nhưng giao diện chưa chọn chính socket đến đó để gửi trả lời. Tin từ peer khác chưa có lịch sử hoặc bộ đếm chưa đọc. Phiên bản hiện tại không có xác thực danh tính hay mã hóa nội dung; chỉ nên dùng trong LAN thử nghiệm tin cậy.

Gửi tệp cần định nghĩa thêm thông điệp metadata, kích thước file và cách truyền bytes mà không nhầm với frame CHAT; cần thread gửi riêng, tiến độ, thư mục `downloads/` và xóa tệp nhận dở khi truyền bị ngắt. Để đạt đầy đủ yêu cầu đồ án, nhóm cần bổ sung các chức năng đó cùng giao diện nhập liệu không gián đoạn, kiểm thử trên hai máy và ảnh Wireshark. Bản báo cáo này mô tả phần đã triển khai và các bước kiểm chứng còn phải thực hiện trước khi nộp.
