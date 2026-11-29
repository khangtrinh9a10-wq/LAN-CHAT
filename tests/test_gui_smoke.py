"""Smoke test Qt với các peer thật trên TCP localhost."""

from importlib.util import find_spec
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

HAS_QT = find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from lan_chat.ui.gui import MainWindow, PeerPicker
    from lan_chat.ui.gui_backend import GuiBackend
    from lan_chat.ui.gui_theme import apply_theme


@unittest.skipUnless(HAS_QT, "Cần cài PySide6 để chạy smoke test")
class DesktopSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        if fonts := os.environ.get("WINDIR"):
            os.environ.setdefault("QT_QPA_FONTDIR", str(Path(fonts) / "Fonts"))
        cls.qt = QApplication.instance() or QApplication([])
        apply_theme(cls.qt)
        cls.qt.setQuitOnLastWindowClosed(False)

    def wait(self, predicate, description, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.qt.processEvents()
            if predicate():
                return
            QTest.qWait(15)
        self.fail(description)

    def make_peer(self, name, *, profile_dir=None, port=None):
        if port is None:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
        backend = GuiBackend(name, port, "127.0.0.1", str(self.root / name),
                             profile_dir=profile_dir)
        backend.chat.discovery.udp_port = self.udp_port
        window = MainWindow(backend)
        self.windows.append(window)
        window.show()
        backend.start()
        self.wait(lambda: window._ready, f"Peer không khởi động: {name}")
        return window

    def pick(self, widget, key):
        item = next(widget.item(i) for i in range(widget.count())
                    if widget.item(i).data(Qt.ItemDataRole.UserRole) == key)
        widget.scrollToItem(item)
        point = widget.visualItemRect(item).center()
        QTest.mouseClick(widget.viewport(), Qt.MouseButton.LeftButton, pos=point)

    def room_picker(self, host, create):
        (host.create_button if create else host.add_button).click()
        dialog = host.findChild(PeerPicker)
        self.assertIsNotNone(dialog)
        if create:
            dialog.name.setText("Đồ án mạng")
        for i in range(dialog.peers.count()):
            dialog.peers.item(i).setCheckState(Qt.CheckState.Checked)
        self.assertTrue(dialog.accept_button.isEnabled())
        dialog.accept_button.click()

    def run_with_peers(self, test):
        with tempfile.TemporaryDirectory() as directory:
            self.root = Path(directory)
            self.windows = []
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
                udp.bind(("127.0.0.1", 0))
                self.udp_port = udp.getsockname()[1]
            try:
                test()
            finally:
                for window in self.windows:
                    window.close()
                self.wait(lambda: all(not w.isVisible() for w in self.windows),
                          "Các worker không dừng khi đóng cửa sổ", timeout=12)

    def test_desktop_flow_with_three_live_peers(self):
        self.run_with_peers(self.run_flow)

    def test_stable_identity_presence_and_reconnect_after_restart(self):
        self.run_with_peers(self.run_restart_flow)

    def test_typing_read_receipts_drop_preview_and_retry(self):
        self.run_with_peers(self.run_ux_flow)

    def test_purple_layout_filters_composer_and_information_drawer(self):
        self.run_with_peers(self.run_design_flow)

    def run_design_flow(self):
        from lan_chat.protocol import encode_discovery_hello
        from PySide6.QtCore import QSize
        a, b, c = [self.make_peer(name) for name in ("Khang", "Huy", "Lâm")]
        for receiver in (a, b, c):
            for sender in (a, b, c):
                if receiver is not sender:
                    receiver.chat.discovery._handle_packet(encode_discovery_hello(
                        sender.chat.peer_id, sender.chat.name, sender.chat.port), "127.0.0.1")
        self.wait(lambda: all(len(w.online) == 2 for w in (a, b, c)), "Thiếu peer thiết kế")
        self.pick(b.peer_list, ("peer", a.chat.peer_id))
        self.wait(lambda: b.active == ("peer", a.chat.peer_id) and not b._busy, "Chưa kết nối")
        b.composer.setPlainText("Mình đã kiểm tra kết nối, mọi thứ hoạt động tốt.")
        b.send_button.click()
        self.wait(lambda: a.unread.get(b.chat.peer_id) == 1, "Unread chưa cập nhật")
        self.assertEqual(a.unread_total.text(), "(1)")
        a.filter_buttons["unread"].click()
        private = [a.peer_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(a.peer_list.count())]
        self.assertIn(("peer", b.chat.peer_id), private)
        self.assertNotIn(("peer", c.chat.peer_id), private)
        a.filter_buttons["all"].click()
        self.room_picker(a, True)
        self.wait(lambda: a.active and a.active[0] == "group" and not a._busy, "Chưa tạo nhóm thiết kế")
        group = a.active
        self.wait(lambda: all(group[1] in w.rooms for w in (b, c)), "Thiếu thành viên")
        self.pick(b.group_list, group)
        self.wait(lambda: b.active == group and not b._busy, "Chưa mở nhóm")
        for text in ("Mình vừa cập nhật giao diện mới.",
                     "Tông tím này dễ nhìn. Các kết nối vẫn hoạt động bình thường."):
            b.composer.setPlainText(text)
            b.send_button.click()
            self.wait(lambda text=text: any(m.get("content") == text for m in a._rendered), "Thiếu tin nhóm")
        a.composer.setPlainText("Mình sẽ gửi bản báo cáo vào nhóm nhé.")
        a.send_button.click()
        self.wait(lambda: any(m.get("is_me") or m.get("is_self") or m.get("sender_id") == a.chat.peer_id
                             for m in a._rendered), "Thiếu tin gửi")
        file = self.root / "Bao_cao_LAN_Chat.pdf"
        file.write_bytes(b"LAN CHAT transfer test")
        b.backend.submit("Chia sẻ tệp", b.chat.share_file, str(file), conversation=group)
        self.wait(lambda: any(e["event"] == "FILE_OFFER" and key in a._file_cards
                              for key, e in a.transfers.items()), "Thiếu file card")
        a.composer.setPlainText("Nháp được giữ khi thay đổi kích thước")
        draft = a.composer.toPlainText()
        a.composer.setPlainText("\n".join(["Dòng nhập"] * 5))
        self.qt.processEvents()
        self.assertGreater(a.composer.height(), 48)
        self.assertLessEqual(a.composer.height(), 136)
        a.composer.setPlainText(draft)
        a.filter_buttons["groups"].click()
        self.assertFalse(a.peer_list.isVisible())
        a.filter_buttons["all"].click()
        a.search.setText("không có hội thoại")
        self.assertFalse(any(a.peer_list.item(i).data(Qt.ItemDataRole.UserRole)
                             for i in range(a.peer_list.count())))
        a.search.clear()
        a.toast.hide()
        a.banner.hide()
        capture = os.environ.get("LAN_CHAT_DESIGN_CAPTURE_DIR")
        for width in (1280, 1024, 820, 680):
            a.resize(width, 800 if width == 1280 else 600)
            QTest.qWait(80)
            self.qt.processEvents()
            self.assertLessEqual(a.width(), width)
            self.assertGreater(a.timeline.width(), 250)
            self.assertEqual(a.composer.toPlainText(), draft)
            if capture:
                a.timeline.verticalScrollBar().setValue(a.timeline.verticalScrollBar().maximum())
                self.qt.processEvents()
                folder = Path(capture)
                folder.mkdir(parents=True, exist_ok=True)
                a.grab().save(str(folder / f"lan-chat-{width}.png"))
        width = a.width()
        a.info_button.click()
        self.wait(a.information_dialog.isVisible, "Panel thông tin chưa mở dạng dialog")
        self.assertEqual(a.width(), width)
        a.information_dialog.close()
        self.qt.processEvents()
        a.resize(1280, 800)
        a.info_button.click()
        self.wait(a.information.isVisible, "Không mở lại được panel thông tin")
        self.assertFalse(a.information_dialog.isVisible())
        self.assertIs(a.information.parentWidget(), a.splitter)
        self.assertTrue(all(control.accessibleName() for control in a.nav_buttons.values()))
        self.assertNotEqual(a.nav_buttons["Messages"].icon().pixmap(QSize(24, 24)).toImage(),
                            a.nav_buttons["Notifications"].icon().pixmap(QSize(24, 24)).toImage())

    def run_ux_flow(self):
        from PySide6.QtCore import QMimeData, QPoint, QPointF, QUrl
        from PySide6.QtGui import QDragEnterEvent, QDropEvent, QImage
        from lan_chat.transfer.file_transfer import FileTransferError
        from lan_chat.protocol import encode_discovery_hello

        a, b, c = [self.make_peer(name) for name in ("An", "Bình", "Chi")]
        an, binh = a.chat.peer_id, b.chat.peer_id
        for receiver in (a, b, c):
            for sender in (a, b, c):
                if receiver is not sender:
                    receiver.chat.discovery._handle_packet(encode_discovery_hello(
                        sender.chat.peer_id, sender.chat.name, sender.chat.port), "127.0.0.1")
        self.wait(lambda: len(a.online) == len(b.online) == len(c.online) == 2, "Thiếu peer UX")
        self.pick(a.peer_list, ("peer", binh))
        self.wait(lambda: binh in a.connected and not a._busy, "Chưa kết nối riêng")
        self.pick(b.peer_list, ("peer", an))
        self.wait(lambda: b.selected == ("peer", an) and not b._busy, "Chưa chọn phòng nhận")
        self.qt.setActiveWindow(a)
        a.composer.setFocus()
        a.composer.setPlainText("Đang gõ thử")
        a._activity_tick()
        self.wait(lambda: "đang soạn" in b.typing_label.text(), "Không hiện typing từ TCP")
        a.composer.clear()
        a._activity_tick()
        self.wait(lambda: not b.typing_label.text(), "Không tắt typing khi xóa nội dung")
        a.composer.setPlainText("Tin cần xác nhận đã xem")
        self.wait(a.send_button.isEnabled, "Chưa cho gửi")
        a.send_button.click()
        self.wait(lambda: any(row["content"] == "Tin cần xác nhận đã xem" for row in b._rendered), "Chưa nhận tin")
        packet = next(row for row in a.chat.chat_manager.get_history(binh) if row["kind"] == "text")
        self.assertNotIn("read_by", packet)
        self.qt.setActiveWindow(b)
        self.wait(b.isActiveWindow, "Cửa sổ nhận chưa hoạt động")
        b._activity_tick()
        self.wait(lambda: binh in a.chat.chat_manager.get_history(binh)[0].get("read_by", []), "Thiếu ACK đã xem")
        self.wait(lambda: any("Đã xem" in widget.text() for widget, _ in a._tx_labels.values()), "GUI chưa hiện đã xem")

        image_path = self.root / "ảnh kéo thả.png"
        image = QImage(80, 50, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.cyan)
        self.assertTrue(image.save(str(image_path)))
        self.qt.setActiveWindow(a)
        a.composer.setPlainText("Nháp vẫn giữ khi thả tệp")
        self.wait(a.pick_button.isEnabled, "Chưa cho đính kèm")
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(image_path))])
        enter = QDragEnterEvent(QPoint(10, 10), Qt.DropAction.CopyAction, mime,
                                Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        self.qt.sendEvent(a.composer.viewport(), enter)
        self.assertTrue(enter.isAccepted())
        drop = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, mime,
                          Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        self.qt.sendEvent(a.composer.viewport(), drop)
        self.assertTrue(drop.isAccepted())
        self.wait(lambda: any(e["event"] == "FILE_OFFER" for e in b.transfers.values()), "Kéo thả chưa chia sẻ tệp")
        key = next(key for key, e in b.transfers.items() if e["event"] == "FILE_OFFER")
        self.wait(lambda: any(card.preview.isVisible() for card in a._file_cards.values()), "Chưa xem trước ảnh gửi")
        with patch.object(b.chat.file_manager, "fetch_file", side_effect=FileTransferError("Lỗi mạng kiểm thử")):
            b._transfer_action(key)
            self.wait(lambda: b.transfers[key]["event"] == "FILE_ERROR", "Chưa hiển thị tải lỗi")
        self.assertEqual(b.transfers[key]["card"].action.text(), "Tải lại")
        original_metadata = dict(b.transfers[key]["metadata"])
        changed_metadata = dict(original_metadata, sender_port=1)
        b.chat._offer_file(changed_metadata, "An", 0)
        self.wait(lambda: b.transfers[key]["metadata"]["sender_port"] == 1, "GUI chưa cập nhật endpoint")
        self.assertEqual(b.transfers[key]["event"], "FILE_ERROR")
        self.assertEqual(b.transfers[key]["card"].action.text(), "Tải lại")
        b.chat._offer_file(original_metadata, "An", 0)
        self.wait(lambda: b.transfers[key]["metadata"] == original_metadata, "GUI chưa phục hồi endpoint")
        b.transfers[key]["card"].action.click()
        self.wait(lambda: b.transfers[key]["event"] == "FILE_COMPLETE", "Tải lại không thành công")
        self.wait(lambda: any(card.preview.isVisible() for card in b._file_cards.values()), "Chưa xem trước ảnh đã kiểm SHA-256")
        self.assertEqual(Path(b.transfers[key]["path"]).read_bytes(), image_path.read_bytes())
        self.assertEqual(a.composer.toPlainText(), "Nháp vẫn giữ khi thả tệp")

        self.qt.setActiveWindow(a)
        self.room_picker(a, True)
        self.wait(lambda: a.active is not None and a.active[0] == "group" and not a._busy, "Chưa tạo nhóm UX")
        group = a.active
        self.wait(lambda: group[1] in b.rooms and len(b.rooms[group[1]]["members"]) == 3, "Thiếu thành viên nhóm")
        self.pick(b.group_list, group)
        self.wait(lambda: b.active == group and not b._busy, "Chưa mở nhóm ở bên nhận")
        self.qt.setActiveWindow(a)
        a.composer.setFocus()
        a.composer.setPlainText("Tin nhóm cần xác nhận")
        a._activity_tick()
        self.wait(lambda: "đang soạn" in b.typing_label.text(), "Thiếu typing trong nhóm")
        self.wait(a.send_button.isEnabled, "Chưa gửi được tin nhóm")
        a.send_button.click()
        self.wait(lambda: any(row.get("content") == "Tin nhóm cần xác nhận" for row in b._rendered), "Thiếu tin nhóm")
        self.qt.setActiveWindow(b)
        b._activity_tick()
        room = a.chat.group_manager.get_room(group[1])
        self.wait(lambda: any(binh in row.get("read_by", []) for row in room.snapshot()["history"]), "Thiếu ACK nhóm")
        self.wait(lambda: any("Đã xem: 1" in widget.text() for widget, _ in a._tx_labels.values()), "Thiếu số người xem nhóm")
        row = next(row for row in room.snapshot()["history"] if row.get("content") == "Tin nhóm cần xác nhận")
        self.assertEqual(row["read_by"], [binh])

    def test_private_history_recovers_over_tcp_after_database_loss(self):
        self.run_with_peers(self.run_history_recovery)

    def run_history_recovery(self):
        from lan_chat.protocol import encode_discovery_hello

        profile = self.root / "profile-b"
        a = self.make_peer("An", profile_dir=self.root / "profile-a")
        b = self.make_peer("Bình", profile_dir=profile)
        an, binh = a.chat.peer_id, b.chat.peer_id

        def hello(receiver, sender):
            receiver.chat.discovery._handle_packet(encode_discovery_hello(
                sender.chat.peer_id, sender.chat.name, sender.chat.port), "127.0.0.1")

        hello(a, b)
        hello(b, a)
        self.wait(lambda: binh in a.online and an in b.online, "Thiếu peer ban đầu")
        self.pick(a.peer_list, ("peer", binh))
        self.wait(lambda: binh in a.connected and not a._busy, "Chưa kết nối")
        content = "Khôi phục cuộc trò chuyện từ máy bên kia"
        a.composer.setPlainText(content)
        self.wait(a.send_button.isEnabled, "Chưa cho phép gửi tin")
        a.send_button.click()
        self.wait(lambda: any(row["content"] == content for row in
                              b.chat.chat_manager.get_history(an)), "Peer chưa nhận tin")
        a.composer.setPlainText("Nháp vẫn đang gõ")
        b.close()
        self.wait(lambda: not b.isVisible() and binh not in a.connected, "Chưa đóng peer cũ")
        (profile / "history.db").unlink()
        new = self.make_peer("Bình", profile_dir=profile)
        self.assertEqual(new.chat.peer_id, binh)
        self.assertEqual(new.chat.chat_manager.get_history(an), [])
        hello(a, new)
        hello(new, a)
        self.wait(a.reconnect_button.isEnabled, "Chưa bật reconnect")
        a.reconnect_button.click()
        self.wait(lambda: len(new.chat.chat_manager.get_history(an)) > 0, "Chưa đồng bộ lịch sử TCP")
        self.wait(lambda: any(new.peer_list.item(i).data(Qt.ItemDataRole.UserRole) == ("peer", an)
                              for i in range(new.peer_list.count())), "Thiếu hội thoại đã khôi phục")
        self.assertEqual(new.chat.chat_manager.get_unread_count(an), 0)
        self.pick(new.peer_list, ("peer", an))
        self.wait(lambda: any(row["content"] == content for row in new._rendered),
                  "GUI chưa hiển thị lịch sử vừa đồng bộ")
        self.assertEqual(a.composer.toPlainText(), "Nháp vẫn đang gõ")
        self.assertEqual(a.selected, ("peer", binh))

    def run_restart_flow(self):
        from lan_chat.protocol import encode_discovery_hello

        profile = self.root / "profile-b"
        a = self.make_peer("An", profile_dir=self.root / "profile-a")
        b = self.make_peer("Bình", profile_dir=profile)
        c = self.make_peer("Bình", profile_dir=self.root / "profile-c")
        an, binh, other = (window.chat.peer_id for window in (a, b, c))
        self.assertNotEqual(binh, other)

        def hello(window, peer, ip="127.0.0.1", status="online"):
            data = encode_discovery_hello(peer.chat.peer_id, peer.chat.name, peer.chat.port, status)
            window.chat.discovery._handle_packet(data, ip)

        def expire_b():
            registry = a.chat.registry
            with registry._lock:
                registry._peers[binh]["last_seen"] -= 11
            for peer in registry.remove_expired_peers():
                a.chat._on_peer_event("offline", peer)

        def rows():
            return [a.peer_list.item(index).data(Qt.ItemDataRole.UserRole)
                    for index in range(a.peer_list.count())]

        hello(a, b)
        hello(a, c)
        hello(b, a)
        self.wait(lambda: ("peer", binh) in rows() and ("peer", other) in rows(), "Thiếu peer trùng tên")
        self.pick(a.peer_list, ("peer", binh))
        self.wait(lambda: binh in a.connected and not a._busy, "Không mở được kết nối ban đầu")
        a.composer.setPlainText("Lịch sử được giữ sau khi peer restart")
        self.wait(a.send_button.isEnabled, "Chưa gửi được vào hội thoại")
        a.send_button.click()
        self.wait(lambda: any(m["content"] == "Lịch sử được giữ sau khi peer restart"
                              for m in a._rendered), "Thiếu lịch sử trước restart")
        a.composer.setPlainText("Nháp cho Bình")
        for _ in range(10):
            expire_b()
            self.wait(lambda: binh not in a.online, "Chưa chuyển Offline")
            self.assertEqual(rows().count(("peer", binh)), 1)
            self.assertIn(binh, a.connected)  # UDP hết hạn không đóng TCP sống.
            for _ in range(4):
                hello(a, b, "127.0.0.2", "away")
            self.wait(lambda: binh in a.online and a.peers[binh]["status"] == "away", "Chưa cập nhật Away")
            self.assertEqual(a.chat.registry.get_peer(binh)["ip"], "127.0.0.2")
            hello(a, b)
            self.wait(lambda: a.peers[binh]["status"] == "online", "Chưa chuyển Online")
        self.assertEqual(rows().count(("peer", binh)), 1)
        self.assertEqual(rows().count(("peer", other)), 1)
        self.assertEqual(a.composer.toPlainText(), "Nháp cho Bình")
        b.close()
        self.wait(lambda: not b.isVisible() and binh not in a.connected, "Peer cũ chưa dừng")
        expire_b()
        self.wait(lambda: binh not in a.online, "Peer cũ chưa hết hạn")
        self.assertFalse(a.reconnect_button.isEnabled())
        with socket.socket() as old_port:
            old_port.bind(("127.0.0.1", b.chat.port))
            new = self.make_peer("Bình", profile_dir=profile)
        self.assertNotEqual(new.chat.port, b.chat.port)
        self.assertEqual(new.chat.peer_id, binh)
        self.wait(lambda: binh not in a.connected, "Session cũ chưa đóng")
        self.wait(lambda: any(new.peer_list.item(i).data(Qt.ItemDataRole.UserRole) == ("peer", an)
                              for i in range(new.peer_list.count())), "Thiếu hội thoại đã lưu khi offline")
        self.pick(new.peer_list, ("peer", an))
        self.wait(lambda: any(m["content"] == "Lịch sử được giữ sau khi peer restart"
                              for m in new._rendered), "Máy vừa restart không khôi phục lịch sử SQLite")
        self.assertNotIn(an, new.online)

        hello(a, new)
        hello(new, a)
        self.wait(a.reconnect_button.isEnabled, "Không cho kết nối lại khi peer trở lại")
        self.assertEqual(a.chat.registry.get_peer(binh)["tcp_port"], new.chat.port)
        self.assertEqual(rows().count(("peer", binh)), 1)

        blocked = threading.Event()
        release = threading.Event()
        from lan_chat.app import connect_to_peer

        def slow_connect(*args):
            blocked.set()
            if not release.wait(3):
                raise TimeoutError("Test chưa giải phóng kết nối")
            raise ConnectionRefusedError("Kiểm thử lỗi mạng")

        with patch("lan_chat.app.connect_to_peer", side_effect=slow_connect):
            a.reconnect_button.click()
            try:
                self.wait(lambda: blocked.is_set() and "Đang kết nối" in a.subtitle.text(),
                          "Qt không cập nhật trong lúc connect() đang chờ")
                a.composer.insertPlainText(" thêm")
                self.assertIn(" thêm", a.composer.toPlainText())
            finally:
                release.set()
            self.wait(lambda: "thất bại" in a.banner_text.text() and not a._busy,
                      "Thiếu trạng thái thất bại")
        with patch("lan_chat.app.connect_to_peer", wraps=connect_to_peer) as connection:
            a.reconnect_button.click()
            self.wait(lambda: binh in a.connected and not a._busy, "TCP mới không kết nối được")
            self.assertEqual(connection.call_args.args, ("127.0.0.1", new.chat.port))
        self.assertIn("Nháp cho Bình", a.composer.toPlainText())
        self.assertTrue(any(m["content"] == "Lịch sử được giữ sau khi peer restart" for m in a._rendered))
        self.assertEqual(a.selected, ("peer", binh))

    def run_flow(self):
        a, b, c = [self.make_peer(name) for name in ("An", "Bình", "Chi")]
        an, binh, chi = [window.chat.peer_id for window in (a, b, c)]
        # Windows không phân phối unicast cùng UDP port cho cả ba process trên
        # cùng một máy. Nạp địa chỉ listener thật để kiểm tra GUI và TCP cục bộ.
        for window in self.windows:
            for other in self.windows:
                if window is not other:
                    window.chat.registry.upsert_peer(other.chat.peer_id, other.chat.name,
                                                     "127.0.0.1", other.chat.port)
        self.wait(lambda: all(len(w.online) == 2 for w in self.windows), "Thiếu peer trong sidebar")
        self.pick(a.peer_list, ("peer", binh))
        self.wait(lambda: a.active == ("peer", binh), "An không mở được chat riêng")
        self.wait(lambda: an in b.connected, "Bình không có kết nối TCP")
        self.pick(b.peer_list, ("peer", an))
        self.wait(lambda: b.active == ("peer", an), "Bình không mở được chat riêng")
        a.composer.setPlainText("Tôi đang gõ dở")
        b.composer.setPlainText("Chào An qua TCP")
        b.send_button.click()
        self.wait(lambda: any(m["content"] == "Chào An qua TCP" for m in a._rendered),
                  "Tin riêng chưa hiển thị")
        self.assertEqual(a.composer.toPlainText(), "Tôi đang gõ dở")
        self.wait(lambda: any("Đã gửi TCP" in widget.text() for widget, _ in b._tx_labels.values()),
                  "Bubble chưa hiển thị kết quả ghi TCP")
        self.assertEqual(a.chat.chat_manager.get_unread_count(binh), 0)
        b.backend.submit("Gửi liên tiếp", lambda: [b.chat.send_chat(f"Tin liên tiếp {i}") for i in range(3)])
        self.wait(lambda: sum(m["content"].startswith("Tin liên tiếp") for m in a._rendered) == 3,
                  "Hàng đợi mất tin khi đang đọc")
        self.assertEqual(a.chat.chat_manager.get_unread_count(binh), 0)
        self.wait(lambda: not a.unread.get(binh), "Phòng đang xem vẫn hiện badge unread")
        self.pick(c.peer_list, ("peer", binh))
        self.wait(lambda: c.active == ("peer", binh) and chi in b.connected and not c._busy,
                  "Peer thứ ba bị từ chối khi Bình đang chat với An")
        self.assertEqual(b.chat.chat_manager.get_active_conversation(), an)
        self.pick(c.peer_list, ("peer", an))
        self.wait(lambda: all(len(w.connected) == 2 for w in self.windows),
                  "Ba peer không giữ đủ các kết nối riêng đồng thời")
        self.assertEqual(a.chat.chat_manager.get_active_conversation(), binh)

        # Rời socket nhưng vẫn xem lịch sử; remote kết nối lại không được tăng unread.
        a.composer.setPlainText("Nháp qua lần kết nối lại")
        b.backend.submit("Ngắt để kết nối lại", b.chat.leave, an)
        self.wait(lambda: binh not in a.connected and not b._busy, "Socket cũ chưa đóng")
        self.pick(b.peer_list, ("peer", an))
        self.wait(lambda: binh in a.connected and b.active == ("peer", an) and not b._busy,
                  "Không kết nối lại từ phía remote")
        b.composer.setPlainText("Tin sau khi kết nối lại")
        b.send_button.click()
        self.wait(lambda: any(m["content"] == "Tin sau khi kết nối lại" for m in a._rendered),
                  "Không nhận tin sau khi kết nối lại")
        self.assertEqual(a.chat.chat_manager.get_unread_count(binh), 0)
        self.assertEqual(a.composer.toPlainText(), "Nháp qua lần kết nối lại")
        a.composer.setPlainText("Tôi đang gõ dở")

        a.back_button.click()
        self.wait(lambda: a.selected is None and a.active is None and not a._busy,
                  "Về sảnh không hoạt động như /back")
        self.assertEqual(len(a.connected), 2)
        b.composer.setPlainText("Tin khi An ở sảnh")
        b.send_button.click()
        self.wait(lambda: a.unread.get(binh) == 1, "Ở sảnh phải tăng unread")
        self.pick(a.peer_list, ("peer", binh))
        self.wait(lambda: a.active == ("peer", binh) and not a.unread.get(binh),
                  "Mở lại sau /back không reset unread")
        self.assertEqual(a.composer.toPlainText(), "Tôi đang gõ dở")

        a.status_box.setCurrentIndex(1)
        a.status_box.activated.emit(1)
        self.wait(lambda: a.chat.discovery._get_status() == "away" and not a._busy,
                  "Đổi trạng thái GUI không gọi API CLI")


        self.pick(a.peer_list, ("peer", chi))
        self.wait(lambda: a.active == ("peer", chi), "Không chuyển được sang Chi")
        b.composer.setPlainText("Bình gửi từ hội thoại nền")
        b.send_button.click()
        self.wait(lambda: a.unread.get(binh) == 1, "Unread riêng không tăng")
        self.pick(a.peer_list, ("peer", binh))
        self.wait(lambda: a.active == ("peer", binh) and not a.unread.get(binh),
                  "Unread riêng không về 0")
        self.assertEqual(a.composer.toPlainText(), "Tôi đang gõ dở")

        private_file = self.root / "private.txt"
        private_file.write_bytes(b"Private file through existing TCP")
        with patch("lan_chat.ui.gui.QFileDialog.getOpenFileName", return_value=(str(private_file), "")):
            b.pick_button.click()
        self.wait(lambda: any(t["event"] == "FILE_OFFER" for t in a.transfers.values()),
                  "Thiếu thông báo private file")
        self.assertFalse((self.root / "An" / private_file.name).exists())
        self.assertEqual(a.chat.file_manager._active_downloads, {})
        key = next(key for key, entry in a.transfers.items() if entry["event"] == "FILE_OFFER")
        a.transfer_drawer.show()
        a.transfers[key]["card"].action.click()
        self.wait(lambda: (self.root / "An" / private_file.name).exists(),
                  "GUI chưa tải private file sau khi người dùng chọn")
        self.assertEqual((self.root / "An" / private_file.name).read_bytes(), private_file.read_bytes())
        self.wait(lambda: any(t["event"] == "FILE_COMPLETE" for t in a.transfers.values()),
                  "Thiếu kết quả tải private file thủ công")

        # Trước tiên kiểm tra mặc định tự nhận nhóm giống CLI.
        self.room_picker(a, True)
        self.wait(lambda: a.selected and a.selected[0] == "group" and not a._busy,
                  "GUI không tự nhận lời mời như CLI")
        automatic = a.selected
        self.wait(lambda: all(automatic[1] in w.rooms for w in self.windows),
                  "Nhóm tự nhận thiếu thành viên")
        a.back_button.click()
        self.wait(lambda: a.selected == ("peer", binh) and not a._busy,
                  "/group back không quay lại private như CLI")
        self.assertEqual(len(a.connected), 2)
        self.pick(a.group_list, automatic)
        self.wait(lambda: a.active == automatic and not a._busy, "Không mở lại nhóm chạy nền")
        a.end_group_action.trigger()
        self.wait(lambda: all(automatic[1] not in w.rooms for w in self.windows) and not a._busy,
                  "Không đóng được nhóm tự nhận")
        self.pick(a.peer_list, ("peer", binh))
        self.wait(lambda: a.active == ("peer", binh) and not a._busy, "Không mở private sau nhóm")
        for window in self.windows:
            window.auto_invite_box.setChecked(False)

        self.room_picker(a, True)
        self.wait(lambda: b.invites and c.invites, "Không nhận được lời mời nhóm")
        b._answer_invite(next(iter(b.invites)), True)
        c._answer_invite(next(iter(c.invites)), False)
        self.wait(lambda: a.selected and a.selected[0] == "group" and not a._busy,
                  "Host không tạo được phòng")
        group = a.selected
        self.wait(lambda: a.active == group and binh in a.rooms[group[1]]["members"],
                  "Bình chưa vào nhóm")
        self.assertNotIn(chi, a.rooms[group[1]]["members"])
        a.composer.setPlainText("Tin trước khi Chi tham gia")
        a.send_button.click()
        self.wait(lambda: b.rooms.get(group[1], {}).get("unread") == 1, "Thiếu tin trước khi mời thêm")
        self.pick(b.group_list, group)
        self.wait(lambda: b.active == group and not b._busy, "Bình chưa đọc tin nhóm đầu tiên")
        b.back_button.click()
        self.wait(lambda: b.active == ("peer", an) and not b._busy, "Bình không về private được")
        self.room_picker(a, False)
        self.wait(lambda: c.invites, "Chi không nhận lời mời thêm")
        c._answer_invite(next(iter(c.invites)), True)
        self.wait(lambda: group[1] in b.rooms and group[1] in c.rooms and
                  len(a.rooms[group[1]]["members"]) == 3, "Nhóm thiếu thành viên")
        self.wait(lambda: c.chat.group_manager.get_room(group[1]).history_synced,
                  "Chi không nhận lịch sử khi vào giữa chừng")
        self.assertTrue(any(m["content"] == "Tin trước khi Chi tham gia"
                            for m in c.chat.get_group_history(group[1])[1]))
        self.assertEqual(c.chat.get_group_unread_count(group[1]), 0)

        a.composer.setPlainText("Chào cả nhóm!")
        a.send_button.click()
        self.wait(lambda: b.rooms.get(group[1], {}).get("unread") == 1, "Unread nhóm không tăng")
        self.pick(b.group_list, group)
        self.wait(lambda: b.active == group and any(m["content"] == "Chào cả nhóm!"
                                                   for m in b._rendered), "Thiếu lịch sử nhóm")
        self.assertEqual(b.rooms[group[1]]["unread"], 0)

        self.pick(c.group_list, group)
        self.wait(lambda: c.active == group and not c._busy, "Chi không mở nhóm được")
        c.close_chat_button.click()
        self.wait(lambda: group[1] not in c.rooms and not c._busy and
                  len(a.rooms[group[1]]["members"]) == 2, "Chi chưa rời nhóm")
        self.wait(lambda: "Chi đã rời nhóm" in a.banner_text.text() and
                  "Chi đã rời nhóm" in b.banner_text.text(),
                  "Host hoặc thành viên còn lại thiếu thông báo rời nhóm")
        self.assertTrue(any(m["content"] == "Chào cả nhóm!" for m in c._rendered))
        a.composer.setPlainText("Tin lúc Chi vắng mặt")
        a.send_button.click()
        self.wait(lambda: any(m["content"] == "Tin lúc Chi vắng mặt" for m in b._rendered),
                  "Nhóm không chat tiếp sau khi thành viên rời")
        self.room_picker(a, False)
        self.wait(lambda: c.invites, "Không mời lại được Chi")
        c._answer_invite(next(iter(c.invites)), True)
        self.wait(lambda: c.active == group and c.chat.group_manager.get_room(group[1]).history_synced
                  and any(m["content"] == "Tin lúc Chi vắng mặt" for m in c._rendered),
                  "Vào lại không khôi phục hội thoại và lịch sử đã bỏ lỡ")
        self.assertTrue(any(m["content"] == "Tin trước khi Chi tham gia" for m in c._rendered))
        self.assertEqual(sum(m["content"] == "Chào cả nhóm!" for m in c._rendered), 1)
        self.assertEqual(c.rooms[group[1]]["unread"], 0)

        a.close_chat_button.click()
        self.wait(lambda: group[1] not in a.rooms and group[1] in b.rooms and group[1] in c.rooms
                  and an not in b.rooms[group[1]]["members"], "Người tạo rời làm đóng cả nhóm")
        self.wait(lambda: chi in b.rooms[group[1]]["members"] and
                  binh in c.rooms[group[1]]["members"], "Hai link trực tiếp chưa sẵn sàng")
        b.composer.setPlainText("Tin trực tiếp sau khi người tạo rời")
        self.wait(b.send_button.isEnabled, "Chưa gửi được vào nhóm đang chọn")
        b.send_button.click()
        self.wait(lambda: any(m["content"] == "Tin trực tiếp sau khi người tạo rời" for m in c._rendered),
                  "Hai thành viên còn lại không chat trực tiếp được")

        file = self.root / "Báo cáo thử.txt"
        content = "Dữ liệu file qua TCP\n".encode() * 15000
        file.write_bytes(content)
        with patch("lan_chat.ui.gui.QFileDialog.getOpenFileName", return_value=(str(file), "")):
            b.pick_button.click()
        self.wait(lambda: any(t["event"] == "FILE_OFFER" for t in c.transfers.values()),
                  "Thiếu thông báo tệp trực tiếp sau khi người tạo rời")
        key = next(key for key, entry in c.transfers.items() if entry["event"] == "FILE_OFFER")
        self.assertFalse((self.root / "Chi" / file.name).exists())
        c.transfer_drawer.show()
        c.transfers[key]["card"].action.click()
        self.wait(lambda: c.transfers[key]["event"] == "FILE_COMPLETE", "Tải tệp không hoàn tất")
        self.assertEqual((self.root / "Chi" / file.name).read_bytes(), content)
        self.assertEqual(c.transfers[key]["card"].progress.value(), 100)
        self.wait(lambda: key in c._file_cards and c._file_cards[key].progress.value() == 100,
                  "File card trong hội thoại chưa cập nhật")
        self.assertEqual(c._file_cards[key].action.text(), "Mở thư mục")
        self.wait(lambda: any(t["event"] == "FILE_SENT" for t in b.transfers.values()), "Thiếu trạng thái gửi")
        self.wait(lambda: any("Đã tải" in m["display"] for m in c._rendered),
                  "Lịch sử chưa cập nhật trạng thái tệp")
        self.assertEqual(c.chat.get_group_unread_count(group[1]), 0)
        # An vào lại sau khi tệp đã được chia sẻ.
        b.backend.submit("Mời lại An", b.chat.group_manager.invite_peers, group[1], [an])
        self.wait(lambda: bool(a.invites), "An chưa nhận lời mời lại")
        a._answer_invite(next(iter(a.invites)), True)
        self.wait(lambda: group[1] in a.rooms and key in a.transfers, "Thiếu file card từ lịch sử nhóm")
        self.assertEqual(a.transfers[key]["event"], "FILE_OFFER")
        self.assertEqual(a.chat.get_group_unread_count(group[1]), 0)
        self.assertFalse((self.root / "An" / file.name).exists())
        self.pick(a.group_list, group)
        self.wait(lambda: key in a._file_cards, "Không hiện nút tải file lịch sử trong hội thoại")
        a._file_cards[key].action.click()
        self.wait(lambda: a.transfers[key]["event"] == "FILE_COMPLETE", "Không tải được file lịch sử")
        self.assertEqual(Path(a.transfers[key]["path"]).read_bytes(), content)
        c.transfer_drawer.hide()
        c.resize(820, 560)
        self.qt.processEvents()
        self.assertGreater(c.timeline.width(), 300)
        if capture := os.environ.get("LAN_CHAT_SMOKE_CAPTURE"):
            c.grab().save(capture)
        c.resize(1150, 750)
        self.qt.processEvents()
        b.close_chat_button.click()
        self.wait(lambda: group[1] not in b.rooms and not b._busy and
                  group[1] in c.rooms, "Rời riêng làm ảnh hưởng phòng của Chi")
        self.wait(lambda: group[1] in b.archived_rooms, "Thiếu phòng đã đóng trong lịch sử")
        self.pick(b.peer_list, ("peer", an))
        self.wait(lambda: b.active == ("peer", an), "Không chuyển được khỏi nhóm đã đóng")
        self.pick(b.group_list, group)
        self.wait(lambda: b.selected == group and any(m["content"] == "Chào cả nhóm!"
                                                     for m in b._rendered),
                  "Không mở lại được lịch sử nhóm đã đóng")
        self.wait(lambda: not b._busy, "Thao tác mở lịch sử chưa kết thúc")
        self.pick(b.peer_list, ("peer", an))
        self.wait(lambda: b.active == ("peer", an), "Không mở lại được chat riêng")
        b.composer.setPlainText("Nháp khi peer ngắt kết nối")
        a.backend.submit("Ngắt TCP", a.chat.leave, binh)
        self.wait(lambda: an not in b.connected and "ngắt kết nối" in b.banner_text.text(),
                  "Thiếu thông báo khi socket đóng")
        self.assertEqual(b.composer.toPlainText(), "Nháp khi peer ngắt kết nối")

