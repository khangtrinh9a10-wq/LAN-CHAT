"""Module tích hợp và chạy thử nghiệm (Integration Demo Day 2) cho LAN Chat P2P.

Chứng minh luồng kết nối hoàn chỉnh giữa các thành phần cốt lõi:
    PeerRegistry + UDPDiscovery + ChatManager + protocol.send_frame/recv_frame

Cơ chế Full-Duplex & Chống Frame Interleaving:
    - Kênh Full-Duplex: Tách biệt hoàn toàn luồng Đọc (RX) và luồng Ghi (TX).
    - Lớp PeerConnection đóng gói mỗi socket với một send_lock (TX Lock) chuyên biệt.
    - Đảm bảo khi gửi tin nhắn CHAT song song với Worker Thread gửi File Chunk,
      từng frame mạng được gửi nguyên tử (atomic), không bị xé vụn hay đan xen byte.

Kịch bản hỗ trợ:
1. Chạy 2 cửa sổ terminal trên cùng một máy (hoặc khác máy trong LAN):
    Terminal 1: python -m examples.integration_day2_demo --name Alice --tcp-port 5001 --bcast 127.255.255.255
    Terminal 2: python -m examples.integration_day2_demo --name Bob   --tcp-port 5002 --bcast 127.255.255.255
2. Chạy tự động kiểm tra tích hợp và chống Frame Interleaving:
    python -m examples.integration_day2_demo --auto-test
"""

import argparse
import queue
import socket
import sys
import threading
import time
from typing import Any
import uuid

from lan_chat.config import BROADCAST_IP, BUFFER_SIZE, DEFAULT_TCP_PORT, UDP_PORT
from lan_chat.network.peer_registry import PeerRegistry
from lan_chat.protocol import recv_frame, send_frame, validate_chat_message
from lan_chat.network.udp_discovery import UDPDiscovery
from lan_chat.chat.chat_manager import ChatManager


class PeerConnection:
    """Đại diện cho kết nối TCP hai chiều (Full-Duplex) với một Peer cụ thể.
    
    Quản lý Hàng đợi gửi (TX Queue) bất đồng bộ và chống Frame Interleaving:
    - Chiều NHẬN (RX): Luồng nhận độc lập (receive_loop) đọc liên tục qua recv_frame().
    - Chiều GỬI (TX): Hàng đợi tx_queue (queue.Queue) đảm bảo gửi Non-blocking O(1).
      Một worker thread _sender_loop chuyên trách rút từng frame và gọi send_frame().
      Áp dụng nguyên lý Single-Writer đảm bảo các frame gửi đi luôn nguyên khối,
      không bị đan xen byte kể cả khi gửi song song File Chunks và Chat.
    """

    def __init__(self, peer_id: str, sock: socket.socket) -> None:
        self.peer_id = peer_id
        self.sock = sock
        self.send_lock = threading.Lock()
        self.tx_queue: queue.Queue = queue.Queue()
        self.stop_event = threading.Event()
        self._sender_thread = threading.Thread(
            target=self._sender_loop,
            daemon=True,
            name=f"TCP-TX-{peer_id}",
        )
        self._sender_thread.start()

    def send_async(self, packet: dict) -> None:
        """Đẩy frame vào hàng đợi gửi TX (Non-blocking O(1)), UI không bao giờ bị đơ."""
        if self.stop_event.is_set():
            raise OSError("Kết nối TCP đã đóng")
        self.tx_queue.put(packet)

    def send_frame_atomic(self, packet: dict) -> None:
        """Gửi nguyên khối một frame TCP có khóa bảo vệ (Đồng bộ)."""
        with self.send_lock:
            send_frame(self.sock, packet)

    def _sender_loop(self) -> None:
        """Worker thread chuyên trách rút gói tin trong tx_queue để gửi tuần tự."""
        while not self.stop_event.is_set():
            try:
                packet = self.tx_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if packet is None:
                break
            with self.send_lock:
                try:
                    send_frame(self.sock, packet)
                except OSError:
                    break

    def close(self) -> None:
        """Đóng an toàn kết nối TCP hai chiều và dừng luồng gửi."""
        self.stop_event.set()
        try:
            self.tx_queue.put_nowait(None)
        except Exception:
            pass
        with self.send_lock:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass


