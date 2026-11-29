# Báo cáo xử lý lỗi TCP của LAN Chat

Ngày tổng hợp 26/11/2026.

Ứng dụng xử lý lỗi trên các kết nối chat riêng, các link TCP của phòng nhóm và các socket truyền file. Mục tiêu là phát hiện kết nối hỏng, thông báo cho người dùng, giải phóng tài nguyên của kết nối đó và tiếp tục phục vụ các phiên còn hoạt động.

Báo cáo trình bày đủ bảy tiêu chí trong bảng yêu cầu, theo đúng thứ tự từ peer tắt đột ngột đến khả năng cô lập lỗi giữa các phiên. Kết quả được đối chiếu với mã hiện tại và kiểm thử tự động trên máy cục bộ.

## 1 Tổng quan bảy tiêu chí

| STT | Tiêu chí xử lý lỗi | Cơ chế đã triển khai | Kết quả và phạm vi |
| --- | --- | --- | --- |
| 1 | Peer tắt ứng dụng đột ngột | Receiver phát hiện EOF hoặc lỗi socket. TCP heartbeat phát hiện kết nối im lặng. | Dọn session hoặc link bị ngắt, báo kết thúc phiên. |
| 2 | Peer mất Wi-Fi | UDP timeout kích hoạt probe TCP. Monitor TCP cũng kiểm tra định kỳ độc lập. | Peer trả PONG thì giữ TCP. Lỗi socket hoặc quá hạn PONG thì đóng kết nối. |
| 3 | Gửi tin đến socket đã đóng | Kiểm tra cờ đóng, trạng thái writer và bắt lỗi khi gửi. | Báo gửi thất bại, dọn queue và session khi lỗi kết nối. |
| 4 | TCP frame không hợp lệ | Kiểm tra độ dài, đọc đủ frame, giải mã UTF-8/JSON và kiểm tra loại message cùng các trường bắt buộc. | Frame nhận lỗi làm kết thúc kết nối liên quan. Lỗi validation trước khi gửi được báo cho ứng dụng. |
| 5 | Mất kết nối giữa chừng khi gửi file | Kiểm tra EOF, timeout, SHA-256 và callback lỗi phía gửi lẫn phía nhận. | Báo lỗi, đóng socket của lượt truyền và cố gắng xóa file tạm. |
| 6 | Kết nối TCP mới thất bại | Timeout khi connect và bắt tay, kiểm tra phản hồi, dọn trạng thái pending trong finally. | Đóng socket chưa thiết lập được và báo lỗi cho CLI. |
| 7 | Một peer mất kết nối không ảnh hưởng các phiên khác | Session riêng, writer và queue riêng cho từng link nhóm, kiểm tra đúng đối tượng khi dọn. | Các phiên độc lập tiếp tục hoạt động. Mất host làm phòng nhóm phụ thuộc host kết thúc. |

## 2 Thành phần tham gia xử lý lỗi

| File | Thành phần | Trách nhiệm |
| --- | --- | --- |
| `protocol.py` | `send_frame()`, `recv_exact()`, `recv_frame()`, các validator | Phân định frame, kiểm tra payload, kiểm tra message điều khiển và dữ liệu chat/file. |
| `tcp_transport.py` | `ChatSession`, `TCPWriter`, `TCPHeartbeat`, `receive_loop()` | Gửi có queue, kiểm tra kết nối, phát hiện lỗi nhận và đóng socket. |
| `app.py` | `_make_sender()`, `_on_close()`, `_notify_send_failure()`, `_on_peer_event()` | Nhận lỗi từ worker, dọn session, lưu thông báo hệ thống và chuyển thông báo sang Event Queue. |
| `group_chat.py` | `GroupLink`, `_fan_out()`, `_drop_link()`, `probe_peer()` | Cô lập từng link, xử lý thành viên chậm hoặc ngắt kết nối, cập nhật thành viên. |
| `file_transfer.py` | `FileServer`, `FileDownloader`, `FileTransferManager` | Xử lý lỗi lượt truyền, tải bất đồng bộ, hủy tải và dọn tài nguyên file. |
| `udp_discovery.py`, `peer_registry.py` | HELLO và timeout hiện diện | Phát hiện việc mất tín hiệu UDP và cung cấp sự kiện offline cho ứng dụng. |

