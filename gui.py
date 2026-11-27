"""Điểm khởi chạy giao diện LAN Chat bằng PySide6."""

import argparse
from datetime import datetime
from pathlib import Path
import sys

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMainWindow, QMenu, QPlainTextEdit,
                               QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSplitter,
                               QStackedWidget, QVBoxLayout, QWidget)

from config import BROADCAST_IP, DEFAULT_TCP_PORT
from file_transfer import format_bytes
from gui_backend import Conversation, GuiBackend
from gui_theme import apply_theme

STATUS_COLORS = {"online": "#6ad4ae", "away": "#f2be72", "offline": "#9ba7c0"}
AVATAR_COLORS = ("#506bb8", "#7357ad", "#317d7e", "#a36264", "#937342")
PAGE_SIZE = 80


def label(text="", style="", *, wrap=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(style)
    widget.setWordWrap(wrap)
    return widget


def button(text, action, style=""):
    widget = QPushButton(text)
    widget.setObjectName(style)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    widget.clicked.connect(action)
    return widget


def frame(style):
    widget = QFrame()
    widget.setObjectName(style)
    return widget


def avatar(name, key, size=36):
    widget = label((name.strip()[:1] or "?").upper())
    color = AVATAR_COLORS[sum(map(ord, key)) % len(AVATAR_COLORS)]
    widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
    widget.setFixedSize(size, size)
    widget.setStyleSheet(f"background: {color}; color: white; font-weight: 750; "
                         f"border-radius: {size // 2}px;")
    return widget


class Composer(QPlainTextEdit):
    send_requested = Signal()

    def keyPressEvent(self, event):
        if (event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return)
                and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.send_requested.emit()
            event.accept()
        else:
            super().keyPressEvent(event)


class PeerPicker(QDialog):
    """Chọn người thật đang được UDP phát hiện."""

    def __init__(self, parent, peers, group_name=None):
        super().__init__(parent)
        self._creating = group_name is None
        self.setWindowTitle("Tạo nhóm" if self._creating else f"Mời vào {group_name}")
        self.resize(440, 410)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.addWidget(label(self.windowTitle(), "heading"))
        self.name = QLineEdit()
        self.name.setPlaceholderText("Tên nhóm")
        if self._creating:
            layout.addWidget(self.name)
        layout.addWidget(label("Chọn ít nhất hai peer cho nhóm mới." if self._creating
                               else "Chọn các peer để gửi lời mời.", "muted"))
        self.peers = QListWidget()
        for peer in peers:
            row = QListWidgetItem(f"{peer['name']}   ·   {peer['ip']}   ·   {peer['status'].capitalize()}")
            row.setData(Qt.ItemDataRole.UserRole, peer["peer_id"])
            row.setFlags(row.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            row.setCheckState(Qt.CheckState.Unchecked)
            self.peers.addItem(row)
        layout.addWidget(self.peers)
        if not peers:
            layout.addWidget(label("Chưa có peer khả dụng.", "muted"))
        controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.accept_button = controls.button(QDialogButtonBox.StandardButton.Ok)
        self.accept_button.setText("Tạo và mời" if self._creating else "Gửi lời mời")
        controls.button(QDialogButtonBox.StandardButton.Cancel).setText("Hủy")
        controls.accepted.connect(self.accept)
        controls.rejected.connect(self.reject)
        layout.addWidget(controls)
        self.peers.itemChanged.connect(self._update_action)
        self.name.textChanged.connect(self._update_action)
        self._update_action()

    def selected_ids(self):
        return [self.peers.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(self.peers.count())
                if self.peers.item(i).checkState() == Qt.CheckState.Checked]

    def _update_action(self, *_):
        valid = len(self.selected_ids()) >= (2 if self._creating else 1)
        self.accept_button.setEnabled(valid and (not self._creating or bool(self.name.text().strip())))


class Drawer(QDialog):
    def __init__(self, parent, title, subtitle, empty_text):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(510, 460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 17, 20, 17)
        layout.addWidget(label(title, "heading"))
        self.subtitle = label(subtitle, "muted", wrap=True)
        layout.addWidget(self.subtitle)
        scroll = QScrollArea(widgetResizable=True)
        body = QWidget()
        self.rows = QVBoxLayout(body)
        self.rows.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.rows.setContentsMargins(0, 8, 4, 8)
        self.empty = label(empty_text, "muted", wrap=True)
        self.rows.addWidget(self.empty)
        scroll.setWidget(body)
        layout.addWidget(scroll)
        layout.addWidget(button("Đóng", self.hide), alignment=Qt.AlignmentFlag.AlignRight)


class TransferCard(QFrame):
    def __init__(self, name, size, action):
        super().__init__()
        self.setObjectName("transferRow")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(11, 8, 11, 8)
        layout.setSpacing(5)
        top = QHBoxLayout()
        title = label(name, "peerName", wrap=True)
        top.addWidget(title, 1)
        top.addWidget(label(format_bytes(size), "muted"))
        layout.addLayout(top)
        self.state = label("", "muted", wrap=True)
        layout.addWidget(self.state)
        controls = QHBoxLayout()
        self.progress = QProgressBar(minimum=0, maximum=100)
        self.progress.setFixedHeight(12)
        controls.addWidget(self.progress, 1)
        self.action = button("Tải xuống", action)
        controls.addWidget(self.action)
        layout.addLayout(controls)
        self.update_state("Chờ tải xuống", None, "Tải xuống")

    def update_state(self, status, progress, action):
        self.state.setText(status)
        self.progress.setVisible(progress is not None)
        if progress is not None:
            self.progress.setValue(progress)
        self.action.setVisible(bool(action))
        self.action.setEnabled(bool(action))
        self.action.setText(action or "Tải xuống")


class MainWindow(QMainWindow):
    def __init__(self, backend: GuiBackend):
        super().__init__()
        self.backend = backend
        self.chat = backend.chat
        self.selected: Conversation | None = None
        self.active: Conversation | None = None
        self.drafts: dict[Conversation, str] = {}
        self.peers = {}
        self.rooms = {}
        self.archived_rooms = {}
        self.connected = set()
        self.online = set()
        self.unread = {}
        self.invites = {}
        self.invite_rows = {}
        self.transfers = {}
        self.notices = []
        self._rendered = []
        self._list_signature = None
        self._limit = PAGE_SIZE
        self._view_changed = True
        self._busy = False
        self._ready = False
        self._closing = False
        self._can_close = False
        self.setWindowTitle("LAN Chat · Desktop")
        self.resize(1150, 750)
        self.setMinimumSize(760, 500)
        self._build_ui()
        backend.event.connect(self._on_event)
        backend.snapshot.connect(self._update_state)
        backend.busy.connect(self._set_busy)
        backend.error.connect(self._show_error)
        backend.stopped.connect(self._finish_close)

    def _build_ui(self):
        center = QWidget()
        edge = QHBoxLayout(center)
        edge.setContentsMargins(0, 0, 0, 0)
        edge.setSpacing(0)
        edge.addWidget(self._build_rail())
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(2)
        splitter.addWidget(self._build_sidebar())
        splitter.addWidget(self._build_chat())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([275, 760])
        edge.addWidget(splitter, 1)
        self.setCentralWidget(center)

        self.invite_drawer = Drawer(self, "Lời mời nhóm", "Lời mời đến và phản hồi từ các peer.",
                                   "Chưa có lời mời.")
        self.transfer_drawer = Drawer(self, "Truyền tệp", "Tệp đã chia sẻ và lượt tải trong phiên này.",
                                     "Chưa có tệp nào.")
        self.notice_drawer = Drawer(self, "Thông báo", "Kết nối và các thao tác cần chú ý.",
                                   "Chưa có thông báo.")
        self.auto_invite_box = QCheckBox("Tự động nhận lời mời nhóm (giống CLI)")
        self.auto_invite_box.setChecked(True)
        self.auto_invite_box.toggled.connect(self.backend.set_auto_accept_invites)
        self.invite_drawer.layout().insertWidget(2, self.auto_invite_box)
        self.auto_download_box = QCheckBox("Tự động tải tệp nhận được (giống CLI)")
        self.auto_download_box.toggled.connect(self._set_auto_download)
        self.transfer_drawer.layout().insertWidget(2, self.auto_download_box)
        self.auto_download_box.setChecked(True)
        self._update_actions()

    def _build_rail(self):
        rail = frame("rail")
        rail.setFixedWidth(70)
        layout = QVBoxLayout(rail)
        layout.setContentsMargins(8, 16, 8, 13)
        layout.setSpacing(10)
        mark = label("◈", "mark")
        mark.setFixedSize(44, 44)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(mark, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(13)
        self.invite_button = button("Lời mời", lambda: self.invite_drawer.show(), "railAction")
        self.transfer_button = button("Tệp", lambda: self.transfer_drawer.show(), "railAction")
        self.notice_button = button("Thông báo", lambda: self.notice_drawer.show(), "railAction")
        for widget in (self.invite_button, self.transfer_button, self.notice_button):
            widget.setMinimumHeight(35)
            layout.addWidget(widget)
        self.back_button = button("Về sảnh", self._back, "railAction")
        self.help_button = button("Trợ giúp", self._show_help, "railAction")
        layout.addWidget(self.back_button)
        layout.addStretch(1)
        layout.addWidget(self.help_button)
        link = label("P2P", "eyebrow")
        link.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(link)
        return rail

    def _build_sidebar(self):
        sidebar = frame("sidebar")
        sidebar.setMinimumWidth(219)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(13, 17, 13, 13)
        layout.setSpacing(9)
        layout.addWidget(label("LAN CHAT", "brand"))
        self.lan_label = label("●  ĐANG KHỞI ĐỘNG", "status")
        layout.addWidget(self.lan_label)
        self.search = QLineEdit(placeholderText="Tìm peer hoặc phòng…")
        self.search.textChanged.connect(self._update_sidebar)
        layout.addWidget(self.search)
        self.peer_count = label("PEER TRONG MẠNG", "eyebrow")
        layout.addWidget(self.peer_count)
        self.peer_list = QListWidget()
        self.peer_list.itemActivated.connect(self._activate_item)
        self.peer_list.itemClicked.connect(self._activate_item)
        layout.addWidget(self.peer_list, 3)
        groups = QHBoxLayout()
        groups.addWidget(label("PHÒNG NHÓM", "eyebrow"), 1)
        self.create_button = button("+ Nhóm", self._create_group)
        groups.addWidget(self.create_button)
        layout.addLayout(groups)
        self.group_list = QListWidget()
        self.group_list.itemActivated.connect(self._activate_item)
        self.group_list.itemClicked.connect(self._activate_item)
        layout.addWidget(self.group_list, 2)
        footer = frame("footer")
        row = QHBoxLayout(footer)
        row.setContentsMargins(8, 6, 8, 6)
        row.addWidget(avatar(self.chat.name, self.chat.peer_id, 30))
        name = label(self.chat.name, "peerName")
        name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        name.setToolTip(f"{self.chat.name}\nID: {self.chat.peer_id}\nTCP: {self.chat.port}")
        row.addWidget(name, 1)
        self.status_box = QComboBox()
        self.status_box.addItem("Online", "online")
        self.status_box.addItem("Away", "away")
        self.status_box.activated.connect(self._change_status)
        row.addWidget(self.status_box)
        layout.addWidget(footer)
        return sidebar

    def _build_chat(self):
        chat = frame("chat")
        layout = QVBoxLayout(chat)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        header = frame("chatHeader")
        top = QHBoxLayout(header)
        top.setContentsMargins(19, 12, 15, 12)
        top.setSpacing(12)
        self.header_avatar = avatar("L", self.chat.peer_id, 41)
        top.addWidget(self.header_avatar)
        headings = QVBoxLayout()
        headings.setSpacing(3)
        self.title = label("Không gian trò chuyện", "heading")
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        headings.addWidget(self.title)
        self.subtitle = label("LAN · Peer to peer", "muted")
        self.subtitle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        headings.addWidget(self.subtitle)
        top.addLayout(headings, 1)
        self.members_button = button("Thành viên", self._show_members)
        self.add_button = button("Mời thêm", self._invite_more)
        self.close_chat_button = button("Rời", self._close_conversation)
        self.group_menu_button = QPushButton("Nhóm")
        self.group_menu_button.setToolTip("Tùy chọn phòng nhóm")
        menu = QMenu(self.group_menu_button)
        menu.addAction("Thành viên", self._show_members)
        self.invite_action = menu.addAction("Mời thêm", self._invite_more)
        self.leave_group_action = menu.addAction("Rời nhóm", self._close_conversation)
        self.group_menu_button.setMenu(menu)
        for control in (self.members_button, self.add_button, self.close_chat_button, self.group_menu_button):
            top.addWidget(control)
        layout.addWidget(header)

        self.banner = frame("banner")
        banner_row = QHBoxLayout(self.banner)
        banner_row.setContentsMargins(13, 3, 7, 3)
        self.banner_text = label("", wrap=True)
        banner_row.addWidget(self.banner_text, 1)
        banner_row.addWidget(button("×", self.banner.hide, "dismiss"))
        layout.addWidget(self.banner)
        self.banner.hide()
        self.content_stack = QStackedWidget()
        welcome = QWidget()
        welcome_layout = QVBoxLayout(welcome)
        welcome_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        welcome_layout.setContentsMargins(30, 22, 30, 22)
        welcome_layout.setSpacing(10)
        marker = label("◈", "mark")
        marker.setFixedSize(60, 60)
        marker.setAlignment(Qt.AlignmentFlag.AlignCenter)
        welcome_layout.addWidget(marker, alignment=Qt.AlignmentFlag.AlignHCenter)
        self.welcome_title = label("Bắt đầu trò chuyện", "hero", wrap=True)
        self.welcome_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        welcome_layout.addWidget(self.welcome_title)
        self.welcome_detail = label("Chọn một peer hoặc phòng nhóm ở bên trái.", "muted", wrap=True)
        self.welcome_detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        welcome_layout.addWidget(self.welcome_detail)
        self.content_stack.addWidget(welcome)
        self.timeline = QScrollArea(widgetResizable=True)
        self.timeline.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        canvas = QWidget()
        canvas.setObjectName("timelineCanvas")
        self.messages = QVBoxLayout(canvas)
        self.messages.setContentsMargins(21, 15, 21, 12)
        self.messages.setSpacing(9)
        self.messages.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.history_button = button("Xem các tin trước", self._load_earlier)
        self.messages.addWidget(self.history_button, alignment=Qt.AlignmentFlag.AlignHCenter)
        self.timeline.setWidget(canvas)
        self.content_stack.addWidget(self.timeline)
        layout.addWidget(self.content_stack, 1)

        bottom = QWidget()
        bottom_layout = QVBoxLayout(bottom)
        bottom_layout.setContentsMargins(15, 7, 15, 10)
        bottom_layout.setSpacing(5)
        self.composer_panel = frame("composerPanel")
        compose = QHBoxLayout(self.composer_panel)
        compose.setContentsMargins(8, 4, 8, 4)
        self.pick_button = button("+ Tệp", self._choose_file)
        compose.addWidget(self.pick_button, alignment=Qt.AlignmentFlag.AlignBottom)
        self.composer = Composer()
        self.composer.setObjectName("composer")
        self.composer.setPlaceholderText("Nhập tin nhắn…")
        self.composer.setFixedHeight(56)
        self.composer.send_requested.connect(self._send)
        self.composer.textChanged.connect(self._draft_changed)
        compose.addWidget(self.composer, 1)
        self.send_button = button("Gửi  ↗", self._send, "accent")
        compose.addWidget(self.send_button, alignment=Qt.AlignmentFlag.AlignBottom)
        bottom_layout.addWidget(self.composer_panel)
        self.hint = label("Enter để gửi  ·  Shift+Enter để xuống dòng", "muted")
        bottom_layout.addWidget(self.hint)
        layout.addWidget(bottom)
        return chat

    def _activate_item(self, item):
        data = item.data(Qt.ItemDataRole.UserRole)
        if data is not None:
            QTimer.singleShot(0, lambda: self._activate(tuple(data)))

    def _activate(self, convo):
        if convo is None or self._busy or not self._ready:
            return
        self._display(convo)
        self.backend.submit("Mở hội thoại", self.backend.activate, convo)

    def _display(self, convo: Conversation | None):
        if convo != self.selected:
            if self.selected is not None:
                self.drafts[self.selected] = self.composer.toPlainText()
            self.selected = convo
            self._limit = PAGE_SIZE
            self._view_changed = True
            self._clear_messages()
            self.composer.setPlainText(self.drafts.get(convo, ""))
            self.backend.view(convo, self._limit)
        self.content_stack.setCurrentIndex(int(convo is not None))
        self._update_sidebar()
        self._update_actions()
        if convo is not None:
            self.composer.setFocus()

    def _update_state(self, state):
        if state["view"] != self.selected:
            return
        self.online = {peer["peer_id"] for peer in state["peers"]}
        self.peers.update({peer["peer_id"]: peer for peer in state["peers"]})
        self.connected = state["connected"]
        for peer_id in self.connected:
            self.peers.setdefault(peer_id, {"peer_id": peer_id, "name": peer_id[:8], "status": "offline"})
        self.rooms = {room["group_id"]: room for room in state["rooms"]}
        self.unread = state["unread"]
        self.active = state["active"]
        self._update_sidebar()
        self._update_actions()
        if self.selected is not None:
            self._render_history(state["messages"], state["history_size"])
        else:
            self.welcome_detail.setText(
                "Chọn một peer hoặc phòng nhóm ở bên trái."
                if self.peers or self.rooms else
                "Chưa tìm thấy peer. Mở LAN Chat trên thiết bị khác cùng mạng."
            )

    def _update_sidebar(self, *_):
        query = self.search.text().strip().casefold()
        peers = []
        for peer_id, peer in sorted(self.peers.items(),
                                    key=lambda item: (item[0] not in self.online, item[1]["name"].casefold(),
                                                      item[0])):
            name = peer["name"]
            if query and query not in name.casefold() and query not in peer.get("ip", ""):
                continue
            status = peer["status"] if peer_id in self.online else "offline"
            description = status.capitalize() + ("  ·  TCP" if peer_id in self.connected else "")
            peers.append((("peer", peer_id), name, description, status, self.unread.get(peer_id, 0)))
        rooms = [(("group", item_id), room["name"], f"{len(room['members'])} thành viên", "",
                  room["unread"])
                 for item_id, room in sorted(self.rooms.items(), key=lambda item: item[1]["name"].casefold())
                 if not query or query in room["name"].casefold()]
        rooms.extend((("group", item_id), name, "Lịch sử · chưa tham gia", "", 0)
                     for item_id, name in self.archived_rooms.items()
                     if item_id not in self.rooms and (not query or query in name.casefold()))
        signature = peers, rooms, self.selected
        if signature == self._list_signature:
            return
        self._list_signature = signature
        self.peer_count.setText(f"PEER TRONG MẠNG   {len(self.online)}")
        self._fill_list(self.peer_list, peers, "Chưa có peer", query)
        self._fill_list(self.group_list, rooms, "Chưa có phòng nhóm", query)

    def _fill_list(self, widget, items, empty, query):
        saved_scroll = widget.verticalScrollBar().value()
        widget.clear()
        if not items:
            row = QListWidgetItem("Không có kết quả" if query else empty)
            row.setFlags(Qt.ItemFlag.NoItemFlags)
            widget.addItem(row)
        for convo, name, description, status, unread in items:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, convo)
            item.setSizeHint(QSize(0, 53))
            details = self.peers.get(convo[1], {}) if convo[0] == "peer" else {}
            endpoint = (f"\n{details['ip']}:{details['tcp_port']}" if "ip" in details else "")
            item.setToolTip(f"{name}\nID: {convo[1]}{endpoint}")
            widget.addItem(item)
            row = QWidget()
            row.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            line = QHBoxLayout(row)
            line.setContentsMargins(5, 2, 6, 2)
            line.setSpacing(8)
            line.addWidget(avatar("#" if convo[0] == "group" else name, convo[1], 32))
            words = QVBoxLayout()
            words.setSpacing(1)
            primary = label(name, "peerName")
            primary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            words.addWidget(primary)
            secondary = label(("●  " if status else "") + description, "muted")
            secondary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            if status:
                secondary.setStyleSheet(f"color: {STATUS_COLORS[status]};")
            words.addWidget(secondary)
            line.addLayout(words, 1)
            if unread:
                line.addWidget(label(str(unread), "badge"))
            widget.setItemWidget(item, row)
            if convo == self.selected:
                widget.setCurrentItem(item)
        widget.verticalScrollBar().setValue(saved_scroll)

    def _set_busy(self, busy):
        self._busy = busy
        self._update_actions()

    def _update_actions(self):
        permitted = self._ready and not self._busy and not self._closing
        self.peer_list.setEnabled(permitted)
        self.group_list.setEnabled(permitted)
        self.create_button.setEnabled(permitted)
        self.status_box.setEnabled(permitted)
        self.back_button.setEnabled(permitted and self.selected is not None)
        selected = self.selected
        room = self.rooms.get(selected[1]) if selected and selected[0] == "group" else None
        compact = self.width() < 970
        is_host = bool(room and room["host_id"] == self.chat.peer_id)
        self.members_button.setVisible(room is not None and not compact)
        self.add_button.setVisible(is_host and not compact)
        self.add_button.setEnabled(permitted)
        self.close_chat_button.setVisible(bool(selected and ((room and not compact)
                                              or (selected[0] == "peer" and selected[1] in self.connected))))
        self.close_chat_button.setEnabled(permitted)
        self.close_chat_button.setText("Đóng nhóm" if is_host else "Rời" if room else "Ngắt TCP")
        self.group_menu_button.setVisible(bool(room and compact))
        self.group_menu_button.setEnabled(permitted)
        self.invite_action.setVisible(is_host)
        self.leave_group_action.setText("Đóng nhóm" if is_host else "Rời nhóm")
        sendable = bool(selected and selected == self.active
                        and (room if selected[0] == "group" else selected[1] in self.connected))
        self.send_button.setEnabled(permitted and sendable and bool(self.composer.toPlainText().strip()))
        self.pick_button.setEnabled(permitted and sendable)
        self.composer.setReadOnly(selected is None or self._closing)
        if selected is None:
            title, subtitle, initial = "Không gian trò chuyện", "LAN · Peer to peer", "L"
        elif selected[0] == "group":
            title = room["name"] if room else self.archived_rooms.get(selected[1], "Phòng nhóm")
            subtitle = f"Phòng nhóm · {len(room['members'])} thành viên" if room else "Lịch sử phòng đã rời hoặc đóng"
            if room and not room.get("history_synced", True):
                subtitle += " · Đang đồng bộ lịch sử…"
            initial = "#"
        else:
            item_id = selected[1]
            title = self._name(item_id)
            status = self.peers.get(item_id, {}).get("status", "online") if item_id in self.online else "offline"
            subtitle = status.capitalize() + ("  ·  TCP đã kết nối" if item_id in self.connected
                                             else "  ·  TCP chưa kết nối")
            initial = title[:1].upper()
        self.title.setText(title)
        self.title.setToolTip(title)
        self.subtitle.setText(subtitle)
        self.header_avatar.setText(initial)
        if self._busy:
            self.hint.setText("Đang xử lý thao tác mạng…")
        elif selected is not None and not sendable:
            self.hint.setText("Gõ nháp được. Chọn lại peer khi kết nối sẵn sàng để gửi.")
        else:
            self.hint.setText("Enter để gửi  ·  Shift+Enter để xuống dòng")

    def _draft_changed(self):
        if self.selected is not None:
            self.drafts[self.selected] = self.composer.toPlainText()
        self._update_actions()

    def _name(self, peer_id):
        if peer_id == self.chat.peer_id:
            return self.chat.name
        return self.peers.get(peer_id, {}).get("name", peer_id[:12])

    def _send(self):
        if not self.send_button.isEnabled():
            return
        convo = self.selected
        original = self.composer.toPlainText()
        self.composer.clear()

        def restore():
            later = self.drafts.get(convo, "")
            self.drafts[convo] = original + ("\n" + later if later else "")
            if self.selected == convo:
                self.composer.setPlainText(self.drafts[convo])

        method = self.chat.send_group_chat if convo[0] == "group" else self.chat.send_chat
        self.backend.submit("Gửi tin nhắn", method, original.strip(), failed=restore)

    def _choose_file(self):
        convo = self.selected
        path, _ = QFileDialog.getOpenFileName(self, "Chọn tệp để chia sẻ")
        if path and convo == self.selected and self.pick_button.isEnabled():
            self.backend.submit("Chia sẻ tệp", self.chat.share_file, path, group=convo[0] == "group")

    def _change_status(self, index):
        self.backend.submit("Đổi trạng thái", self.chat.discovery.set_status, self.status_box.itemData(index))

    def _close_conversation(self):
        if self.selected is None:
            return
        kind, item_id = self.selected
        self.backend.submit("Rời hội thoại", self.chat.leave_group if kind == "group" else self.chat.leave,
                            item_id, done=lambda _: self._sync_view())

    def _sync_view(self):
        """Đồng bộ phòng vẫn hiển thị sau khi đóng socket hoặc đóng nhóm."""
        convo = self.selected
        self.backend.view(None)
        self.backend.view(convo, self._limit)

    def _back(self):
        self.backend.submit("Về sảnh", self.backend.back, done=self._display)

    def _set_auto_download(self, enabled):
        self.chat.set_auto_download_files(enabled)
        if enabled:
            for key, entry in list(self.transfers.items()):
                if entry["event"] == "FILE_OFFER":
                    self._transfer_action(key)

    def _show_help(self):
        dialog = Drawer(self, "Trợ giúp", "Các thao tác tương đương CLI.", "")
        dialog.empty.hide()
        actions = [
            ("/list", "Danh sách peer ở sidebar; rê chuột để xem ID, IP và cổng TCP."),
            ("/chat <peer_id>", "Chọn peer để mở hoặc dùng lại TCP; các kết nối khác vẫn chạy nền."),
            ("/back, /group back", "Về sảnh giữ kết nối; từ nhóm sẽ trở về chat riêng trước đó nếu có."),
            ("/leave [peer_id]", "Chọn peer rồi nhấn Ngắt TCP."),
            ("/history [peer_id]", "Chọn peer để xem lịch sử, kể cả sau khi ngắt TCP."),
            ("/status <online|away>", "Đổi Online/Away ở góc dưới sidebar."),
            ("/sendfile <path>, /group sendfile <path>", "Nhấn + Tệp trong hội thoại đang mở."),
            ("Nhận tệp", "Mục Tệp: tải tự động như CLI hoặc tắt tùy chọn để tải thủ công."),
            ("/group create, list, open", "Nhấn + Nhóm; danh sách phòng ở sidebar; chọn phòng để mở."),
            ("/group history, members", "Lịch sử trong phòng và nút Thành viên (menu Nhóm ở cửa sổ nhỏ)."),
            ("Lời mời nhóm", "Tự động nhận như CLI; tắt tùy chọn trong mục Lời mời để tự chấp nhận/từ chối."),
            ("/group leave", "Nhấn Rời nhóm; host nhấn Đóng nhóm."),
            ("/help, /quit", "Trợ giúp; đóng cửa sổ để thoát và dọn tài nguyên."),
        ]
        for command, description in actions:
            dialog.rows.addWidget(label(f"{command}\n{description}", wrap=True))
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.findChild(QPushButton).clicked.connect(dialog.close)
        dialog.open()

    def _create_group(self):
        peers = [self.peers[key] for key in sorted(self.online, key=lambda key: self._name(key).casefold())]
        dialog = PeerPicker(self, peers)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.accepted.connect(lambda: self.backend.submit(
            "Tạo nhóm", self.chat.create_group, dialog.name.text().strip(), dialog.selected_ids(),
            done=lambda room_id: self._display(("group", room_id))))
        dialog.open()

    def _invite_more(self):
        room = self.rooms.get(self.selected[1]) if self.selected else None
        if not room:
            return
        peers = [self.peers[key] for key in sorted(self.online - set(room["members"]),
                                                  key=lambda key: self._name(key).casefold())]
        dialog = PeerPicker(self, peers, room["name"])
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.accepted.connect(lambda: self.backend.submit(
            "Gửi lời mời", self.chat.group_manager.invite_peers, room["group_id"], dialog.selected_ids()))
        dialog.open()

    def _show_members(self):
        room = self.rooms.get(self.selected[1]) if self.selected else None
        if room:
            dialog = Drawer(self, "Thành viên", room["name"], "")
            dialog.empty.hide()
            for peer_id in room["members"]:
                text = self._name(peer_id) + ("  ·  Host" if peer_id == room["host_id"] else "")
                dialog.rows.addWidget(label(text, "peerName", wrap=True))
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.findChild(QPushButton).clicked.connect(dialog.close)
            dialog.open()

    def _load_earlier(self):
        self._limit += PAGE_SIZE
        self.backend.view(self.selected, self._limit)

    def _clear_messages(self):
        while self.messages.count() > 1:
            widget = self.messages.takeAt(1).widget()
            widget.hide()
            widget.deleteLater()
        self._rendered = []
        self.history_button.hide()

    def _render_history(self, records, total):
        self.history_button.setVisible(total > len(records))
        if records == self._rendered and not self._view_changed:
            return
        bar = self.timeline.verticalScrollBar()
        last, maximum = bar.value(), bar.maximum()
        was_at_end = maximum - last < 26
        prepend = not self._view_changed and self._rendered and len(records) > len(self._rendered)
        prepend = bool(prepend and records[-len(self._rendered):] == self._rendered
                       and records[:len(self._rendered)] != self._rendered)
        scroll_to_end = self._view_changed or (was_at_end and not prepend)
        if records[:len(self._rendered)] != self._rendered:
            self._clear_messages()
            self.history_button.setVisible(total > len(records))
        for message in records[len(self._rendered):]:
            self.messages.addWidget(self._message_row(message))
        self._rendered = records
        self._view_changed = False
        selected = self.selected

        def scroll():
            if selected != self.selected:
                return
            bar.setValue(bar.maximum() if scroll_to_end else
                         last + (bar.maximum() - maximum if prepend else 0))

        QTimer.singleShot(0, scroll)

    def _message_row(self, message):
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 0, 0, 0)
        if message.get("kind") == "system":
            system = label(message["display"], "muted", wrap=True)
            system.setAlignment(Qt.AlignmentFlag.AlignCenter)
            line.addWidget(system, 1)
            return row
        mine = message["sender_id"] == self.chat.peer_id or message.get("is_me", False)
        if mine:
            line.addStretch(1)
        bubble = frame("bubbleOut" if mine else "bubbleIn")
        bubble.setMaximumWidth(555)
        box = QVBoxLayout(bubble)
        box.setContentsMargins(13, 8, 13, 7)
        box.setSpacing(4)
        sender = "Bạn" if mine else message.get("sender_name") or self._name(message["sender_id"])
        box.addWidget(label(sender, "sender", wrap=True))
        box.addWidget(label(message["display"], "content", wrap=True))
        if message.get("transfer_id"):
            box.addWidget(button("Xem truyền tệp", lambda: self.transfer_drawer.show()),
                          alignment=Qt.AlignmentFlag.AlignLeft)
        if message.get("timestamp"):
            try:
                when = datetime.fromtimestamp(message["timestamp"]).strftime("%H:%M")
            except (ValueError, OverflowError, OSError, TypeError):
                when = ""
            box.addWidget(label(when, "muted"), alignment=Qt.AlignmentFlag.AlignRight)
        line.addWidget(bubble)
        if not mine:
            line.addStretch(1)
        return row

    def _on_event(self, event):
        kind = event["event"]
        if kind == "READY":
            self._ready = True
            self.lan_label.setText("●  ĐÃ MỞ MẠNG LAN")
            self.lan_label.setToolTip(f"UDP broadcast · {event['broadcast']}")
            self.lan_label.setStyleSheet("color: #6ad4ae;")
            self._update_actions()
        elif kind == "PEER_PRESENCE":
            peer = event["peer"]
            peer_id = peer["peer_id"]
            self.peers[peer_id] = peer
            if peer["status"] == "offline":
                self.online.discard(peer_id)
            else:
                self.online.add(peer_id)
            self._update_sidebar()
            self._update_actions()
        elif kind == "INVITE_REQUEST":
            self._add_invite(event["id"], event["invitation"])
        elif kind == "INVITE_RESOLVED":
            self._remove_invite(event["id"])
            if event["reason"] == "expired":
                self._show_notice("Một lời mời nhóm đã hết hạn.")
        elif kind == "GROUP_EVENT":
            action = event["action"]
            name = event["name"]
            detail = event.get("detail") or {}
            if action == "invited":
                if self.selected == ("group", event["group_id"]):
                    self._sync_view()
                self._show_notice(f"Bạn đã tham gia nhóm {name}.")
            elif action in ("invite_accepted", "joined"):
                self._show_notice(f"{self._name(detail['peer_id'])} đã tham gia nhóm {name}.")
            elif action == "left":
                self._show_notice(f"{self._name(detail['peer_id'])} đã rời nhóm {name}.")
            elif action == "invite_failed":
                self._show_error(f"Lời mời vào {name} · {self._name(detail['peer_id'])} · {detail['reason']}")
            elif action == "closed":
                self.archived_rooms[event["group_id"]] = name
                self._update_sidebar()
                if self.selected == ("group", event["group_id"]):
                    self._sync_view()
                    self._show_notice(f"Bạn đã rời nhóm {name}." if detail.get("left")
                                      else f"Phòng {name} đã đóng.")
            elif action == "error":
                self._show_error(f"Nhóm {name} · {detail['reason']}")
        elif kind.startswith("FILE_") and "metadata" in event:
            self._update_transfer(event)
            if kind == "FILE_ERROR":
                self._show_error(event["text"])
        elif kind in ("FILE_ERROR", "FILE_UPLOAD_ERROR"):
            self._show_error(event["text"])
        elif kind == "PEER_DISCONNECTED":
            self._show_notice(f"{self._name(event['peer_id'])} · {event['reason']}")
        elif kind == "OUTPUT" and event["text"].startswith(
            ("[TCP] Gửi thất bại", "[TCP] Lỗi nhận tin", "[TCP] Không mở được chat")
        ):
            self._show_error(event["text"])

    def _add_invite(self, request_id, invitation):
        self.invites[request_id] = invitation
        self.invite_drawer.empty.hide()
        row = frame("transferRow")
        line = QHBoxLayout(row)
        line.addWidget(label(f"{invitation.name}\nTừ {self._name(invitation.host_id)}",
                             "peerName", wrap=True), 1)
        line.addWidget(button("Từ chối", lambda: self._answer_invite(request_id, False)))
        line.addWidget(button("Tham gia", lambda: self._answer_invite(request_id, True), "accent"))
        self.invite_rows[request_id] = row
        self.invite_drawer.rows.insertWidget(1, row)
        self.invite_button.setText(f"Lời mời\n{len(self.invites)}")
        self._show_notice(f"Lời mời vào {invitation.name} · mở mục Lời mời để phản hồi.")

    def _answer_invite(self, request_id, accepted):
        ok = self.backend.answer_invite(request_id, accepted)
        if not ok:
            self._show_error("Lời mời đã hết hạn.")
        self._remove_invite(request_id)

    def _remove_invite(self, request_id):
        self.invites.pop(request_id, None)
        row = self.invite_rows.pop(request_id, None)
        if row is not None:
            self.invite_drawer.rows.removeWidget(row)
            row.hide()
            row.deleteLater()
        self.invite_drawer.empty.setVisible(not self.invites)
        self.invite_button.setText(f"Lời mời\n{len(self.invites)}" if self.invites else "Lời mời")

    def _update_transfer(self, event):
        metadata = event["metadata"]
        endpoint = event.get("endpoint", "")
        key = metadata["sender_id"], metadata["transfer_id"], endpoint
        entry = self.transfers.get(key)
        kind = event["event"]
        if entry is None:
            card = TransferCard(metadata["file_name"], metadata["file_size"],
                                lambda: self._transfer_action(key))
            entry = {"card": card, "metadata": metadata}
            self.transfers[key] = entry
            self.transfer_drawer.empty.hide()
            self.transfer_drawer.rows.insertWidget(1, card)
        entry.update(event)
        total = event.get("total", metadata["file_size"])
        current = event.get("current", 0)
        percent = min(100, 100 * current // total) if total else 100
        if kind == "FILE_OFFER":
            state, progress, action = f"Từ {event['source']} · chờ tải xuống", None, "Tải xuống"
            self._show_notice(f"{event['source']} chia sẻ {metadata['file_name']} · mở mục Tệp để tải.")
        elif kind == "FILE_SHARED":
            state, progress, action = "Đã chia sẻ · chờ peer tải", None, None
        elif kind in ("FILE_RECEIVED", "FILE_PROGRESS"):
            state, progress, action = f"Đang tải · {percent}%", percent, None
        elif kind == "FILE_COMPLETE":
            state, progress, action = "Đã tải và kiểm tra SHA-256", 100, "Mở thư mục"
        elif kind == "FILE_SENDING":
            state, progress, action = f"Đang gửi tới {endpoint} · {percent}%", percent, None
        elif kind == "FILE_SENT":
            state, progress, action = f"Đã gửi bytes tới {endpoint}", 100, None
        elif kind == "FILE_SEND_FAILED":
            state, progress, action = f"Gửi tới {endpoint} thất bại", percent, None
        else:
            state, progress, action = event.get("text", "Tải thất bại"), None, None
        entry["card"].update_state(state, progress, action)
        self._refresh_transfer_badge()

    def _refresh_transfer_badge(self):
        relevant = ("FILE_OFFER", "FILE_RECEIVED", "FILE_PROGRESS", "FILE_SENDING", "STARTING_DOWNLOAD")
        count = sum(entry["event"] in relevant for entry in self.transfers.values())
        self.transfer_button.setText(f"Tệp\n{count}" if count else "Tệp")

    def _transfer_action(self, key):
        entry = self.transfers[key]
        if entry["event"] == "FILE_COMPLETE":
            folder = Path(entry["path"]).resolve().parent
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
                self._show_error(f"Không mở được thư mục {folder}")
        elif entry["event"] == "FILE_OFFER":
            entry["event"] = "STARTING_DOWNLOAD"
            entry["card"].update_state("Đang chuẩn bị tải", None, None)
            def restore():
                entry["event"] = "FILE_OFFER"
                entry["card"].update_state("Chờ tải xuống", None, "Tải xuống")
            self.backend.submit("Tải tệp", self.chat.download_file, entry["metadata"], entry["source"],
                                failed=restore)

    def _show_error(self, text):
        if not self._ready:
            self.lan_label.setText("●  KHÔNG MỞ ĐƯỢC LAN")
        self._show_notice(text, error=True)

    def _show_notice(self, text, *, error=False):
        self.banner.setProperty("severity", "error" if error else "info")
        self.banner.style().unpolish(self.banner)
        self.banner.style().polish(self.banner)
        self.banner_text.setText(text)
        self.banner.show()
        self.notice_drawer.empty.hide()
        entry = frame("transferRow")
        layout = QVBoxLayout(entry)
        layout.addWidget(label(f"{datetime.now():%H:%M:%S}  ·  {text}", wrap=True))
        self.notice_drawer.rows.insertWidget(1, entry)
        self.notices.append(entry)
        if len(self.notices) > 40:
            self.notices.pop(0).deleteLater()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "composer"):
            self._update_actions()

    def closeEvent(self, event):
        if self._can_close:
            super().closeEvent(event)
            return
        event.ignore()
        if not self._closing:
            self._closing = True
            self._update_actions()
            for drawer in (self.notice_drawer, self.invite_drawer, self.transfer_drawer):
                drawer.hide()
            self._show_notice("Đang đóng phiên LAN Chat…")
            self.backend.shutdown()

    def _finish_close(self):
        self._can_close = True
        self.close()


def main():
    parser = argparse.ArgumentParser(description="LAN Chat Desktop")
    parser.add_argument("--name", required=True, help="Tên hiển thị của bạn")
    parser.add_argument("--port", type=int, default=DEFAULT_TCP_PORT, help="Cổng TCP")
    parser.add_argument("--broadcast", default=BROADCAST_IP, help="auto hoặc IPv4 broadcast")
    parser.add_argument("--downloads-dir", default="downloads", help="Thư mục tệp nhận")
    args = parser.parse_args()
    if not args.name.strip() or not 1 <= args.port <= 65535:
        parser.error("Tên phải có nội dung và cổng TCP nằm trong khoảng 1–65535")
    app = QApplication(sys.argv[:1])
    apply_theme(app)
    backend = GuiBackend(args.name.strip(), args.port, args.broadcast, args.downloads_dir)
    window = MainWindow(backend)
    window.show()
    backend.start()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