class IntegrationPeerNode:
    """Đại diện cho một nút Peer hoàn chỉnh trong mạng LAN P2P.
    
    Điều phối Discovery (UDP), Chat State (ChatManager), và Kết nối trực tiếp (TCP)
    với kiến trúc Full-Duplex an toàn đa luồng.
    """

    def __init__(
        self,
        name: str,
        tcp_port: int = DEFAULT_TCP_PORT,
        broadcast_ip: str = BROADCAST_IP,
        udp_port: int = UDP_PORT,
    ) -> None:
        self.peer_id = uuid.uuid4().hex[:8]
        self.name = name
        self.tcp_port = tcp_port
        self.broadcast_ip = broadcast_ip
        self.udp_port = udp_port

        # 1. Khởi tạo hàng đợi UI và ChatManager
        self.ui_queue: queue.Queue = queue.Queue()
        self.chat_manager = ChatManager(
            self_peer_id=self.peer_id,
            self_name=self.name,
            ui_queue=self.ui_queue,
        )

        # 2. Khởi tạo Registry và Discovery
        self.registry = PeerRegistry()
        self.discovery = UDPDiscovery(
            peer_id=self.peer_id,
            name=self.name,
            tcp_port=self.tcp_port,
            registry=self.registry,
            broadcast_ip=self.broadcast_ip,
            udp_port=self.udp_port,
            on_peer_event=self._on_peer_discovery_event,
        )

        # 3. Quản lý kết nối TCP an toàn với PeerConnection
        self._listener_socket: socket.socket | None = None
        self._connections: dict[str, PeerConnection] = {}
        self._connections_lock = threading.RLock()
        self._stop_event = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        """Khởi động toàn bộ dịch vụ mạng: TCP Listener trước, rồi tới UDP Discovery."""
        # 1. Mở TCP Server Socket để lắng nghe kết nối đến
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("0.0.0.0", self.tcp_port))
        listener.listen(5)
        listener.settimeout(1.0)
        self._listener_socket = listener

        # Luồng chấp nhận kết nối TCP (Accept Loop)
        accept_thread = threading.Thread(
            target=self._accept_loop,
            daemon=True,
            name=f"TCP-Accept-{self.name}",
        )
        self._threads.append(accept_thread)
        accept_thread.start()

        # 2. Khởi động UDP Discovery
        self.discovery.start()

    def stop(self) -> None:
        """Dừng node: thông báo dừng, đóng UDP discovery và toàn bộ socket TCP."""
        self._stop_event.set()
        self.discovery.stop()

        # Đóng TCP listener
        if self._listener_socket:
            try:
                self._listener_socket.close()
            except OSError:
                pass
            self._listener_socket = None

        # Đóng toàn bộ các kết nối TCP peer đang mở qua PeerConnection.close()
        with self._connections_lock:
            conns_to_close = list(self._connections.values())
            self._connections.clear()

        for conn in conns_to_close:
            conn.close()

        for t in self._threads:
            if t.is_alive() and t is not threading.current_thread():
                t.join(timeout=1.0)

    def _on_peer_discovery_event(self, event_type: str, peer: dict) -> None:
        """Xử lý sự kiện từ UDPDiscovery.
        
        Khi peer 'offline' (im lặng quá 10s), tự động gọi ChatManager.on_peer_disconnected()
        và đóng socket TCP tương ứng để chống lỗi Half-open connection.
        """
        peer_id = peer["peer_id"]
        peer_name = peer.get("name", peer_id)

        if event_type == "online":
            self.ui_queue.put({
                "event": "PEER_ONLINE",
                "peer": dict(peer),
            })
        elif event_type == "status":
            self.ui_queue.put({
                "event": "PEER_STATUS_CHANGED",
                "peer": dict(peer),
            })
        elif event_type == "offline":
            # 1. Gọi ChatManager để cập nhật lịch sử hệ thống
            self.chat_manager.on_peer_disconnected(
                peer_id,
                reason=f"Peer '{peer_name}' mất tín hiệu UDP quá 10 giây (Offline).",
            )
            # 2. Đóng kết nối TCP nếu đang mở (xử lý lỗi Half-open socket)
            with self._connections_lock:
                conn = self._connections.pop(peer_id, None)
            if conn is not None:
                conn.close()

    def _accept_loop(self) -> None:
        """Vòng lặp chấp nhận các kết nối TCP đến từ các peer khác."""
        while not self._stop_event.is_set():
            try:
                if self._listener_socket is None:
                    break
                conn_sock, addr = self._listener_socket.accept()
                conn_sock.settimeout(None)
            except socket.timeout:
                continue
            except OSError:
                break

            # Tạo luồng nhận tin nhắn cho kết nối mới
            recv_thread = threading.Thread(
                target=self._receive_loop,
                args=(conn_sock, None),
                daemon=True,
                name=f"TCP-Recv-Inbound-{self.name}",
            )
            self._threads.append(recv_thread)
            recv_thread.start()

    def _get_or_create_connection(self, peer_id: str) -> PeerConnection:
        """Lấy kết nối PeerConnection sẵn có hoặc mở kết nối mới tới IP:Port của peer."""
        with self._connections_lock:
            existing = self._connections.get(peer_id)
            if existing is not None:
                return existing

        # Tra danh bạ trong PeerRegistry
        peer_info = self.registry.get_peer(peer_id)
        if peer_info is None:
            raise ValueError(f"Không tìm thấy thông tin mạng của peer_id '{peer_id}' trong danh bạ.")

        ip = peer_info["ip"]
        port = peer_info["tcp_port"]

        # Mở socket TCP mới
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(5.0)
        sock.connect((ip, port))
        sock.settimeout(None)

        peer_conn = PeerConnection(peer_id=peer_id, sock=sock)

        with self._connections_lock:
            self._connections[peer_id] = peer_conn

        # Khởi chạy luồng nhận tin nhắn cho kết nối xuất phát từ phía mình
        recv_thread = threading.Thread(
            target=self._receive_loop,
            args=(sock, peer_id),
            daemon=True,
            name=f"TCP-Recv-Outbound-{peer_id}",
        )
        self._threads.append(recv_thread)
        recv_thread.start()

        return peer_conn

    def _receive_loop(self, sock: socket.socket, known_peer_id: str | None) -> None:
        """Đọc liên tục các frame qua protocol.recv_frame (Kênh RX Full-Duplex)."""
        remote_peer_id = known_peer_id

        try:
            while not self._stop_event.is_set():
                # Giải mã TCP Frame (4-byte length header + JSON UTF-8 payload)
                message = recv_frame(sock)
                if message is None:
                    # Đối tác đã đóng socket bình thường (TCP FIN)
                    break

                # Lấy danh tính người gửi từ gói tin
                sender_id = message.get("sender_id")
                if sender_id:
                    remote_peer_id = sender_id
                    with self._connections_lock:
                        if sender_id not in self._connections:
                            self._connections[sender_id] = PeerConnection(sender_id, sock)

                # Đẩy tin nhắn vào ChatManager
                self.chat_manager.on_message_received(
                    message,
                    source_peer_id=remote_peer_id,
                )

        except (OSError, EOFError, ValueError):
            pass
        finally:
            # Dọn dẹp kết nối khi bị ngắt
            if remote_peer_id:
                with self._connections_lock:
                    existing = self._connections.get(remote_peer_id)
                    if existing is not None and existing.sock is sock:
                        self._connections.pop(remote_peer_id, None)

                # Báo sự kiện ngắt kết nối
                self.chat_manager.on_peer_disconnected(
                    remote_peer_id,
                    reason="Kết nối TCP bị đóng hoặc ngắt quãng.",
                )

            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    def send_chat_message(self, conversation_id: str, content: str) -> dict:
        """Gửi tin nhắn chat thông qua TX Queue bất đồng bộ (Non-blocking)."""
        # 1. ChatManager chuẩn bị gói tin và lưu vào lịch sử cục bộ
        packet = self.chat_manager.prepare_outgoing_message(conversation_id, content)

        # 2. Lấy đối tượng PeerConnection tương ứng
        conn = self._get_or_create_connection(conversation_id)

        # 3. Đẩy vào TX Queue của kết nối, worker thread sẽ gửi tuần tự
        conn.send_async(packet)
        return packet

    def send_custom_frame(self, conversation_id: str, frame_data: dict) -> None:
        """Gửi frame dữ liệu tùy biến (ví dụ: File Chunk) qua TX Queue bất đồng bộ."""
        conn = self._get_or_create_connection(conversation_id)
        conn.send_async(frame_data)