Các giá trị cấu hình hiện tại gồm chu kỳ UDP HELLO 3 giây, timeout hiện diện UDP 10 giây, chu kỳ TCP heartbeat 15 giây và thời gian chờ PONG 5 giây. Queue gửi có tối đa 64 frame chờ. Payload JSON của frame chat được giới hạn 1 MiB. Socket truyền file có timeout 15 giây cho thao tác I/O.

## 3 Peer tắt ứng dụng đột ngột

### 3.1 Phát hiện và xử lý

Khi receiver nhận EOF giữa hai frame, `recv_frame()` trả `None` và vòng nhận kết thúc. Nếu kết nối đóng giữa header hoặc payload, quá trình đọc báo `EOFError`. Reset kết nối được xử lý qua `OSError`. Khối `finally` trong `receive_loop()` gọi callback dọn phiên.

Với chat riêng, `ChatApp._on_close()` xóa socket khỏi tập kết nối, xác nhận session đang được quản lý chính là đối tượng cần dọn, rồi xóa session và sender tương ứng. Writer dừng nhận frame mới, loại các frame còn chờ và socket được `shutdown()` rồi `close()`. Việc đóng socket đánh thức thread đang chờ I/O.

Ứng dụng lưu thông báo hệ thống trong lịch sử và hiển thị việc kết thúc chat qua Event Queue. Nếu kết nối bị mất mà hệ điều hành chưa trả EOF hoặc lỗi, TCP heartbeat tiếp tục kiểm tra và phát hiện peer không phản hồi.

Với nhóm, `_drop_link()` loại link và thành viên liên quan. Host phát danh sách thành viên cập nhật cho các link còn lại.

### 3.2 Ví dụ và kiểm chứng

Khang đang chat với Huy. Huy tắt chương trình mà không gửi `CHAT_CLOSE`. Khi phía Khang nhận EOF, session với Huy được dọn và ứng dụng vẫn nhận lệnh.

Kiểm tra bổ sung khi lập báo cáo đã đóng đầu bên kia của socket giả lập mà không gửi `CHAT_CLOSE` và xác nhận session được xóa. Bộ unittest còn kiểm tra việc dọn phiên sau reset và sau khi peer im lặng.

## 4 Peer mất Wi-Fi

### 4.1 Hai nguồn phát hiện mất tín hiệu

UDP discovery theo dõi thời điểm nhận HELLO bằng đồng hồ `time.monotonic()`. Sau hơn 10 giây không nhận HELLO, registry loại peer quá hạn và phát sự kiện offline.

`ChatApp._on_peer_event()` kiểm tra session TCP hiện có của peer đó. Nếu session đã đóng thì thực hiện dọn. Nếu session còn mở và đã có monitor, ứng dụng gọi `heartbeat.probe()` để kiểm tra sớm. Các link TCP trực tiếp của nhóm được kiểm tra qua `GroupChatManager.probe_peer()`.

Mỗi kết nối còn có `TCPHeartbeat` hoạt động độc lập với UDP. Monitor đưa `TCP_PING` vào queue theo chu kỳ 15 giây. Peer trả `TCP_PONG` mang cùng token. PONG đúng token xóa probe đang chờ. Quá 5 giây mà chưa nhận PONG đúng thì callback báo mất kết nối.

### 4.2 Hành vi quan sát được

Nếu chỉ gói UDP bị mất nhưng TCP vẫn trả PONG, session tiếp tục hoạt động. Registry có thể đã loại peer khỏi `/list`, nhưng người dùng vẫn có thể chọn lại một session còn sống bằng ID đã biết.

Nếu mất Wi-Fi làm TCP không phản hồi, monitor đóng session hoặc link nhóm và báo lý do. Khi chưa có probe sớm từ UDP, thời gian phát hiện thường vào khoảng chu kỳ heartbeat cộng thời gian chờ, tối đa xấp xỉ 20 giây trong điều kiện lịch chạy thread bình thường. Deadline được tính khi đưa PING vào queue, nên queue nghẽn hoặc máy xử lý quá chậm cũng có thể dẫn đến timeout.

