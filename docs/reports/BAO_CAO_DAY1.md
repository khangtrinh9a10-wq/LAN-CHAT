áo cáo thiết kế LAN Chat bằng UDP Discovery và TCP Message

## 1. Phạm vi hiện tại

Ứng dụng thử nghiệm cho phép nhiều peer trong LAN tự phát hiện nhau bằng UDP, chọn một peer từ danh sách và trao đổi tin nhắn văn bản qua TCP. Mỗi peer vừa lắng nghe kết nối đến vừa có thể chủ động kết nối ra. Giao thức được xây trên Socket API của Python, không dùng thư viện chat có sẵn.

Phiên bản này tập trung vào discovery, registry, kết nối TCP và chat văn bản. Truyền tệp, lưu lịch sử, đếm tin chưa đọc và giữ nguyên dòng đang gõ khi tin đến thuộc các bước tiếp theo của đồ án.

## 2. Luồng hoạt động

1. Peer tạo TCP listening socket bằng `bind()` và `listen()`. Chỉ sau khi thành công, peer mới khởi động UDP discovery và công bố cổng TCP của mình.
2. UDP broadcaster gửi HELLO định kỳ 3 giây một lần. UDP listener của các peer khác đọc datagram, kiểm tra cấu trúc rồi lưu tên, địa chỉ IP nguồn, cổng TCP, trạng thái và thời điểm nhận vào Peer Registry.
3. Nếu một peer im lặng quá 10 giây, registry xóa peer đó và phát sự kiện offline.
4. Người dùng chạy `/list`, chọn `peer_id` bằng `/chat <peer_id>`. Ứng dụng lấy IP và cổng TCP mới nhất từ registry rồi gọi `connect()`.
5. TCP stack của hai hệ điều hành thực hiện bắt tay SYN, SYN-ACK, ACK. Sau `connect()`/`accept()`, A gửi `CHAT_OPEN`; B gắn socket nhận được với A và trả `CHAT_ACCEPT`. Mỗi bên tạo một `ChatSession` cho hai đầu của cùng kết nối TCP.
6. Mỗi bên khởi động một receiver thread trên session. Tin CHAT được mã hóa JSON UTF-8, thêm header 4 byte độ dài rồi gửi bằng `sendall()` trên cùng socket theo cả hai chiều.
7. Receiver đọc đủ header và payload, giải mã CHAT rồi hiển thị. `/leave` gửi `CHAT_CLOSE` và đóng session; phía còn lại kết thúc receiver.