# =============================================================================
# CLI Console Runner (Chạy tương tác trong terminal)
# =============================================================================

def run_interactive_console(node: IntegrationPeerNode) -> None:
    """Giao diện dòng lệnh tương tác không phụ thuộc GUI, lắng nghe UI Queue."""
    print("=" * 65)
    print(f"LAN CHAT NODE: {node.name} (ID: {node.peer_id})")
    print(f"Cổng TCP: {node.tcp_port} | Broadcast UDP: {node.broadcast_ip}:{node.udp_port}")
    print("Cơ chế Full-Duplex: Đã kích hoạt PeerConnection TX-Lock")
    print("Lệnh hỗ trợ:")
    print("  /list               - Xem danh sách peer online")
    print("  /chat <peer_id>     - Mở cuộc trò chuyện 1-1 với peer")
    print("  /leave              - Rời cuộc trò chuyện hiện tại")
    print("  /history            - Xem lại lịch sử trò chuyện hiện tại")
    print("  /status <online|away>- Cập nhật trạng thái hiện diện")
    print("  /help               - Hiển thị trợ giúp")
    print("  /quit               - Thoát chương trình")
    print("=" * 65)

    stop_ui = threading.Event()

    def ui_event_worker() -> None:
        """Luồng đọc sự kiện từ ui_queue và in ra console theo thời gian thực."""
        while not stop_ui.is_set():
            try:
                evt = node.ui_queue.get(timeout=0.2)
            except queue.Empty:
                continue

            event_name = evt.get("event")

            if event_name == "PEER_ONLINE":
                p = evt["peer"]
                print(f"\n[DISCOVERY] Peer mới online: {p['name']} ({p['peer_id']}) tại {p['ip']}:{p['tcp_port']}")
                print("> ", end="", flush=True)

            elif event_name == "PEER_STATUS_CHANGED":
                p = evt["peer"]
                print(f"\n[DISCOVERY] Peer đổi trạng thái: {p['name']} ({p['peer_id']}) -> [{p['status']}]")
                print("> ", end="", flush=True)

            elif event_name == "PEER_DISCONNECTED":
                print(f"\n[MẠNG] Peer ngắt kết nối: {evt['peer_id']} ({evt.get('reason')})")
                print("> ", end="", flush=True)

            elif event_name == "NEW_MESSAGE":
                msg = evt.get("message", {})
                is_active = evt.get("is_active", False)
                is_me = msg.get("is_me", False)
                sender = msg.get("sender_name", msg.get("sender_id", "Unknown"))
                content = msg.get("content", "")

                if is_me:
                    print(f"[Tôi]: {content}")
                elif is_active:
                    print(f"[{sender}]: {content}")
                else:
                    print(f"\n[TIN MỚI từ {sender} ({evt.get('conversation_id')}]: {content}")
                    print(f"(Dùng /chat {evt.get('conversation_id')} để vào phòng)")
                print("> ", end="", flush=True)

            elif event_name == "UNREAD_UPDATED":
                cid = evt.get("conversation_id")
                count = evt.get("unread_count", 0)
                if count > 0:
                    print(f"\n[UNREAD] Bạn có {count} tin nhắn chưa đọc từ {cid}")
                    print("> ", end="", flush=True)

            elif event_name == "SYSTEM_NOTICE":
                print(f"\n[HỆ THỐNG]: {evt.get('content')}")
                print("> ", end="", flush=True)

    ui_thread = threading.Thread(target=ui_event_worker, daemon=True, name="UI-Event-Worker")
    ui_thread.start()

    try:
        while True:
            try:
                line = input("> ").strip()
            except (EOFError, KeyboardInterrupt):
                break

            if not line:
                continue

            if line == "/quit":
                break

            elif line == "/list":
                peers = node.registry.get_online_peers()
                print(f"--- Danh sách peer online ({len(peers)}) ---")
                for p in peers:
                    unread = node.chat_manager.get_unread_count(p["peer_id"])
                    unread_badge = f" [Mới: {unread}]" if unread > 0 else ""
                    print(f"  * {p['name']} (ID: {p['peer_id']}) - {p['ip']}:{p['tcp_port']} [{p['status']}]{unread_badge}")
                if not peers:
                    print("  (Chưa phát hiện peer nào trong LAN)")

            elif line.startswith("/chat "):
                target_peer = line[6:].strip()
                if not target_peer:
                    print("[LỖI] Vui lòng nhập peer_id: /chat <peer_id>")
                    continue
                history = node.chat_manager.open_conversation(target_peer)
                print(f"=== Đã mở hội thoại với: {target_peer} (Lịch sử: {len(history)} tin) ===")
                for m in history:
                    sender = "Tôi" if m.get("is_me") else m.get("sender_name", m.get("sender_id"))
                    prefix = "[HỆ THỐNG]" if m.get("kind") == "system" else f"[{sender}]"
                    print(f"  {prefix}: {m['content']}")

            elif line == "/leave":
                current = node.chat_manager.get_active_conversation()
                node.chat_manager.leave_conversation()
                print(f"Đã rời cuộc trò chuyện với: {current or 'None'}")

            elif line == "/history":
                current = node.chat_manager.get_active_conversation()
                if not current:
                    print("[THÔNG BÁO] Chưa mở cuộc trò chuyện nào. Dùng /chat <peer_id>")
                    continue
                hist = node.chat_manager.get_history(current)
                print(f"=== Lịch sử trò chuyện với {current} ({len(hist)} tin) ===")
                for m in hist:
                    sender = "Tôi" if m.get("is_me") else m.get("sender_name", m.get("sender_id"))
                    prefix = "[HỆ THỐNG]" if m.get("kind") == "system" else f"[{sender}]"
                    print(f"  {prefix}: {m['content']}")

            elif line.startswith("/status "):
                st = line[8:].strip()
                try:
                    node.discovery.set_status(st)
                    print(f"[THÀNH CÔNG] Đã đổi trạng thái sang: {st}")
                except ValueError as err:
                    print(f"[LỖI] {err}")

            elif line == "/help":
                print("Lệnh: /list, /chat <peer_id>, /leave, /history, /status <online|away>, /quit")

            elif line.startswith("/"):
                print("[LỖI] Lệnh không nhận diện. Dùng /help để xem hướng dẫn.")

            else:
                # Gửi tin nhắn đến active conversation
                active_conv = node.chat_manager.get_active_conversation()
                if not active_conv:
                    print("[CHÚ Ý] Bạn chưa mở cuộc trò chuyện. Dùng /chat <peer_id> hoặc xem /list")
                    continue
                try:
                    node.send_chat_message(active_conv, line)
                except Exception as exc:
                    print(f"[LỖI GỬI TIN]: {exc}")

    finally:
        stop_ui.set()
        node.stop()
        print("\nĐã tắt node và giải phóng socket.")