Các bài `test_udp_offline_probes_tcp_and_preserves_responsive_session`, `test_udp_offline_cleans_up_when_tcp_ignores_ping`, `test_periodic_heartbeat_detects_silence_without_udp_event` và `test_group_link_checks_tcp_when_udp_expires` đã đạt. Các bài này mô phỏng phản hồi TCP và rút ngắn timeout để kiểm tra nhanh.

## 5 Gửi tin đến socket đã đóng

### 5.1 Chặn thao tác và báo lỗi

`ChatSession.send()` kiểm tra `closed` trong lock gửi. Writer cũng kiểm tra trạng thái đã dừng trước khi nhận frame mới. Nếu socket lỗi trong khi `sendall()` đang chạy, `TCPWriter._run()` bắt `OSError`, dừng queue và trả lỗi về chủ kết nối.

Callback trong `ChatApp._make_sender()` báo số frame của người dùng đang gửi hoặc còn chờ bị ảnh hưởng, sau đó gọi `_on_close()` khi lỗi là lỗi kết nối. Tin đã lưu trong history được giữ lại cùng thông báo hệ thống về việc gửi thất bại.

Khi queue riêng đầy, `SendQueueFull` giúp thao tác nhập không phải chờ chỗ trống. Ứng dụng báo tin đó gửi thất bại. Link nhóm có queue đầy sẽ bị loại để hạn chế ảnh hưởng đến các thành viên còn lại.

### 5.2 Tránh dọn nhầm phiên kết nối lại

`_on_close()` so sánh đối tượng session với đối tượng đang lưu trong `_sessions`. Nếu callback đến từ một session cũ, nó đóng đối tượng cũ rồi kết thúc. Sender và session mới của cùng peer được giữ.

Test `test_write_reset_discards_pending_messages_and_does_not_break_reconnect` đã xác nhận hai tin bị ảnh hưởng được báo, writer dừng, trạng thái phiên cũ được dọn và phiên kết nối lại tiếp tục gửi được. Kiểm tra bổ sung cũng xác nhận gọi `send()` trên `ChatSession` đã đóng sẽ báo `OSError`.

Việc ghi vào history hoặc đưa frame vào queue chỉ ghi nhận trạng thái cục bộ. Hệ thống chưa có ACK giao tin ở tầng ứng dụng hoặc tự gửi lại tin thất bại.

## 6 TCP frame không hợp lệ

### 6.1 Các lớp kiểm tra

Frame chat có header cố định 4 byte big-endian chứa số byte payload, tiếp theo là JSON UTF-8. Receiver dùng `recv_exact()` để đọc đủ dữ liệu trước khi giải mã.

| Dữ liệu lỗi | Phản ứng |
| --- | --- |
| Độ dài payload bằng 0 hoặc lớn hơn 1 MiB | `recv_frame()` báo `ValueError`. |
| Socket đóng giữa header hoặc payload | Báo `EOFError`. |
| Payload sai UTF-8 | Báo lỗi giải mã Unicode. |
| Payload sai JSON hoặc JSON không phải object | Báo lỗi JSON hoặc `ValueError`. |
| Loại message hoặc trường bắt buộc không hợp lệ | Validator từ chối. |
| Người gửi khác peer gắn với session riêng | Receiver từ chối message và kết thúc phiên. |
| Message nhóm có `group_id` khác phòng của socket | Receiver nhóm từ chối và dọn link. |
| Message nhóm xuất hiện trên socket chat riêng | Receiver riêng từ chối và kết thúc phiên. |

Receiver riêng báo lỗi qua `on_message()`, rồi dọn phiên trong `finally`. Receiver nhóm báo sự kiện lỗi và gọi `_drop_link()`. Listener chính vẫn nhận các kết nối khác.

Khi gửi, validator và `send_frame()` kiểm tra trước khi ghi bytes. `ValueError` phát sinh trong đường này được writer báo về ứng dụng và worker có thể tiếp tục xử lý frame kế tiếp. Nếu đã gặp lỗi socket trong quá trình ghi, kết nối được đóng.

### 6.2 Kiểm chứng

Kiểm tra bổ sung đã thử bảy dữ liệu gồm độ dài 0, độ dài vượt giới hạn, JSON sai cú pháp, JSON dạng list, UTF-8 sai, header bị cắt và payload bị cắt. Tất cả đều bị từ chối bằng ngoại lệ tương ứng.

