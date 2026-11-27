"""Smoke test Qt với các peer thật trên TCP localhost."""

from importlib.util import find_spec
import os
from pathlib import Path
import socket
import tempfile
import time
import unittest
from unittest.mock import patch

HAS_QT = find_spec("PySide6") is not None
if HAS_QT:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from gui import MainWindow, PeerPicker
    from gui_backend import GuiBackend
    from gui_theme import apply_theme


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

    def make_peer(self, name):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        backend = GuiBackend(name, port, "127.0.0.1", str(self.root / name))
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

    def test_desktop_flow_with_three_live_peers(self):
        with tempfile.TemporaryDirectory() as directory:
            self.root = Path(directory)
            self.windows = []
            # Tách UDP khỏi các GUI LAN Chat người dùng đang chạy trên port 9999.
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
                udp.bind(("127.0.0.1", 0))
                self.udp_port = udp.getsockname()[1]
            try:
                self.run_flow()
            finally:
                for window in self.windows:
                    window.close()
                self.wait(lambda: all(not w.isVisible() for w in self.windows),
                          "Các worker không dừng khi đóng cửa sổ", timeout=12)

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
        self.assertEqual(a.chat.chat_manager.get_unread_count(binh), 0)
        b.backend.submit("Gửi liên tiếp", lambda: [b.chat.send_chat(f"Tin liên tiếp {i}") for i in range(3)])
        self.wait(lambda: sum(m["content"].startswith("Tin liên tiếp") for m in a._rendered) == 3,
                  "Hàng đợi mất tin khi đang đọc")
        self.assertEqual(a.chat.chat_manager.get_unread_count(binh), 0)
        self.wait(lambda: not a.unread.get(binh), "Phòng đang xem vẫn hiện badge unread")
        self.pick(c.peer_list, ("peer", binh))
        self.wait(lambda: c.active == ("peer", binh) and chi in b.connected,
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
        with patch("gui.QFileDialog.getOpenFileName", return_value=(str(private_file), "")):
            b.pick_button.click()
        self.wait(lambda: (self.root / "An" / private_file.name).exists(),
                  "GUI không tự tải private file giống CLI")
        self.assertEqual((self.root / "An" / private_file.name).read_bytes(), private_file.read_bytes())
        self.wait(lambda: any(t["event"] == "FILE_COMPLETE" for t in a.transfers.values()),
                  "Thiếu tiến độ tệp private tự tải")
        for window in self.windows:
            window.auto_download_box.setChecked(False)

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
        a.close_chat_button.click()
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

        file = self.root / "Báo cáo thử.txt"
        content = "Dữ liệu file qua TCP\n".encode() * 15000
        file.write_bytes(content)
        with patch("gui.QFileDialog.getOpenFileName", return_value=(str(file), "")):
            b.pick_button.click()
        self.wait(lambda: any(t["event"] == "FILE_OFFER" for t in a.transfers.values()) and
                  any(t["event"] == "FILE_OFFER" for t in c.transfers.values()), "Thiếu thông báo tệp")
        key = next(key for key, entry in a.transfers.items() if entry["event"] == "FILE_OFFER")
        self.assertFalse((self.root / "Chi" / file.name).exists())
        a.transfer_drawer.show()
        a.transfers[key]["card"].action.click()
        self.wait(lambda: a.transfers[key]["event"] == "FILE_COMPLETE", "Tải tệp không hoàn tất")
        self.assertEqual((self.root / "An" / file.name).read_bytes(), content)
        self.assertEqual(a.transfers[key]["card"].progress.value(), 100)
        self.wait(lambda: any(t["event"] == "FILE_SENT" for t in b.transfers.values()), "Thiếu trạng thái gửi")
        self.wait(lambda: any("Đã tải" in m["display"] for m in a._rendered),
                  "Lịch sử chưa cập nhật trạng thái tệp")
        self.assertEqual(a.chat.get_group_unread_count(group[1]), 0)
        a.transfer_drawer.hide()
        a.resize(820, 560)
        self.qt.processEvents()
        self.assertGreater(a.timeline.width(), 300)
        if capture := os.environ.get("LAN_CHAT_SMOKE_CAPTURE"):
            a.grab().save(capture)
        a.resize(1150, 750)
        self.qt.processEvents()
        a.close_chat_button.click()
        self.wait(lambda: group[1] not in b.rooms and group[1] not in c.rooms, "Nhóm chưa đóng")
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