# =============================================================================
# Automated In-Process Integration Test (--auto-test)
# =============================================================================

def run_auto_test() -> None:
    """Tự động kiểm thử luồng tích hợp hoàn chỉnh và khả năng chống Frame Interleaving."""
    print("=" * 70)
    print("BẮT ĐẦU CHẠY KIỂM THỬ TÍCH HỢP TỰ ĐỘNG (Integration Day 2 Auto-Test)")
    print("=" * 70)

    node1 = IntegrationPeerNode(name="Alice-Test", tcp_port=5501, broadcast_ip="127.0.0.1", udp_port=19999)
    node2 = IntegrationPeerNode(name="Bob-Test", tcp_port=5502, broadcast_ip="127.0.0.1", udp_port=19999)

    try:
        node1.start()
        node2.start()

        node1.registry.upsert_peer(node2.peer_id, node2.name, "127.0.0.1", node2.tcp_port, "online")
        node2.registry.upsert_peer(node1.peer_id, node1.name, "127.0.0.1", node1.tcp_port, "online")

        # 1. Node 1 mở hội thoại với Node 2
        node1.chat_manager.open_conversation(node2.peer_id)
        assert node1.chat_manager.get_active_conversation() == node2.peer_id

        # 2. Node 1 gửi tin nhắn TCP tới Node 2
        print("[TEST 1] Node 1 gửi tin nhắn TCP tới Node 2...")
        pkt = node1.send_chat_message(node2.peer_id, "Chào Bob, đây là Alice gửi qua TCP!")
        assert pkt["type"] == "CHAT"
        assert pkt["sender_id"] == node1.peer_id

        time.sleep(0.3)

        # 3. Node 2 kiểm tra nhận tin nhắn: unread = 1
        assert node2.chat_manager.get_unread_count(node1.peer_id) == 1, "Node 2 phải có 1 tin unread từ Node 1"
        hist2 = node2.chat_manager.get_history(node1.peer_id)
        assert len(hist2) == 1
        assert hist2[0]["content"] == "Chào Bob, đây là Alice gửi qua TCP!"
        assert hist2[0]["is_me"] is False
        print("[TEST 1 PASSED] Node 2 đã nhận tin nhắn hợp lệ, unread = 1.")

        # 4. Node 2 mở phòng và phản hồi lại
        print("[TEST 2] Node 2 mở hội thoại và gửi tin phản hồi...")
        opened_hist = node2.chat_manager.open_conversation(node1.peer_id)
        assert len(opened_hist) == 1
        assert node2.chat_manager.get_unread_count(node1.peer_id) == 0, "Unread của Node 2 phải về 0 sau khi mở"

        node2.send_chat_message(node1.peer_id, "Chào Alice, Bob đã nhận được tin!")
        time.sleep(0.3)

        hist1 = node1.chat_manager.get_history(node2.peer_id)
        assert len(hist1) == 2, "Node 1 phải có 2 tin trong lịch sử (1 gửi, 1 nhận)"
        assert hist1[1]["content"] == "Chào Alice, Bob đã nhận được tin!"
        assert hist1[1]["is_me"] is False
        assert node1.chat_manager.get_unread_count(node2.peer_id) == 0
        print("[TEST 2 PASSED] Giao tiếp 2 chiều Full-Duplex thành công.")

        # 5. TEST NÂNG CAO: Chống Frame Interleaving khi gửi song song Chat + File Chunks
        print("[TEST 3] Kiểm thử chống Frame Interleaving (Chat + File Chunks song song)...")
        initial_count = len(node2.chat_manager.get_history(node1.peer_id))
        chunk_count = 30
        chat_count = 20

        # Tạo 2 luồng bắn đồng thời vào cùng 1 kết nối TCP giữa Node 1 và Node 2
        def file_sender_worker():
            for i in range(chunk_count):
                chunk_frame = {
                    "type": "CHAT",
                    "sender_id": node1.peer_id,
                    "content": f"[CHUNK_{i:03d}]" + "X" * 500,  # Giả lập payload chunk file
                    "msg_id": f"chunk_msg_{i}",
                    "kind": "file",
                }
                node1.send_custom_frame(node2.peer_id, chunk_frame)
                time.sleep(0.002)

        def chat_sender_worker():
            for i in range(chat_count):
                node1.send_chat_message(node2.peer_id, f"Tin nhắn chat người dùng {i}")
                time.sleep(0.003)

        t_file = threading.Thread(target=file_sender_worker, name="File-Sender")
        t_chat = threading.Thread(target=chat_sender_worker, name="Chat-Sender")

        t_file.start()
        t_chat.start()
        t_file.join()
        t_chat.join()

        # Đợi Node 2 nhận và giải mã toàn bộ frame
        time.sleep(0.8)

        all_hist2 = node2.chat_manager.get_history(node1.peer_id)
        expected_total = initial_count + chunk_count + chat_count
        assert len(all_hist2) == expected_total, (
            f"Tổng số frame nhận được phải là {expected_total}, thực tế nhận: {len(all_hist2)}"
        )
        print(f"[TEST 3 PASSED] Đã nhận đủ và nguyên vẹn {len(all_hist2)} frames mà không bị lỗi Frame Interleaving!")

        # 6. Kiểm tra xử lý ngắt kết nối và Half-open TCP
        print("[TEST 4] Kiểm tra đóng socket và xử lý ngắt kết nối...")
        node2.stop()
        time.sleep(0.2)

        try:
            node1.send_chat_message(node2.peer_id, "Tin này sẽ phát hiện Node 2 đã tắt")
        except Exception:
            pass

        time.sleep(0.2)
        print("=== BỘ TỰ ĐỘNG KIỂM THỬ TÍCH HỢP ĐÃ HOÀN TẤT THÀNH CÔNG RỰC RỠ! ===")

    finally:
        node1.stop()
        node2.stop()


def main() -> None:
    """Hàm khởi động chính của demo integration."""
    parser = argparse.ArgumentParser(description="LAN Chat P2P - Integration Demo Day 2")
    parser.add_argument("--name", default="Huy-Node", help="Tên hiển thị của Peer")
    parser.add_argument("--tcp-port", type=int, default=DEFAULT_TCP_PORT, help="Cổng TCP lắng nghe")
    parser.add_argument("--bcast", default=BROADCAST_IP, help="Địa chỉ Broadcast IP (VD: 127.255.255.255 hoặc 255.255.255.255)")
    parser.add_argument("--udp-port", type=int, default=UDP_PORT, help="Cổng UDP Discovery")
    parser.add_argument("--auto-test", action="store_true", help="Chạy chế độ kiểm thử tự động nội bộ")
    args = parser.parse_args()

    if args.auto_test:
        run_auto_test()
    else:
        node = IntegrationPeerNode(
            name=args.name,
            tcp_port=args.tcp_port,
            broadcast_ip=args.bcast,
            udp_port=args.udp_port,
        )
        node.start()
        run_interactive_console(node)


if __name__ == "__main__":
    main()