Test `test_private_receiver_rejects_group_file_frame` xác nhận receiver đóng session khi nhận announcement nhóm trên kênh riêng. Các test validator file còn kiểm tra tên file, kích thước, cổng, địa chỉ và phạm vi metadata.

## 7 Mất kết nối giữa chừng khi gửi file

### 7.1 Máy nhận

File được tải qua socket TCP riêng. `FileDownloader.download_sync()` kiểm tra phản hồi từ FileServer, đọc đúng kích thước công bố và ghi vào file tạm có đuôi `.part`.

Nếu nhận EOF trước khi đủ bytes, quá hạn thao tác socket, nhận phản hồi lỗi hoặc SHA-256 không khớp, lượt tải báo lỗi. Khối xử lý ngoại lệ đóng file, cố gắng xóa file tạm và truyền lỗi về callback. Socket luôn được đóng trong `finally`.

Callback ở `ChatApp._receive_file()` đặt trạng thái lịch sử thành “Tải lỗi” và đẩy `FILE_ERROR` vào Event Queue. Chỉ sau khi tải đủ, SHA-256 khớp và file tạm đổi tên thành công thì trạng thái thành “Đã tải”.

### 7.2 Máy gửi

`FileServer._handle_client()` xử lý yêu cầu PULL và các lỗi đọc file hoặc gửi bytes. FileServer báo lỗi nếu transfer không tồn tại, kích thước file gốc đã thay đổi, dữ liệu file kết thúc sớm hoặc socket máy nhận bị ngắt.

Callback `on_transfer_error` được nối với `ChatApp._on_file_server_error()`, tạo sự kiện `FILE_UPLOAD_ERROR` cho máy chia sẻ. Khi còn có thể gửi phản hồi trước luồng nhị phân, server trả JSON trạng thái lỗi cho máy nhận. Mọi lượt xử lý đều bỏ socket khỏi tập kết nối đang mở và đóng nó khi kết thúc.

### 7.3 Cô lập lượt truyền

Chat tiếp tục dùng các socket của hội thoại. Mỗi lượt tải file dùng socket và worker riêng. Thoát ứng dụng đặt cờ hủy, đánh thức socket tải đang chờ và đóng FileServer.

Test đã xác nhận callback lỗi phía gửi khi gặp `BrokenPipeError`, máy nhận báo lỗi khi transfer không còn tồn tại, việc dọn lượt tải đang bị treo khi tắt app và kiểm tra SHA-256. Kiểm tra bổ sung đã mô phỏng chỉ nhận 3/10 byte rồi EOF và xác nhận thư mục nhận không còn file tạm.

Phiên bản hiện tại tải lại từ đầu sau một lượt thất bại. Máy gửi cần tiếp tục chạy trong suốt quá trình tải. Lỗi gửi không xác định chắc chắn lượng dữ liệu mà ứng dụng nhận đã ghi thành công.

## 8 Kết nối TCP mới thất bại

### 8.1 Connect và bắt tay ứng dụng

`connect_to_peer()` đặt timeout mặc định 5 giây. Khi `connect()` báo lỗi, socket vừa tạo được đóng trước khi ngoại lệ được chuyển về ứng dụng.

Sau connect, `select_peer()` đặt timeout 5 giây cho bước `CHAT_OPEN`/`CHAT_ACCEPT`. Chương trình xử lý peer từ chối bằng `CHAT_REJECT`, đóng trước phản hồi, phản hồi sai loại hoặc ID không khớp.

Khối `finally` xóa `_pending_outgoing`, bỏ socket khỏi tập kết nối và đóng socket nếu chưa tạo được session. Phía nhận cũng dọn trạng thái pending và socket chưa kích hoạt trong `_incoming_handshake()`. CLI nhận ngoại lệ và đưa thông báo lỗi vào queue.

Nếu hai peer cùng mở chat, logic lựa chọn kết nối ưu tiên peer có ID nhỏ hơn giúp giữ một kết nối được chọn. Peer bận có thể trả `CHAT_REJECT` với lý do `busy`.

### 8.2 Ví dụ và kiểm chứng