```mermaid
flowchart TD
    A[Tạo TCP listener] --> B[Khởi động UDP listener và broadcaster]
    B --> C[Nhận HELLO và cập nhật Peer Registry]
    C --> D[Chọn peer từ danh sách]
    D --> E[TCP connect và accept]
    E --> F[CHAT_OPEN và CHAT_ACCEPT]
    F --> G[Tạo ChatSession ở hai peer]
    G --> H[Khởi động receiver ở hai đầu]
    H --> I[Hai chiều: CHAT qua cùng socket]
    I --> J[Framing 4 byte độ dài và JSON UTF-8]
    J --> K[Đọc đủ frame, giải mã và hiển thị]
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

Ngoài `CHAT`, TCP dùng các message điều khiển `CHAT_OPEN` (`peer_id` người mở), `CHAT_ACCEPT` (`peer_id` người nhận), `CHAT_REJECT` (`peer_id`, `reason`) và `CHAT_CLOSE` (`peer_id`). Chúng đều dùng cùng định dạng frame. `CHAT_OPEN`/`CHAT_ACCEPT` là bắt tay của ứng dụng để xác định peer trên socket; chúng không thay thế TCP three-way handshake.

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

### 5.2. Cơ chế heartbeat qua UDP HELLO

Ứng dụng không định nghĩa gói `HEARTBEAT` riêng. Gói UDP `HELLO` dùng để phát hiện peer ban đầu và đồng thời đóng vai trò heartbeat: mỗi peer phát một gói ngay khi khởi động, sau đó tiếp tục phát mỗi 3 giây. Gói này chứa `peer_id`, tên, cổng TCP và trạng thái `online` hoặc `away`. Khi người dùng đổi trạng thái bằng `/status`, ứng dụng phát thêm một HELLO ngay để các máy khác cập nhật mà không cần chờ chu kỳ kế tiếp.

Mỗi lần nhận HELLO hợp lệ, `UDPDiscovery` cập nhật thông tin peer và đặt lại `last_seen` trong `PeerRegistry` bằng `time.monotonic()`. UDP listener quét danh sách sau các lần nhận hoặc sau nhịp chờ socket khoảng 1 giây. Nếu thời gian từ `last_seen` vượt quá 10 giây, peer bị xóa khỏi registry và ứng dụng thông báo `status: offline`. Một vài gói UDP bị mất riêng lẻ không làm peer biến mất ngay; HELLO tiếp theo sẽ gia hạn thời gian hiện diện. Nếu peer phát HELLO trở lại sau khi bị xóa, peer được thêm mới và thông báo online lần nữa.

`away` nghĩa là peer vẫn đang chạy và tiếp tục gửi heartbeat; `offline` là kết luận của máy nhận khi HELLO ngừng đến quá thời gian chờ. Cơ chế này chỉ quản lý sự hiện diện trong danh sách peer, không tự đóng một kết nối TCP đang mở.

### 5.3. Vai trò client và server trong chat

Khi người dùng chọn `/chat <peer_id>`, peer đó đóng vai trò TCP client và gọi `connect()` tới IP, cổng đã lưu trong registry. Peer đích nhận socket qua `accept()`. A gửi `CHAT_OPEN` chứa ID của mình; B lưu socket vừa nhận thành `ChatSession` gắn với A và gửi `CHAT_ACCEPT` chứa ID của B. A kiểm tra ID trả về rồi cũng tạo session. Chỉ sau bước này mỗi bên mới khởi động receiver thread, bảo đảm mỗi socket có một nơi đọc duy nhất. Luồng chính của cả A và B gửi qua socket trong session; B có thể trả lời ngay mà không cần `/chat A` để mở kết nối thứ hai.

Phiên bản hiện tại chỉ cho một phòng chat hoạt động trên mỗi peer. Khi đang bận, peer trả `CHAT_REJECT`. Nếu hai peer cùng mở chat cho nhau, chương trình ưu tiên kết nối do peer có ID nhỏ hơn khởi tạo khi cả hai thao tác trùng thời điểm, để tránh giữ hai kết nối cho một phòng.

### 5.4. Đồng bộ và đóng kết nối

Một receiver đọc duy nhất trên mỗi socket, tránh hai thread cùng lấy dữ liệu của một frame. `ChatSession` có `send_lock` để các thao tác gửi không ghi xen bytes của hai frame. Khi `/leave`, ứng dụng gửi `CHAT_CLOSE`, sau đó gọi `shutdown()` và `close()` để đánh thức receiver; `/quit` đóng các session đang mở. Receiver xóa session và socket khỏi danh sách khi kết thúc. Khi mất kết nối, ứng dụng không dùng lại socket đã đóng; người dùng có thể chọn peer và kết nối lại nếu peer vẫn hiện diện.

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
| `/chat <peer_id>` | Mở phòng chat với peer trong danh sách; sau khi được chấp nhận, cả hai bên có thể gửi tin trên cùng kết nối. |
| Văn bản thông thường | Gửi một tin nhắn `CHAT` qua session hiện tại. Nếu chưa có phòng chat, ứng dụng báo lỗi. |
| `/leave` | Đóng kết nối của cuộc chat đang chọn. Ứng dụng vẫn chạy và tiếp tục phát hiện peer qua UDP. |
| `/status online` | Đặt trạng thái của chính mình là `online` và phát ngay HELLO để các peer khác cập nhật. |
| `/status away` | Đặt trạng thái của chính mình là `away` (vắng mặt nhưng vẫn chạy) và phát ngay HELLO. |
| `/quit` | Thoát ứng dụng, dừng UDP discovery và đóng các socket TCP. |

`/status` chỉ chấp nhận `online` hoặc `away`; không có lệnh `/status offline`. Peer khác sẽ hiển thị `status: offline` khi không nhận HELLO từ máy này quá thời gian chờ 10 giây, chẳng hạn sau khi chương trình thoát hoặc mất kết nối mạng.

Khi kiểm chứng trên hai máy, cần cho phép chương trình nhận UDP cổng 9999 và TCP cổng đã chọn qua tường lửa. Nên ghi lại gói UDP HELLO và TCP SYN, SYN-ACK, ACK bằng Wireshark để đưa vào báo cáo nộp.

Có thể thử riêng định dạng UDP bằng `python -m examples.udp_broadcast_demo listen` ở một terminal và `python -m examples.udp_broadcast_demo send --name An --tcp-port 5001` ở terminal khác.

## 7. Kiểm thử đã thực hiện

Đã phân tích cú pháp các file Python sau khi triển khai. Kiểm thử trực tiếp các hàm giao thức cho thấy HELLO có `peer_id` là list, `name` là số, hoặc `tcp_port` bằng `True`/`0` đều bị từ chối; registry vẫn rỗng sau các gói này. HELLO hợp lệ được lưu với IP nguồn mà UDP listener cung cấp.

Với một socket giả lập trả về tối đa hai byte trong mỗi lần `recv()`, `recv_frame()` ghép đúng frame chứa tiếng Việt và emoji. Khi dữ liệu dừng giữa header hoặc payload, hàm báo `EOFError`; khi socket đóng giữa hai frame, hàm trả `None`. Các trường hợp này kiểm tra trực tiếp logic phân định message mà không phụ thuộc vào việc hệ điều hành chia luồng TCP thành bao nhiêu phần.

Kiểm thử `test_private_chat.py` bằng socket giả lập đã xác nhận A và B gửi tin qua hai đầu của cùng kết nối, `/leave` đóng phiên ở cả hai bên, peer đang bận từ chối phòng thứ hai và hai lần `/chat` đồng thời chỉ giữ một kết nối. Kiểm thử TCP thật trên `127.0.0.1` cũng đã xác nhận `connect()`/`accept()`, gửi CHAT hai chiều và đóng phòng. Bài thử localhost thay thế UDP discovery bằng registry được nạp trước để tập trung kiểm tra TCP; **chưa kiểm thử tích hợp trên hai máy LAN**. Ảnh Wireshark cho UDP broadcast và SYN, SYN-ACK, ACK vẫn cần bổ sung vào bản báo cáo nộp.

| Tình huống cần chạy khi demo | Kết quả mong đợi |
| --- | --- |
| Hai peer cùng mạng, khác TCP port | Mỗi bên thấy bên kia trong `/list` sau HELLO |
| Peer dừng phát HELLO hơn 10 giây | Peer còn lại xóa khỏi registry và báo offline |
| Chuyển `/status away`, rồi `online` | Trạng thái đổi trên máy còn lại |
| Chọn peer và gửi hai tin liên tiếp | Receiver giải mã đúng hai frame, giữ đúng thứ tự |
| Đóng peer khi đang chat | Receiver thoát, socket được dọn dẹp, ứng dụng còn hoạt động |
| Gửi HELLO sai kiểu hoặc TCP frame bị cắt | Dữ liệu lỗi bị bỏ qua hoặc báo lỗi; listener chính tiếp tục chạy |

## 8. Giới hạn và hướng phát triển

Giao diện hiện dùng `input()` nên chưa giữ nguyên nội dung đang gõ khi tin đến. Peer ID là UUID tạo lúc chạy nên thay đổi mỗi lần khởi động. Mỗi peer chỉ có một phòng hoạt động; chưa có lịch sử hoặc bộ đếm tin chưa đọc. `peer_id` trong `CHAT_OPEN` chưa được xác thực bằng chứng thực mật mã, và nội dung TCP chưa được mã hóa; chỉ nên dùng trong LAN thử nghiệm tin cậy.

Gửi tệp cần định nghĩa thêm thông điệp metadata, kích thước file và cách truyền bytes mà không nhầm với frame CHAT; cần thread gửi riêng, tiến độ, thư mục `downloads/` và xóa tệp nhận dở khi truyền bị ngắt. Để đạt đầy đủ yêu cầu đồ án, nhóm cần bổ sung các chức năng đó cùng giao diện nhập liệu không gián đoạn, kiểm thử trên hai máy và ảnh Wireshark. Bản báo cáo này mô tả phần đã triển khai và các bước kiểm chứng còn phải thực hiện trước khi nộp.