Huy còn xuất hiện trong registry nhưng đã tắt ứng dụng. Khang chọn Huy và `connect()` có thể bị từ chối hoặc timeout. Ứng dụng báo lỗi, dọn socket vừa tạo và cho phép người dùng tiếp tục thao tác.

Kiểm tra bổ sung đã mô phỏng `ConnectionRefusedError` và xác nhận socket được đóng. Một trường hợp `TimeoutError` qua `ChatApp.select_peer()` xác nhận trạng thái pending, session và tập socket chưa thiết lập được được dọn. Các test cũ về peer bận và mở chat đồng thời cũng đã đạt.

## 9 Một peer mất kết nối không ảnh hưởng các phiên khác

### 9.1 Chat riêng

Mỗi peer có session, writer, queue và heartbeat riêng. Xử lý lỗi dùng ID peer cùng đối tượng session để dọn đúng kết nối. Session của các peer khác và listener vẫn được giữ để tiếp tục gửi nhận.

### 9.2 Chat nhóm

Host đưa frame vào từng queue riêng trong `_fan_out()`. Việc gửi bytes diễn ra trên writer của mỗi link. Khi một thành viên chậm hoặc mất kết nối, host loại link đó và công bố lại `GROUP_MEMBERS`.

Test `test_group_slow_socket_does_not_block_the_other_member` giữ một link trong trạng thái gửi bị chặn, tiếp tục gửi nhiều tin và xác nhận thành viên nhanh vẫn nhận được tin. Khi queue của thành viên chậm đầy, link đó bị loại và thành viên nhanh nhận danh sách cập nhật.

Phạm vi phụ thuộc của phòng nhóm gắn với host. Nếu host mất kết nối, các thành viên đóng phòng đó. Các session riêng và các phòng độc lập khác tiếp tục có vòng đời riêng. Hệ thống hiện chưa có chuyển quyền host khi host mất kết nối.

### 9.3 Truyền file và an toàn đa luồng

Các lượt tải có socket và file tạm riêng. Máy gửi có worker xử lý từng client tải file. Các lock bảo vệ trạng thái queue, session, link, registry và thời điểm dọn kết nối. `send_lock` giữ thao tác gửi một frame trọn vẹn. Cờ đóng và kiểm tra đúng đối tượng hạn chế callback đồng thời dọn nhầm tài nguyên.

Test tích hợp ba peer xác nhận chat riêng và chat nhóm vẫn hoạt động trong lúc tải hai file đồng thời. Các test chuyển peer kiểm tra giữ session nền và tái sử dụng kết nối.

## 10 Kết quả kiểm thử ngày 26 tháng 11 năm 2026

Các lệnh kiểm thử đã chạy lại khi lập báo cáo.

```text
python -B -m unittest -q tests.test_private_chat tests.test_group_chat
python -B -m unittest discover -s tests -p "test_*.py" -q
```

| Bộ kiểm thử | Số bài | Kết quả |
| --- | --- | --- |
| `test_private_chat.py` | 3 | Đạt |
| `test_group_chat.py` | 5 | Đạt |
| `tests/test_chat_manager.py` | 5 | Đạt |
| `tests/test_multi_peer_switching.py` | 2 | Đạt |
| `tests/test_file_transfer.py` | 6 | Đạt |
| `tests/test_file_chat_integration.py` | 9 | Đạt |
| `tests/test_broadcast_auto.py` | 7 | Đạt |
| `tests/test_tcp_error_handling.py` | 7 | Đạt |
| **Tổng cộng** | **44** | **44/44 đạt** |

Ngoài bộ test lưu trong project, các kiểm tra bổ sung khi lập báo cáo đã xác nhận frame lỗi, socket đã đóng, connect bị từ chối, timeout khi mở chat, EOF đột ngột và file bị cắt giữa lượt tải. Những kiểm tra này dùng dữ liệu giả lập. Một số bài tích hợp của bộ test dùng TCP localhost.

Các kết quả trên xác nhận hành vi trong môi trường kiểm thử cục bộ. Cần ghi nhận thêm kết quả demo trên nhiều máy LAN với tắt tiến trình, ngắt Wi-Fi và truyền file lớn để nghiệm thu bảy tình huống trong điều kiện mạng thực tế.
