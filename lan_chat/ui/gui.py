"""Điểm khởi chạy giao diện LAN Chat bằng PySide6."""

import argparse
from collections import Counter, deque
from datetime import datetime
from time import monotonic, time
from pathlib import Path
import sys

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, QPoint, QPointF, Signal
from PySide6.QtGui import QDesktopServices, QPixmap, QIcon, QPainter, QPen, QColor, QPainterPath, QPolygonF
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMainWindow, QMenu, QPlainTextEdit,
                               QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSplitter,
                               QStackedWidget, QVBoxLayout, QWidget)

from lan_chat.config import BROADCAST_IP, DEFAULT_TCP_PORT
from lan_chat.transfer.file_transfer import format_bytes
from lan_chat.ui.gui_backend import Conversation, GuiBackend
from lan_chat.ui.gui_theme import apply_theme, COLORS, AVATAR_COLORS
from lan_chat.storage.peer_profile import profile_path

PRESENCE_LABELS = {"online": "Online", "away": "Away", "offline": "Offline"}
STATUS_COLORS = {status: COLORS[status] for status in ("online", "away", "offline")}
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
    widget.setAccessibleName(text or style)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    widget.clicked.connect(action)
    return widget


def frame(style):
    widget = QFrame()
    widget.setObjectName(style)
    return widget


def outline_icon(kind, *, on_primary=False):
    """GUI: vẽ icon cùng nét và tạo màu theo trạng thái Qt."""
    icon = QIcon()
    scale = max(1.0, QApplication.instance().devicePixelRatio())
    for mode, state, color in (
        (QIcon.Mode.Normal, QIcon.State.Off, COLORS["muted"]),
        (QIcon.Mode.Normal, QIcon.State.On, COLORS["primary"]),
        (QIcon.Mode.Active, QIcon.State.Off, COLORS["primary"]),
        (QIcon.Mode.Active, QIcon.State.On, COLORS["primary"]),
        (QIcon.Mode.Disabled, QIcon.State.Off, "#A59CAE"),
    ):
        pixmap = QPixmap(round(24 * scale), round(24 * scale))
        pixmap.setDevicePixelRatio(scale)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if on_primary and mode != QIcon.Mode.Disabled:
            color = "#FFFFFF"
        pen = QPen(QColor(color), 1.7)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        if kind == "Messages":
            painter.drawRoundedRect(3, 4, 18, 14, 3, 3)
            painter.drawLine(7, 18, 7, 21)
            painter.drawLine(7, 21, 11, 18)
        elif kind in ("Peers", "Groups", "Invite"):
            painter.drawEllipse(7, 3, 7, 7)
            painter.drawArc(3, 12, 15, 15, 0, 180 * 16)
            if kind == "Groups":
                painter.drawArc(14, 4, 6, 7, -90 * 16, 180 * 16)
                painter.drawArc(14, 13, 7, 12, 0, 90 * 16)
            elif kind == "Invite":
                painter.drawLine(19, 8, 19, 16)
                painter.drawLine(15, 12, 23, 12)
        elif kind == "Files":
            painter.drawPolyline(QPolygonF([QPointF(3, 8), QPointF(3, 5), QPointF(10, 5),
                                           QPointF(13, 8), QPointF(21, 8), QPointF(21, 20), QPointF(3, 20), QPointF(3, 8)]))
        elif kind == "Notifications":
            painter.drawArc(6, 3, 12, 14, 0, 180 * 16)
            painter.drawLine(6, 10, 6, 16)
            painter.drawLine(18, 10, 18, 16)
            painter.drawLine(6, 16, 4, 18)
            painter.drawLine(4, 18, 20, 18)
            painter.drawLine(20, 18, 18, 16)
            painter.drawArc(10, 19, 4, 3, 180 * 16, 180 * 16)
        elif kind == "Settings":
            painter.drawEllipse(5, 5, 14, 14)
            painter.drawEllipse(9, 9, 6, 6)
            painter.translate(12, 12)
            for _ in range(8):
                painter.drawLine(0, -7, 0, -10)
                painter.rotate(45)
        elif kind in ("Info", "Help"):
            painter.drawEllipse(3, 3, 18, 18)
            if kind == "Info":
                painter.drawPoint(12, 7)
                painter.drawLine(12, 11, 12, 17)
            else:
                painter.drawArc(8, 6, 8, 7, -10 * 16, 200 * 16)
                painter.drawLine(12, 12, 12, 14)
                painter.drawPoint(12, 18)
        elif kind == "Back":
            painter.drawLine(19, 12, 5, 12)
            painter.drawLine(5, 12, 11, 6)
            painter.drawLine(5, 12, 11, 18)
        elif kind == "Attach":
            path = QPainterPath(QPointF(9, 7))
            path.lineTo(9, 15)
            path.cubicTo(9, 19, 15, 19, 15, 15)
            path.lineTo(15, 7)
            path.cubicTo(15, 1, 5, 1, 5, 7)
            path.lineTo(5, 15)
            path.cubicTo(5, 24, 19, 24, 19, 15)
            path.lineTo(19, 7)
            painter.drawPath(path)
        elif kind == "Send":
            painter.drawPolygon(QPolygonF([QPointF(3, 10), QPointF(21, 3),
                                          QPointF(14, 21), QPointF(11, 13)]))
            painter.drawLine(11, 13, 21, 3)
        elif kind == "Search":
            painter.drawEllipse(3, 3, 12, 12)
            painter.drawLine(14, 14, 21, 21)
        elif kind in ("Download", "Retry"):
            if kind == "Retry":
                painter.drawArc(4, 4, 16, 16, 40 * 16, 285 * 16)
                painter.drawLine(20, 5, 20, 11)
                painter.drawLine(20, 11, 14, 10)
            else:
                painter.drawLine(12, 3, 12, 16)
                painter.drawLine(7, 11, 12, 16)
                painter.drawLine(17, 11, 12, 16)
                painter.drawLine(4, 18, 4, 21)
                painter.drawLine(4, 21, 20, 21)
                painter.drawLine(20, 21, 20, 18)
        elif kind == "Close":
            painter.drawLine(6, 6, 18, 18)
            painter.drawLine(18, 6, 6, 18)
        else:
            painter.drawRoundedRect(5, 3, 14, 18, 2, 2)
            painter.drawLine(8, 9, 16, 9)
            painter.drawLine(8, 13, 16, 13)
            painter.drawLine(8, 17, 13, 17)
        painter.end()
        icon.addPixmap(pixmap, mode, state)
    return icon

def avatar(name, key, size=36):
    widget = label((name.strip()[:1] or "?").upper())
    color = AVATAR_COLORS[sum(map(ord, key)) % len(AVATAR_COLORS)]
    widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
    widget.setFixedSize(size, size)
    widget.setStyleSheet(f"background: {color}; color: {COLORS['primary']}; font-weight: 750; "
                         f"border-radius: {size // 2}px;")
    return widget


def message_time(value):
    try:
        return datetime.fromtimestamp(value)
    except (OSError, ValueError, OverflowError, TypeError):
        return None


def record_key(record):
    return (record.get("sender_id"), record.get("msg_id") or record.get("transfer_id"))


def transport_text(outcome, *, group=False):
    targets = outcome["targets"]
    results = outcome["results"]
    sent = sum(peer in results and results[peer] is None for peer in targets)
    failed = sum(peer in results and results[peer] is not None for peer in targets)
    pending = len(targets) - sent - failed
    if group and len(targets) > 1:
        details = [f"Đã gửi TCP {sent}/{len(targets)}"]
        if pending:
            details.append(f"Chờ {pending}")
        if failed:
            details.append(f"Lỗi {failed}")
        return " · ".join(details)
    return "Gửi thất bại" if failed else "Đang chờ gửi" if pending else "Đã gửi TCP"


def dropped_files(mime):
    """GUI: chỉ nhận đường dẫn tệp cục bộ, giữ thứ tự và loại đường dẫn trùng."""
    return list(dict.fromkeys(url.toLocalFile() for url in mime.urls() if url.isLocalFile()))


class FileDropMixin:
    def dragEnterEvent(self, event):
        if dropped_files(event.mimeData()):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if dropped_files(event.mimeData()):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        paths = dropped_files(event.mimeData())
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()
        else:
            super().dropEvent(event)


class FileDropArea(FileDropMixin, QScrollArea):
    files_dropped = Signal(list)


class Composer(FileDropMixin, QPlainTextEdit):
    files_dropped = Signal(list)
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
        file_kind = label(Path(name).suffix.lstrip(".").upper()[:4] or "FILE", "fileKind")
        file_kind.setFixedSize(38, 38)
        file_kind.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top.addWidget(file_kind)
        self._file_name = name
        self.file_title = label(name, "peerName")
        self.file_title.setToolTip(name)
        self.file_title.setAccessibleName(name)
        self.file_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        details = QVBoxLayout()
        details.setSpacing(2)
        details.addWidget(self.file_title)
        details.addWidget(label(format_bytes(size), "muted"))
        top.addLayout(details, 1)
        layout.addLayout(top)
        self.preview_action = None
        self.preview = button("", lambda: self.preview_action() if self.preview_action else None, "imagePreview")
        self.preview.setFlat(True)
        self.preview.setToolTip("Mở ảnh")
        self.preview.hide()
        layout.addWidget(self.preview, alignment=Qt.AlignmentFlag.AlignLeft)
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

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.file_title.setText(self.file_title.fontMetrics().elidedText(
            self._file_name, Qt.TextElideMode.ElideRight, max(40, self.width() - 72)))

    def set_preview(self, image, action):
        """GUI: hiển thị ảnh thu nhỏ đã được worker giải mã."""
        if image.isNull():
            return
        self.preview_action = action
        self.preview.setIcon(QIcon(QPixmap.fromImage(image)))
        self.preview.setIconSize(image.size())
        self.preview.setFixedSize(image.width() + 12, image.height() + 12)
        self.preview.show()

    def update_state(self, status, progress, action):
        self.state.setText(status)
        self.progress.setVisible(progress is not None)
        if progress is not None:
            self.progress.setValue(progress)
        self.action.setVisible(bool(action))
        self.action.setEnabled(bool(action))
        self.action.setText(action or "Tải xuống")
        self.action.setIcon(outline_icon("Retry" if action == "Tải lại" else
                                        "Files" if action in ("Mở thư mục", "Chi tiết") else "Download"))
        self.action.setAccessibleName(action or "Tải xuống")
        self.action.setToolTip("Tải tiếp phần đã nhận và kiểm tra SHA-256" if action == "Tải lại" else "")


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
        self.previews = {}
        self._system_messages = {}
        self._send_states = {}
        self._read_receipts = {}
        self._typing_peers = {}
        self._last_edit = 0.0
        self._last_edit_convo = None
        self._loading_draft = False
        self._last_activity = None
        self._last_activity_time = 0.0
        self._preview_images = {}
        self._tx_labels = {}
        self._file_cards = {}
        self._metadata_states = {}
        self._connection_state = {}
        self._scroll_positions = {}
        self._history_limits = {}
        self._notice_times = {}
        self._pending_toasts = deque(maxlen=4)
        self._notice_unseen = 0
        self._rendered = []
        self._row_widgets = []
        self._list_signature = None
        self._limit = PAGE_SIZE
        self._view_changed = True
        self._nav_mode = "Messages"
        self._conversation_filter = "all"
        self._info_requested = True
        self._info_signature = None
        self._busy = False
        self._ready = False
        self._closing = False
        self._can_close = False
        self.setWindowTitle("LAN Chat · " + self.chat.name)
        self.resize(1280, 800)
        self.setMinimumSize(680, 500)
        self._build_ui()
        backend.thumbnail.connect(self._preview_ready)
        self.activity_timer = QTimer(self, interval=300)
        self.activity_timer.timeout.connect(self._activity_tick)
        self.activity_timer.start()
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
        self.splitter = splitter
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(1)
        splitter.addWidget(self._build_sidebar())
        splitter.addWidget(self._build_chat())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.addWidget(self._build_information())
        self.information_dialog = QDialog(self)
        self.information_dialog.setWindowTitle("Thông tin hội thoại")
        self.information_dialog.resize(304, 600)
        self.information_dialog.setModal(False)
        info_layout = QVBoxLayout(self.information_dialog)
        info_layout.setContentsMargins(0, 0, 0, 0)
        self.information_dialog.finished.connect(self._information_closed)
        splitter.setSizes([280, 690, 264])
        edge.addWidget(splitter, 1)
        self.setCentralWidget(center)
        self.toast = frame("toast")
        self.toast.setParent(center)
        self.toast.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        toast_layout = QVBoxLayout(self.toast)
        toast_layout.setContentsMargins(15, 11, 15, 11)
        self.toast_text = label("", wrap=True)
        toast_layout.addWidget(self.toast_text)
        self.toast.hide()
        self.toast_timer = QTimer(self, singleShot=True, interval=3200)
        self.toast_timer.timeout.connect(self._advance_toast)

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
        self._update_actions()

    def _build_rail(self):
        rail = frame("rail")
        rail.setFixedWidth(64)
        layout = QVBoxLayout(rail)
        layout.setContentsMargins(10, 12, 10, 12)
        layout.setSpacing(6)
        mark = label("LC", "mark")
        mark.setFixedSize(32, 32)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setToolTip("LAN Chat")
        layout.addWidget(mark, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(12)
        self.nav_buttons, self.nav_badges = {}, {}
        names = {"Messages": "Hội thoại", "Peers": "Peers", "Groups": "Nhóm", "Files": "Tệp",
                 "Notifications": "Thông báo", "Settings": "Cài đặt"}
        for name in names:
            if name == "Settings":
                self.invite_button = button("", lambda: self.invite_drawer.show(), "railAction")
                self.invite_button.setIcon(outline_icon("Invite"))
                self.invite_button.setIconSize(QSize(22, 22))
                self.invite_button.setFixedSize(44, 44)
                self.invite_button.setToolTip("Lời mời nhóm")
                self.invite_button.setAccessibleName("Lời mời nhóm")
                self.invite_badge = label("", "badge")
                self.invite_badge.setParent(self.invite_button)
                self.invite_badge.setGeometry(24, 0, 20, 20)
                self.invite_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                self.invite_badge.hide()
                layout.addWidget(self.invite_button)
                layout.addStretch()
            control = button("", lambda checked=False, name=name: self._navigate(name), "railAction")
            control.setIcon(outline_icon(name))
            control.setIconSize(QSize(22, 22))
            control.setFixedSize(44, 44)
            control.setToolTip(names[name])
            control.setAccessibleName(names[name])
            control.setCheckable(True)
            control.setChecked(name == "Messages")
            self.nav_buttons[name] = control
            badge = label("", "badge")
            badge.setParent(control)
            badge.setGeometry(24, 0, 20, 20)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            badge.hide()
            self.nav_badges[name] = badge
            layout.addWidget(control)
        self.transfer_button = self.nav_buttons["Files"]
        self.notice_button = self.nav_buttons["Notifications"]
        layout.addWidget(avatar(self.chat.name, self.chat.peer_id, 32),
                         alignment=Qt.AlignmentFlag.AlignHCenter)
        self.status_box = QComboBox()
        self.status_box.setObjectName("selfStatus")
        self.status_box.addItem("Online", "online")
        self.status_box.addItem("Away", "away")
        self.status_box.setFixedHeight(26)
        self.status_box.setToolTip("Trạng thái cá nhân")
        self.status_box.setAccessibleName("Trạng thái cá nhân")
        self.status_box.activated.connect(self._change_status)
        layout.addWidget(self.status_box)
        return rail

    def _rail_badge(self, name, count):
        badge = self.nav_badges[name]
        badge.setText(str(min(count, 99)))
        badge.setVisible(count > 0)
        title = self.nav_buttons[name].accessibleName()
        self.nav_buttons[name].setToolTip(f"{title} · {count}" if count else title)

    def _navigate(self, name):
        for key, control in self.nav_buttons.items():
            control.setChecked(key == name)
        if name in ("Messages", "Peers", "Groups"):
            self._nav_mode = name
            self._conversation_filter = "all"
            for key, control in self.filter_buttons.items():
                control.setChecked(key == "all")
            self.peer_list.setVisible(name != "Groups")
            self.peer_count.setVisible(name != "Groups")
            self.group_list.setVisible(name != "Peers")
            self._update_sidebar()
        elif name == "Files":
            self.transfer_drawer.show()
        elif name == "Notifications":
            self._open_notifications()
        else:
            self._settings()

    def _settings(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Cài đặt")
        dialog.setMinimumWidth(320)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.addWidget(label(self.chat.name, "heading"))
        layout.addWidget(label(f"Peer ID\n{self.chat.peer_id}", "muted", wrap=True))
        layout.addWidget(button("Tùy chọn tải tệp", self.transfer_drawer.show))
        layout.addWidget(button("Tùy chọn lời mời", self.invite_drawer.show))
        self.help_button = button("Trợ giúp", self._show_help)
        self.help_button.setIcon(outline_icon("Help"))
        layout.addWidget(self.help_button)
        layout.addWidget(button("Đóng", dialog.close))
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.show()

    def _build_sidebar(self):
        sidebar = frame("sidebar")
        self.sidebar = sidebar
        sidebar.setMinimumWidth(240)
        sidebar.setMaximumWidth(320)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(16, 24, 16, 16)
        layout.setSpacing(12)
        title = QHBoxLayout()
        title.addWidget(label("Hội thoại", "brand"))
        self.unread_total = label("", "unreadTotal")
        title.addWidget(self.unread_total)
        title.addStretch()
        layout.addLayout(title)
        self.lan_label = label("Đang khởi động mạng LAN", "status")
        self.search = QLineEdit(placeholderText="Tìm peer hoặc phòng…")
        self.search.setAccessibleName("Tìm kiếm hội thoại")
        self.search.addAction(outline_icon("Search"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._update_sidebar)
        layout.addWidget(self.search)
        filters = QHBoxLayout()
        filters.setSpacing(2)
        self.filter_buttons = {}
        for key, text in (("all", "Tất cả"), ("unread", "Chưa đọc"), ("groups", "Nhóm")):
            control = button(text, lambda checked=False, key=key: self._filter_conversations(key), "filter")
            control.setCheckable(True)
            control.setChecked(key == "all")
            self.filter_buttons[key] = control
            filters.addWidget(control)
        layout.addLayout(filters)
        self.peer_count = label("CHAT RIÊNG", "eyebrow")
        layout.addWidget(self.peer_count)
        self.peer_list = QListWidget()
        self.peer_list.setAccessibleName("Hội thoại riêng")
        self.peer_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.peer_list.itemActivated.connect(self._activate_item)
        self.peer_list.itemClicked.connect(self._activate_item)
        layout.addWidget(self.peer_list, 3)
        self.group_header = QWidget()
        groups = QHBoxLayout(self.group_header)
        groups.setContentsMargins(0, 0, 0, 0)
        self.group_count = label("NHÓM", "eyebrow")
        groups.addWidget(self.group_count, 1)
        self.create_button = button("+ Nhóm", self._create_group)
        self.create_button.setToolTip("Tạo phòng nhóm mới")
        groups.addWidget(self.create_button)
        layout.addWidget(self.group_header)
        self.group_list = QListWidget()
        self.group_list.setAccessibleName("Hội thoại nhóm")
        self.group_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.group_list.itemActivated.connect(self._activate_item)
        self.group_list.itemClicked.connect(self._activate_item)
        layout.addWidget(self.group_list, 2)
        self.lan_label.setObjectName("lanStatus")
        layout.addWidget(self.lan_label)
        return sidebar

    def _filter_conversations(self, key):
        self._conversation_filter = key
        self._nav_mode = "Messages"
        for name, control in self.nav_buttons.items():
            control.setChecked(name == "Messages")
        for name, control in self.filter_buttons.items():
            control.setChecked(name == key)
        self._update_sidebar()

    def _build_information(self):
        self.information = frame("information")
        self.information.setMinimumWidth(240)
        self.information.setMaximumWidth(300)
        outer = QVBoxLayout(self.information)
        outer.setContentsMargins(16, 20, 16, 16)
        header = QHBoxLayout()
        header.addWidget(label("Thông tin hội thoại", "peerName"), 1)
        header.addWidget(button("×", self._toggle_information, "dismiss"))
        outer.addLayout(header)
        scroll = QScrollArea(widgetResizable=True)
        body = QWidget()
        body.setObjectName("informationBody")
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.info_rows = QVBoxLayout(body)
        self.info_rows.setContentsMargins(0, 12, 0, 12)
        self.info_rows.setSpacing(12)
        self.info_rows.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(body)
        outer.addWidget(scroll)
        return self.information

    def _information_closed(self, _):
        self._info_requested = False

    def _toggle_information(self):
        if self.width() < 1100:
            if self.information_dialog.isVisible():
                self.information_dialog.close()
            else:
                self._info_requested = True
                self.information_dialog.layout().addWidget(self.information)
                self.information.show()
                self.information_dialog.show()
                self.information_dialog.raise_()
        else:
            self._info_requested = not self.information.isVisible()
            self.information.setVisible(self._info_requested)
        self._update_information()
        self._update_actions()

    def _update_information(self):
        convo = self.selected
        peer = self.peers.get(convo[1], {}) if convo and convo[0] == "peer" else {}
        room = self.rooms.get(convo[1], {}) if convo and convo[0] == "group" else {}
        shared = []
        for key, entry in self.transfers.items():
            meta = entry["metadata"]
            matches = (meta.get("group_id") == convo[1] if convo and convo[0] == "group" else
                       convo and not meta.get("group_id") and
                       (meta["sender_id"] == convo[1] or entry.get("target") == convo[1]))
            if matches and not key[2]:
                shared.append((key, meta["file_name"], meta["file_size"], entry.get("event")))
        members = [(key, self._name(key), self.chat.discovery._get_status() if key == self.chat.peer_id else
                    self.peers.get(key, {}).get("status", "online") if key in self.online else "offline")
                   for key in room.get("members", []) + room.get("offline_members", [])]
        signature = repr((convo, peer, room, shared, members, self.connected, self._connection_state))
        if signature == self._info_signature:
            return
        self._info_signature = signature
        while self.info_rows.count():
            item = self.info_rows.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if convo is None:
            self.info_rows.addWidget(label("Chọn hội thoại để xem thông tin.", "muted", wrap=True))
            return
        grouped = convo[0] == "group"
        name = room.get("name", self.archived_rooms.get(convo[1], "Group")) if grouped else self._name(convo[1])
        self.info_rows.addWidget(avatar("#" if grouped else name, convo[1], 64), alignment=Qt.AlignmentFlag.AlignHCenter)
        self.info_rows.addWidget(label(name, "heading", wrap=True), alignment=Qt.AlignmentFlag.AlignHCenter)
        if grouped:
            self.info_rows.addWidget(label(f"THÀNH VIÊN · {len(members)}", "eyebrow"))
            for key, member_name, presence in members:
                row = QWidget()
                member_layout = QHBoxLayout(row)
                member_layout.setContentsMargins(0, 4, 0, 4)
                member_layout.addWidget(avatar(member_name, key, 32))
                member_layout.addWidget(label(f"{member_name}\n{PRESENCE_LABELS.get(presence, 'Offline')}", wrap=True), 1)
                member_layout.addWidget(label("Bạn" if key == self.chat.peer_id else
                                              "TCP" if key in room.get("members", []) else "Ngắt TCP", "rowStatus"))
                self.info_rows.addWidget(row)
            for text, action in (("Thành viên và kết nối", self._show_members),
                                 ("Mời thêm", self._invite_more), ("Rời nhóm", self._close_conversation)):
                control = button(text, action)
                control.setEnabled(bool(room))
                self.info_rows.addWidget(control)
            if room.get("creator_id") == self.chat.peer_id:
                self.info_rows.addWidget(button("Đóng phòng nhóm", self._end_group))
        else:
            presence = peer.get("status", "online") if convo[1] in self.online else "offline"
            self.info_rows.addWidget(label("● " + PRESENCE_LABELS[presence], "muted"))
            self.info_rows.addWidget(label("KẾT NỐI MẠNG", "eyebrow"))
            endpoint_valid = convo[1] in self.online
            details = [("Địa chỉ IP", peer.get("ip", "—") if endpoint_valid else "—"),
                       ("Cổng TCP", str(peer.get("tcp_port", "—")) if endpoint_valid else "—"),
                       ("Phiên TCP", "Đã kết nối" if convo[1] in self.connected else "Chưa kết nối"),
                       ("Phát hiện peer", "UDP Broadcast"), ("Peer ID", "\n".join(convo[1][i:i+16] for i in range(0,len(convo[1]),16)))]
            for title, value in details:
                self.info_rows.addWidget(label(title, "muted"))
                self.info_rows.addWidget(label(value, wrap=True))
        self.info_rows.addWidget(label(f"TỆP ĐÃ CHIA SẺ · {len(shared)}", "eyebrow"))
        for key, name, size, state in shared:
            control = button(f"{name[:25]}{'…' if len(name) > 25 else ''}\n{format_bytes(size)}", lambda checked=False, key=key: self._inline_file_action(key))
            control.setToolTip(name)
            self.info_rows.addWidget(control)
        if not shared:
            self.info_rows.addWidget(label("Chưa có tệp trong phiên này.", "muted", wrap=True))

    def _build_chat(self):
        chat = frame("chat")
        layout = QVBoxLayout(chat)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        header = frame("chatHeader")
        top = QHBoxLayout(header)
        top.setContentsMargins(16, 12, 16, 12)
        top.setSpacing(8)
        self.back_button = button("", self._back, "iconAction")
        self.back_button.setIcon(outline_icon("Back"))
        self.back_button.setFixedSize(44, 44)
        self.back_button.setToolTip("Về sảnh, giữ kết nối nền")
        self.back_button.setAccessibleName("Về sảnh")
        top.addWidget(self.back_button)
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
        self.info_button = button("", self._toggle_information, "iconAction")
        self.info_button.setIcon(outline_icon("Info"))
        self.info_button.setFixedSize(44, 44)
        self.info_button.setAccessibleName("Thông tin hội thoại")
        self.info_button.setToolTip("Đóng / mở thông tin hội thoại")
        self.members_button = button("Thành viên", self._show_members)
        self.add_button = button("Mời thêm", self._invite_more)
        self.close_chat_button = button("Rời", self._close_conversation)
        self.reconnect_button = button("Kết nối lại", lambda: self._activate(self.selected), "accent")
        self.reconnect_button.setToolTip("Mở kết nối TCP mới bằng địa chỉ LAN hiện tại")
        self.group_menu_button = QPushButton("Nhóm")
        self.group_menu_button.setToolTip("Tùy chọn phòng nhóm")
        menu = QMenu(self.group_menu_button)
        menu.addAction("Thành viên", self._show_members)
        self.invite_action = menu.addAction("Mời thêm", self._invite_more)
        self.leave_group_action = menu.addAction("Rời nhóm", self._close_conversation)
        self.end_group_action = menu.addAction("Đóng phòng nhóm", self._end_group)
        self.group_menu_button.setMenu(menu)
        for control in (self.members_button, self.add_button, self.reconnect_button,
                        self.close_chat_button, self.group_menu_button):
            top.addWidget(control)
        top.addWidget(self.info_button)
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
        marker = label("LC", "mark")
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
        self.timeline = FileDropArea(widgetResizable=True)
        self.timeline.setAcceptDrops(True)
        self.timeline.files_dropped.connect(self._share_paths)
        self.timeline.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        canvas = QWidget()
        canvas.setObjectName("timelineCanvas")
        self.messages = QVBoxLayout(canvas)
        self.messages.setContentsMargins(24, 16, 24, 16)
        self.messages.setSpacing(12)
        self.messages.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.history_button = button("Xem các tin trước", self._load_earlier)
        self.messages.addWidget(self.history_button, alignment=Qt.AlignmentFlag.AlignHCenter)
        self.timeline.setWidget(canvas)
        self.content_stack.addWidget(self.timeline)
        layout.addWidget(self.content_stack, 1)

        bottom = QWidget()
        bottom.setObjectName("composerFooter")
        bottom_layout = QVBoxLayout(bottom)
        bottom_layout.setContentsMargins(24, 8, 24, 12)
        bottom_layout.setSpacing(5)
        self.composer_panel = frame("composerPanel")
        compose = QHBoxLayout(self.composer_panel)
        compose.setContentsMargins(8, 4, 8, 4)
        self.pick_button = button("", self._choose_file, "attachAction")
        self.pick_button.setIcon(outline_icon("Attach"))
        self.pick_button.setIconSize(QSize(24, 24))
        self.pick_button.setFixedSize(44, 44)
        self.pick_button.setToolTip("Đính kèm tệp")
        self.pick_button.setAccessibleName("Đính kèm tệp")
        compose.addWidget(self.pick_button, alignment=Qt.AlignmentFlag.AlignBottom)
        self.composer = Composer()
        self.composer.setObjectName("composer")
        self.composer.setPlaceholderText("Nhập tin nhắn hoặc kéo thả tệp…")
        self.composer.setFixedHeight(48)
        self.composer.setAccessibleName("Soạn tin nhắn")
        self.composer.textChanged.connect(self._resize_composer)
        self.composer.document().documentLayout().documentSizeChanged.connect(self._resize_composer)
        self.composer.files_dropped.connect(self._share_paths)
        self.composer.send_requested.connect(self._send)
        self.composer.textChanged.connect(self._draft_changed)
        compose.addWidget(self.composer, 1)
        self.send_button = button("", self._send, "sendAction")
        self.send_button.setFixedSize(44, 44)
        self.send_button.setAccessibleName("Gửi tin nhắn")
        self.send_button.setIconSize(QSize(24, 24))
        self.send_button.setIcon(outline_icon("Send", on_primary=True))
        self.send_button.setToolTip("Gửi tin nhắn (Enter)")
        compose.addWidget(self.send_button, alignment=Qt.AlignmentFlag.AlignBottom)
        self.typing_label = label("", "typingIndicator")
        self.typing_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        bottom_layout.addWidget(self.typing_label)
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
                self._scroll_positions[self.selected] = self._scroll_anchor()
                self._history_limits[self.selected] = self._limit
            self.selected = convo
            self._limit = self._history_limits.get(convo, PAGE_SIZE)
            self._view_changed = True
            self._clear_messages()
            self._loading_draft = True
            self.composer.setPlainText(self.drafts.get(convo, ""))
            self._loading_draft = False
            self.backend.view(convo, self._limit)
        self.content_stack.setCurrentIndex(int(convo is not None))
        self._update_sidebar()
        self._update_actions()
        if convo is not None:
            self.composer.setFocus()

    def _update_state(self, state):
        if state["view"] != self.selected:
            return
        for peer_id, peer in state.get("known_peers", {}).items():
            self.peers.setdefault(peer_id, peer)
        self.online = {peer["peer_id"] for peer in state["peers"]}
        self.peers.update({peer["peer_id"]: peer for peer in state["peers"]})
        self.connected = state["connected"]
        for peer_id in self.connected:
            self.peers.setdefault(peer_id, {"peer_id": peer_id, "name": peer_id[:8], "status": "offline"})
        self.rooms = {room["group_id"]: room for room in state["rooms"]}
        for peer_id, preview in state.get("previews", {}).items():
            if preview.get("kind") != "system":
                self.previews[("peer", peer_id)] = preview
        for room in state["rooms"]:
            if room.get("preview"):
                self.previews[("group", room["group_id"])] = room["preview"]
        self.unread = state["unread"]
        self.active = state["active"]
        self._update_sidebar()
        self._update_actions()
        self._update_information()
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
        total_unread = sum(self.unread.values()) + sum(room.get("unread", 0) for room in self.rooms.values())
        self.unread_total.setText(f"({total_unread})" if total_unread else "")
        self.unread_total.setAccessibleName(f"Tổng số tin chưa đọc: {total_unread}")
        groups_only = self._nav_mode == "Groups" or self._conversation_filter == "groups"
        self.peer_list.setVisible(not groups_only)
        self.peer_count.setVisible(not groups_only)
        self.group_list.setVisible(self._nav_mode != "Peers")
        self.group_header.setVisible(self._nav_mode != "Peers")
        peers, rooms = [], []
        names = Counter(peer["name"].casefold() for peer in self.peers.values())
        for peer_id, peer in self.peers.items():
            if query and not any(query in value.casefold() for value in
                                 (peer_id, peer["name"], peer.get("ip", ""))):
                continue
            status = peer["status"] if peer_id in self.online else "offline"
            description = PRESENCE_LABELS[status] + (" · TCP" if peer_id in self.connected else "")
            display_name = peer["name"]
            if names[display_name.casefold()] > 1:
                display_name = f"{display_name} · {peer_id[:6]}"
            peers.append(self._sidebar_entry(("peer", peer_id), display_name, description,
                                             status, self.unread.get(peer_id, 0)))
        for group_id in self.rooms.keys() | self.archived_rooms.keys():
            room = self.rooms.get(group_id)
            name = room["name"] if room else self.archived_rooms[group_id]
            if query and query not in name.casefold() and query not in group_id.casefold():
                continue
            description = f"{len(room['members'])} kết nối" if room else "Lịch sử"
            rooms.append(self._sidebar_entry(("group", group_id), name, description,
                                             "", room["unread"] if room else 0))
        def order(entry):
            convo, name, _, status, _, _, stamp = entry
            return -stamp, status == "offline", name.casefold(), convo[1]

        if self._conversation_filter == "unread":
            peers = [entry for entry in peers if entry[4]]
            rooms = [entry for entry in rooms if entry[4]]
        peers.sort(key=lambda entry: (entry[3] == "offline", *order(entry)))
        rooms.sort(key=order)
        signature = peers, rooms, self.selected, self._nav_mode, self._conversation_filter
        if signature == self._list_signature:
            return
        self._list_signature = signature
        self.peer_count.setText(f"CHAT RIÊNG · {len(peers)}")
        self.group_count.setText(f"NHÓM · {len(rooms)}")
        empty = "Không có tin chưa đọc" if self._conversation_filter == "unread" else None
        self._fill_list(self.peer_list, peers, empty or "Chưa có peer", query)
        self._fill_list(self.group_list, rooms, empty or "Chưa có phòng nhóm", query)

    def _sidebar_entry(self, convo, name, description, status, unread):
        record = self.previews.get(convo, {})
        draft = self.drafts.get(convo, "").strip()
        preview = f"Nháp: {draft}" if draft else record.get("content", "")
        if not draft and preview and record.get("sender_id") == self.chat.peer_id:
            preview = f"Bạn: {preview}"
        return convo, name, description, status, unread, " ".join(preview.split()), record.get("timestamp", 0)

    def _fill_list(self, widget, items, empty, query):
        saved_scroll = widget.verticalScrollBar().value()
        widget.clear()
        if not items:
            row = QListWidgetItem("Không có kết quả" if query else empty)
            row.setFlags(Qt.ItemFlag.NoItemFlags)
            widget.addItem(row)
        section = None
        for convo, name, description, status, unread, preview, stamp in items:
            if widget is self.peer_list:
                current = "OFFLINE" if status == "offline" else "ONLINE / AWAY"
                if current != section:
                    section = current
                    count = sum((entry[3] == "offline") == (status == "offline") for entry in items)
                    heading = QListWidgetItem(f"{section} · {count}")
                    heading.setFlags(Qt.ItemFlag.NoItemFlags)
                    heading.setSizeHint(QSize(0, 30))
                    widget.addItem(heading)
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, convo)
            item.setSizeHint(QSize(0, 70))
            peer = self.peers.get(convo[1], {}) if convo[0] == "peer" else {}
            endpoint = f" · {peer['ip']}:{peer['tcp_port']}" if convo[1] in self.online and "ip" in peer else ""
            item.setToolTip(f"{name}\n{description}{endpoint}\nID: {convo[1]}\n{preview}")
            widget.addItem(item)
            row = QWidget()
            row.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            row.setToolTip(item.toolTip())
            line = QHBoxLayout(row)
            line.setContentsMargins(6, 4, 8, 4)
            line.setSpacing(10)
            portrait = avatar("#" if convo[0] == "group" else name, convo[1], 39)
            if status:
                dot = label("●")
                dot.setParent(portrait)
                dot.setGeometry(27, 25, 14, 14)
                dot.show()
                dot.setStyleSheet(f"color: {STATUS_COLORS[status]}; background: white; border-radius: 7px; font-size: 13px;")
            line.addWidget(portrait)
            words = QVBoxLayout()
            words.setSpacing(1)
            for value, style in ((name, "peerName"), (preview or "Chưa có tin nhắn", "preview"),
                                 (("●  " if status else "") + description, "rowStatus")):
                width = max(60, widget.viewport().width() - 112)
                value = widget.fontMetrics().elidedText(value, Qt.TextElideMode.ElideRight, width)
                part = label(value, style)
                part.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                if style == "rowStatus" and status:
                    part.setStyleSheet(f"color: {STATUS_COLORS[status]};")
                words.addWidget(part)
            line.addLayout(words, 1)
            tail = QVBoxLayout()
            tail.setSpacing(4)
            when = message_time(stamp) if stamp else None
            if when:
                tail.addWidget(label(when.strftime("%H:%M" if when.date() == datetime.now().date()
                                                    else "%d/%m"), "rowStatus"),
                               alignment=Qt.AlignmentFlag.AlignRight)
            if unread:
                tail.addWidget(label(str(unread), "badge"), alignment=Qt.AlignmentFlag.AlignRight)
            if when or unread:
                line.addLayout(tail)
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
        compact = self.width() < 1180 or (hasattr(self, "information") and self.information.isVisible())
        is_creator = bool(room and room["creator_id"] == self.chat.peer_id)
        self.members_button.setVisible(room is not None and not compact)
        self.add_button.setVisible(room is not None and not compact)
        self.add_button.setEnabled(permitted)
        self.close_chat_button.setVisible(bool(selected and ((room and not compact)
                                              or (selected[0] == "peer" and selected[1] in self.connected))))
        self.close_chat_button.setEnabled(permitted)
        self.close_chat_button.setText("Rời nhóm" if room else "Ngắt TCP")
        disconnected = bool(selected and selected[0] == "peer" and selected[1] not in self.connected)
        self.reconnect_button.setVisible(disconnected)
        self.reconnect_button.setEnabled(permitted and disconnected and selected[1] in self.online)
        self.group_menu_button.setVisible(bool(room and (compact or is_creator)))
        self.group_menu_button.setEnabled(permitted)
        self.invite_action.setVisible(compact)
        self.leave_group_action.setVisible(compact)
        self.end_group_action.setVisible(is_creator)
        sendable = bool(selected and selected == self.active
                        and ((room and len(room["members"]) > 1) if selected[0] == "group" else selected[1] in self.connected))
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
            tcp = ("TCP đã kết nối" if item_id in self.connected else
                   "Đang kết nối TCP…" if self._connection_state.get(item_id) == "connecting" else
                   "TCP chưa kết nối")
            subtitle = f"{PRESENCE_LABELS[status]}  ·  {tcp}"
            initial = title[:1].upper()
        self.title.setText(self.title.fontMetrics().elidedText(
            title, Qt.TextElideMode.ElideRight, max(0, self.title.width())))
        self.title.setToolTip(title)
        self.subtitle.setText(self.subtitle.fontMetrics().elidedText(
            subtitle, Qt.TextElideMode.ElideRight, max(0, self.subtitle.width())))
        self.subtitle.setToolTip(subtitle)
        self.header_avatar.setText(initial)
        identity = selected[1] if selected else self.chat.peer_id
        color = AVATAR_COLORS[sum(map(ord, identity)) % len(AVATAR_COLORS)]
        self.header_avatar.setStyleSheet(f"background: {color}; color: {COLORS['primary']}; "
                                        "font-weight: 700; border-radius: 20px;")
        if self._busy:
            self.hint.setText("Đang xử lý thao tác mạng…")
        elif selected is not None and not sendable:
            self.hint.setText("Bạn có thể gõ nháp trong lúc chờ kết nối.")
        else:
            self.hint.setText("Enter để gửi  ·  Shift+Enter để xuống dòng")

    def _resize_composer(self, _size=None):
        block, lines = self.composer.document().begin(), 0
        while block.isValid():
            lines += block.layout().lineCount() or 1
            block = block.next()
        height = min(136, max(48, lines * self.composer.fontMetrics().lineSpacing() + 20))
        if self.composer.height() != height:
            self.composer.setFixedHeight(height)

    def _draft_changed(self):
        if not self._loading_draft:
            self._last_edit = monotonic()
            self._last_edit_convo = self.selected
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
        if path and convo == self.selected:
            self._share_paths([path])

    def _share_paths(self, paths):
        """GUI: chia sẻ tệp kéo thả tới đích đã chụp, giữ nội dung nháp."""
        convo = self.selected
        if convo is None or not self.pick_button.isEnabled():
            self._show_error("Mở hội thoại có kết nối trước khi chia sẻ tệp.")
            return
        for path in dict.fromkeys(paths):
            self.backend.submit("Chia sẻ tệp", self.chat.share_file, path,
                                group=convo[0] == "group", conversation=convo)

    def _change_status(self, index):
        self.backend.submit("Đổi trạng thái", self.chat.discovery.set_status, self.status_box.itemData(index))

    def _close_conversation(self):
        if self.selected is None:
            return
        kind, item_id = self.selected
        self.backend.submit("Rời hội thoại", self.chat.leave_group if kind == "group" else self.chat.leave,
                            item_id, done=lambda _: self._sync_view())

    def _end_group(self):
        if self.selected and self.selected[0] == "group":
            self.backend.submit("Đóng phòng nhóm", self.chat.group_manager.close_group,
                                self.selected[1], done=lambda _: self._sync_view())

    def _sync_view(self):
        """Đồng bộ phòng vẫn hiển thị sau khi đóng socket hoặc đóng nhóm."""
        convo = self.selected
        self.backend.view(None)
        self.backend.view(convo, self._limit)

    def _back(self):
        self.backend.submit("Về sảnh", self.backend.back, done=self._display)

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
            ("/files, /download <sender_id> <transfer_id>", "Chọn Tải xuống trên thẻ tệp; Tải lại nếu có lỗi."),
            ("/sendfile <path>, /group sendfile <path>", "Nhấn + Tệp trong hội thoại đang mở."),
            ("/group create, list, open", "Nhấn + Nhóm; danh sách phòng ở sidebar; chọn phòng để mở."),
            ("/group history, members", "Lịch sử trong phòng và nút Thành viên (menu Nhóm ở cửa sổ nhỏ)."),
            ("Lời mời nhóm", "Tự động nhận như CLI; tắt tùy chọn trong mục Lời mời để tự chấp nhận/từ chối."),
            ("/group leave", "Nhấn Rời nhóm để rời riêng. Người tạo có thể đóng phòng trong menu Nhóm."),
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
            offline = set(room.get("offline_members", []))
            for peer_id in sorted(set(room["members"]) | offline, key=self._name):
                text = self._name(peer_id) + ("  ·  Người tạo" if peer_id == room["creator_id"] else "")
                if peer_id in offline:
                    text += "  ·  Mất kết nối"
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
        self._row_widgets = []
        self._tx_labels.clear()
        self._file_cards.clear()
        self.history_button.hide()

    def _scroll_anchor(self):
        bar = self.timeline.verticalScrollBar()
        if bar.maximum() - bar.value() < 30:
            return None
        for key, row in self._row_widgets:
            if row.y() + row.height() > bar.value():
                return key, bar.value() - row.y(), bar.value()
        return None

    def _render_history(self, records, total):
        extra = self._system_messages.get(self.selected, ())
        if extra:
            # Hiển thị thông báo trong phạm vi trang lịch sử đang mở.
            first = records[0].get("timestamp", 0) if total > len(records) and records else 0
            records = sorted([*records, *(item for item in extra if item["timestamp"] >= first)],
                             key=lambda item: item.get("timestamp", 0))
        more = total > self._limit
        self.history_button.setVisible(more)
        if records == self._rendered and not self._view_changed:
            return
        anchor = (self._scroll_positions.pop(self.selected, None) if self._view_changed
                  else self._scroll_anchor())
        if records[:len(self._rendered)] != self._rendered:
            self._clear_messages()
            self.history_button.setVisible(more)
        previous_message = self._rendered[-1] if self._rendered else None
        previous = message_time(previous_message.get("timestamp")) if previous_message else None
        for message in records[len(self._rendered):]:
            when = message_time(message.get("timestamp"))
            if when and (previous is None or previous.date() != when.date()):
                date = "Hôm nay" if when.date() == datetime.now().date() else when.strftime("%d/%m/%Y")
                separator = label(date, "daySeparator")
                self.messages.addWidget(separator, alignment=Qt.AlignmentFlag.AlignHCenter)
            previous = when or previous
            row = self._message_row(message, previous_message)
            previous_message = message
            self.messages.addWidget(row)
            self._row_widgets.append((record_key(message), row))
        self._rendered = records
        self._view_changed = False
        selected = self.selected

        def restore_scroll():
            if selected != self.selected:
                return
            self.messages.activate()
            bar = self.timeline.verticalScrollBar()
            if anchor is None:
                bar.setValue(bar.maximum())
            else:
                key, offset, old_value = anchor
                bar.setValue(next((row.y() + offset for identity, row in self._row_widgets
                                   if identity == key), old_value))

        QTimer.singleShot(0, restore_scroll)

    def _message_row(self, message, previous=None):
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 0, 0, 0)
        if message.get("kind") == "system":
            notice = label(message["display"], "systemLine", wrap=True)
            notice.setAlignment(Qt.AlignmentFlag.AlignCenter)
            notice.setMaximumWidth(540)
            line.addStretch()
            line.addWidget(notice, 4)
            line.addStretch()
            return row
        mine = message["sender_id"] == self.chat.peer_id or message.get("is_me", False)
        grouped = bool(previous and previous.get("kind") != "system"
                       and previous.get("sender_id") == message["sender_id"]
                       and 0 <= message.get("timestamp", 0) - previous.get("timestamp", 0) < 120)
        row.setProperty("groupedMessage", grouped)
        if not mine:
            if grouped:
                line.addSpacing(40)
            else:
                line.addWidget(avatar(message.get("sender_name") or self._name(message["sender_id"]),
                                      message["sender_id"], 32), alignment=Qt.AlignmentFlag.AlignTop)
        line.setSpacing(8)
        line.setAlignment(Qt.AlignmentFlag.AlignRight if mine else Qt.AlignmentFlag.AlignLeft)
        bubble = frame("bubbleOut" if mine else "bubbleIn")
        bubble.setMaximumWidth(560)
        bubble.setProperty("messageText", message.get("content", ""))
        bubble.setProperty("fileBubble", bool(message.get("transfer_id")))
        self._size_bubble(bubble)
        box = QVBoxLayout(bubble)
        box.setContentsMargins(13, 9, 13, 8)
        box.setSpacing(5)
        if not mine and not grouped and self.selected[0] == "group":
            sender = message.get("sender_name") or self._name(message["sender_id"])
            box.addWidget(label(sender, "sender", wrap=True))
        transfer_id = message.get("transfer_id")
        if transfer_id:
            key = message["sender_id"], transfer_id, ""
            metadata = self.transfers.get(key, {}).get("metadata")
            if metadata:
                card = TransferCard(metadata["file_name"], metadata["file_size"],
                                    lambda: self._inline_file_action(key))
                self._file_cards[key] = card
                self._refresh_inline_file(key)
                box.addWidget(card)
            else:
                box.addWidget(label(message["display"], "content", wrap=True))
        else:
            content = label(message["display"], "content", wrap=True)
            content.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            box.addWidget(content)
        stamp = message_time(message.get("timestamp"))
        when = stamp.strftime("%H:%M") if stamp else ""
        if message.get("read_by"):
            self._read_receipts[(self.selected, message["msg_id"])] = set(message["read_by"])
        saved_status = {"queued": "Đang chờ gửi", "sent": "Đã gửi TCP", "failed": "Gửi thất bại"}.get(message.get("tx_state"), "")
        meta = label(" · ".join(part for part in (when, saved_status) if part), "messageMeta")
        if message.get("tx_reason"):
            meta.setToolTip(message["tx_reason"])
        box.addWidget(meta, alignment=Qt.AlignmentFlag.AlignRight)
        if mine and not transfer_id and message.get("msg_id"):
            key = self.selected, message["msg_id"]
            self._tx_labels[key] = meta, when
            self._refresh_tx_label(key)
        line.addWidget(bubble)
        if mine:
            if grouped:
                line.addSpacing(40)
            else:
                line.addWidget(avatar(self.chat.name, self.chat.peer_id, 32),
                               alignment=Qt.AlignmentFlag.AlignTop)
        return row

    def _size_bubble(self, bubble):
        available = max(160, self.timeline.viewport().width() - 88)
        text = bubble.property("messageText") or ""
        desired = (320 if bubble.property("fileBubble") else
                   max(170, max((bubble.fontMetrics().horizontalAdvance(line) for line in text.splitlines()), default=0) + 32))
        limit = max(160, int(available * 0.70))
        bubble.setFixedWidth(min(560, limit, desired))

    def _resize_bubbles(self):
        if self._closing:
            return
        for _, row in self._row_widgets:
            for bubble in row.findChildren(QFrame):
                if bubble.objectName() in ("bubbleOut", "bubbleIn"):
                    self._size_bubble(bubble)
        self.messages.invalidate()
        self.messages.activate()

    def _refresh_tx_label(self, key):
        if key not in self._tx_labels:
            return
        widget, when = self._tx_labels[key]
        outcome = self._send_states.get(key)
        readers = self._read_receipts.get(key, set())
        if not outcome and not readers:
            return
        grouped = key[0][0] == "group"
        status = transport_text(outcome, group=grouped) if outcome else ""
        if readers:
            status = (status + f" · Đã xem: {len(readers)}").strip(" ·") if grouped else "Đã xem"
        widget.setText(" · ".join(part for part in (when, status) if part))
        errors = [f"{self._name(peer)} · {reason}" for peer, reason in (outcome or {"results": {}})["results"].items()
                  if reason is not None]
        widget.setToolTip("Đã xem bởi " + ", ".join(self._name(peer) for peer in sorted(readers)) if readers else
                          chr(10).join(errors) if errors else "Đã ghi xong vào socket TCP.")

    def _track_outcomes(self, store, key, event):
        if "targets" in event:
            store[key] = {"targets": event["targets"], "results": {}}
        elif key in store:
            store[key]["results"][event["peer_id"]] = event["reason"]

    def _system_message(self, convo, text):
        records = self._system_messages.setdefault(convo, deque(maxlen=120))
        stamp = time()
        records.append({"kind": "system", "content": text, "display": text,
                        "sender_id": "system", "msg_id": f"notice-{stamp}-{len(records)}",
                        "timestamp": stamp})

    def _on_event(self, event):
        kind = event["event"]
        if kind == "READY":
            self._ready = True
            self.lan_label.setText("●  Mạng LAN đang hoạt động")
            self.lan_label.setToolTip(f"UDP broadcast · {event['broadcast']}")
            self.lan_label.setStyleSheet("color: #16A34A;")
            self._update_actions()
        elif kind == "PEER_PRESENCE":
            peer = event["peer"]
            peer_id = peer["peer_id"]
            known = peer_id in self.peers
            previous = self.peers.get(peer_id, {}).get("status")
            status = peer["status"]
            self.peers[peer_id] = peer
            if status == "offline":
                self.online.discard(peer_id)
            else:
                self.online.add(peer_id)
            if previous != status:
                text = (f"{peer['name']} đã Offline" if status == "offline" else
                        f"{peer['name']} đang Away" if status == "away" else
                        f"{peer['name']} đã Online trở lại" if known else f"{peer['name']} vừa Online")
                self._show_notice(text, key=("presence", peer_id, status))
            self._update_sidebar()
            self._update_actions()
        elif kind == "TYPING":
            convo = tuple(event["conversation"])
            entries = self._typing_peers.setdefault(convo, {})
            if event["active"]:
                entries[event["peer_id"]] = monotonic() + 5
            else:
                entries.pop(event["peer_id"], None)
            self._refresh_typing()
        elif kind == "MESSAGE_READ":
            convo = tuple(event["conversation"])
            for msg_id in event["msg_ids"]:
                key = convo, msg_id
                self._read_receipts.setdefault(key, set()).add(event["peer_id"])
                self._refresh_tx_label(key)
        elif kind == "PRIVATE_HISTORY_SYNC":
            if event["action"] == "failed":
                self._show_error(event["text"])
            elif event["action"] == "synced" and event.get("count", 0):
                self._show_notice(event["text"], toast=False)
        elif kind == "TCP_STATE":
            self._handle_tcp_event(event)
        elif kind == "PEER_DISCONNECTED":
            peer_id = event["peer_id"]
            self._typing_peers.get(("peer", peer_id), {}).clear()
            self._refresh_typing()
            self._connection_state[peer_id] = "closed"
            self._show_notice(f"{self._name(peer_id)} · {event['reason']}", banner=True)
            self._update_actions()
        elif kind == "NEW_MESSAGE":
            record = event["message"]
            peer_id = event["conversation_id"]
            if peer_id not in self.peers:
                self.peers[peer_id] = {"peer_id": peer_id, "name": record.get("sender_name") or peer_id[:8],
                                       "status": "offline"}
            self._new_message(("peer", peer_id), record)
        elif kind == "MESSAGE_TX":
            key = tuple(event["conversation"]), event["msg_id"]
            self._track_outcomes(self._send_states, key, event)
            self._refresh_tx_label(key)
            if event.get("reason") and key in self._send_states:
                text = transport_text(self._send_states[key], group=key[0][0] == "group")
                self._show_notice(f"{text} · {self._name(event['peer_id'])} · {event['reason']}",
                                  error=True, key=("tx", key))
        elif kind == "FILE_METADATA_TX":
            metadata = event["metadata"]
            key = metadata["sender_id"], metadata["transfer_id"], ""
            self._track_outcomes(self._metadata_states, key, event)
            self._refresh_inline_file(key)
        elif kind == "INVITE_REQUEST":
            self._add_invite(event["id"], event["invitation"])
        elif kind == "INVITE_RESOLVED":
            self._remove_invite(event["id"])
            reason = event["reason"]
            text = {None: "Đã chấp nhận lời mời nhóm", "declined": "Đã từ chối lời mời nhóm",
                    "expired": "Lời mời nhóm đã hết hạn"}.get(reason)
            if text:
                self._show_notice(text, toast=reason is not None)
        elif kind == "GROUP_EVENT":
            self._handle_group_event(event)
        elif kind.startswith("FILE_") and "metadata" in event:
            self._update_transfer(event)
        elif kind in ("FILE_ERROR", "FILE_UPLOAD_ERROR", "NETWORK_ERROR", "HISTORY_ERROR"):
            text = event.get("text") or event["reason"]
            if event.get("conversation"):
                self._system_message(tuple(event["conversation"]), text)
            self._show_error(text)

    def _new_message(self, convo, record):
        if convo != self.selected and record.get("sender_id") != self.chat.peer_id:
            sender = record.get("sender_name") or self._name(record["sender_id"])
            self._show_notice(f"{sender} · {record['content'][:110]}", key=("message", convo))

    def _handle_tcp_event(self, event):
        peer_id, action = event["peer_id"], event["action"]
        self._connection_state[peer_id] = action
        self.peers.setdefault(peer_id, {"peer_id": peer_id, "name": peer_id[:8], "status": "offline"})
        text = {"connecting": "Đang thiết lập kết nối TCP", "incoming": "Có kết nối chat đến",
                "connected": "Đã kết nối TCP", "closed": "Đã ngắt kết nối TCP",
                "rejected": "Peer từ chối kết nối", "failed": "Kết nối TCP thất bại"}[action]
        reason = event["reason"]
        error = action in ("rejected", "failed")
        if error and reason:
            text += f" · {reason}"
        if action != "connecting":
            self._system_message(("peer", peer_id), text)
        self._show_notice(f"{self._name(peer_id)} · {text}", error=error,
                          toast=action != "connecting", banner=action == "closed")
        self._update_actions()

    def _handle_group_event(self, event):
        action, name = event["action"], event["name"]
        convo = ("group", event["group_id"])
        detail = event.get("detail") or {}
        if action in ("message", "sent"):
            self._new_message(convo, detail)
            return
        error = action in ("error", "invite_failed")
        text = ""
        if action == "invited":
            self.archived_rooms.pop(convo[1], None)
            if self.selected == convo:
                self._sync_view()
            text = f"Bạn đã tham gia nhóm {name}."
        elif action in ("invite_accepted", "joined"):
            text = f"{self._name(detail['peer_id'])} đã tham gia nhóm {name}."
        elif action == "left":
            self._typing_peers.get(convo, {}).pop(detail["peer_id"], None)
            self._refresh_typing()
            text = f"{self._name(detail['peer_id'])} đã rời nhóm {name}."
        elif action == "disconnected":
            self._typing_peers.get(convo, {}).pop(detail["peer_id"], None)
            self._refresh_typing()
            text = f"Mất kết nối với {self._name(detail['peer_id'])} trong nhóm {name}."
        elif action == "invite_failed":
            text = f"Lời mời vào {name} · {self._name(detail['peer_id'])} · {detail['reason']}"
        elif action == "closed":
            self._typing_peers.pop(convo, None)
            self._refresh_typing()
            self.archived_rooms[convo[1]] = name
            if self.selected == convo:
                self._sync_view()
            text = f"Bạn đã rời nhóm {name}." if detail.get("left") else f"Phòng {name} đã đóng."
        elif action == "error":
            text = f"Nhóm {name} · {detail['reason']}"
        elif action == "history_synced":
            # Snapshot cập nhật timeline. Đồng bộ nhiều link có thể báo lặp.
            self._show_notice(f"Đã đồng bộ lịch sử nhóm {name}.", toast=False,
                              key=("history", convo), interval=90)
        if text:
            self._system_message(convo, text)
            self._show_notice(text, error=error, banner=action in ("left", "closed"),
                              key=("group", convo, action, detail.get("peer_id")))
        self._update_sidebar()

    def _add_invite(self, request_id, invitation):
        self.invites[request_id] = invitation
        self.invite_drawer.empty.hide()
        row = frame("transferRow")
        line = QHBoxLayout(row)
        line.addWidget(label(f"{invitation.name}\nTừ {self._name(invitation.inviter_id)}",
                             "peerName", wrap=True), 1)
        line.addWidget(button("Từ chối", lambda: self._answer_invite(request_id, False)))
        line.addWidget(button("Tham gia", lambda: self._answer_invite(request_id, True), "accent"))
        self.invite_rows[request_id] = row
        self.invite_drawer.rows.insertWidget(1, row)
        self.invite_badge.setText(str(len(self.invites)))
        self.invite_badge.setVisible(bool(self.invites))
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
        self.invite_badge.setText(str(len(self.invites)))
        self.invite_badge.setVisible(bool(self.invites))

    def _update_transfer(self, event):
        metadata = event["metadata"]
        endpoint = event.get("endpoint", "")
        key = metadata["sender_id"], metadata["transfer_id"], endpoint
        entry = self.transfers.get(key)
        kind = event["event"]
        if kind == "FILE_OFFER_UPDATED" and entry is not None:
            entry["metadata"] = dict(metadata)
            entry["source"] = event["source"]
            return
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
            state, progress, action = f"Từ {event['source']} · chờ tải", None, "Tải xuống"
            if not event.get("silent"):
                self._show_notice(f"{event['source']} chia sẻ {metadata['file_name']}")
        elif kind == "FILE_SHARED":
            outcome = self._metadata_states.get(key)
            state = transport_text(outcome, group=True) if outcome else "Đã chia sẻ metadata"
            progress, action = None, None
            self._show_notice(f"Đã chuẩn bị chia sẻ {metadata['file_name']}", toast=False)
        elif kind in ("FILE_RECEIVED", "FILE_PROGRESS"):
            state, progress, action = f"Đang tải · {percent}%", percent, None
            if kind == "FILE_RECEIVED":
                self._show_notice(f"Đang tải {metadata['file_name']}", toast=False)
        elif kind == "FILE_COMPLETE":
            state, progress, action = "Đã tải · SHA-256 hợp lệ", 100, "Mở thư mục"
            self._show_notice(f"Đã tải và kiểm tra {metadata['file_name']}")
        elif kind == "FILE_SENDING":
            state, progress, action = f"Đang gửi bytes · {percent}%", percent, None
        elif kind == "FILE_SENT":
            state, progress, action = "Đã gửi bytes qua TCP", 100, None
            self._show_notice(f"Đã gửi bytes của {metadata['file_name']}", toast=False,
                              key=("file-sent", key[:2]))
        else:
            state, progress, action = event.get("text", "Truyền tệp thất bại"), None, ("Tải lại" if kind == "FILE_ERROR" and metadata["sender_id"] != self.chat.peer_id and not endpoint else None)
            if kind != "FILE_SEND_FAILED":
                self._show_error(state)
        entry["display_state"] = state, progress, action
        entry["card"].update_state(state, progress, action)
        file_key = *key[:2], ""
        self._refresh_inline_file(file_key)
        if key == file_key and kind in ("FILE_OFFER", "FILE_RECEIVED", "FILE_SHARED"):
            # Lịch sử có thể đã hiện trước khi metadata đến hàng đợi UI.
            if file_key not in self._file_cards and any(
                (row.get("sender_id"), row.get("transfer_id"), "") == file_key for row in self._rendered
            ):
                self._scroll_positions[self.selected] = self._scroll_anchor()
                self._view_changed = True
                self._clear_messages()
        if kind in ("FILE_COMPLETE", "FILE_SHARED"):
            path = event.get("path") or event.get("local_path")
            if path:
                entry["preview_path"] = path
                self.backend.request_preview(path)
        self._refresh_transfer_badge()
        self._update_information()

    def _refresh_inline_file(self, key):
        entry = self.transfers.get(key)
        if not entry:
            return
        card = self._file_cards.get(key)
        state, progress, action = entry["display_state"]
        outcome = self._metadata_states.get(key)
        if outcome:
            state = f"Metadata · {transport_text(outcome, group=True)}"
            entry["card"].update_state(state, progress, action)
        if key[0] == self.chat.peer_id:
            uploads = [value for transfer_key, value in self.transfers.items()
                       if transfer_key[:2] == key[:2] and transfer_key[2]]
            if uploads:
                active = [item["display_state"][1] for item in uploads
                          if item["event"] == "FILE_SENDING"]
                sent = sum(item["event"] == "FILE_SENT" for item in uploads)
                failed = sum(item["event"] == "FILE_SEND_FAILED" for item in uploads)
                upload = [f"Đã gửi bytes: {sent}"]
                if active:
                    upload.append(f"Đang gửi: {len(active)}")
                if failed:
                    upload.append(f"Lỗi: {failed}")
                state += chr(10) + " · ".join(upload)
                progress = min(active) if active else (100 if sent and not failed else None)
                action = "Chi tiết"
        if card:
            card.update_state(state, progress, action)
            path = entry.get("preview_path")
            if path in self._preview_images:
                card.set_preview(self._preview_images[path], lambda: self._open_image(path))

    def _inline_file_action(self, key):
        if key[0] == self.chat.peer_id:
            self.transfer_drawer.show()
        else:
            self._transfer_action(key)

    def _refresh_transfer_badge(self):
        relevant = ("FILE_OFFER", "FILE_RECEIVED", "FILE_PROGRESS", "FILE_SENDING", "STARTING_DOWNLOAD")
        count = sum(entry["event"] in relevant for entry in self.transfers.values())
        self._rail_badge("Files", count)

    def _transfer_action(self, key):
        entry = self.transfers[key]
        if entry["event"] == "FILE_COMPLETE":
            folder = Path(entry["path"]).resolve().parent
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
                self._show_error(f"Không mở được thư mục {folder}")
        elif entry["event"] in ("FILE_OFFER", "FILE_ERROR"):
            previous = entry["event"]
            previous_display = entry["display_state"]
            entry["event"] = "STARTING_DOWNLOAD"
            entry["display_state"] = ("Đang chuẩn bị tải", None, None)
            entry["card"].update_state(*entry["display_state"])
            self._refresh_inline_file(key)

            def restore():
                entry["event"] = previous
                entry["display_state"] = previous_display
                entry["card"].update_state(*entry["display_state"])
                self._refresh_inline_file(key)
            self.backend.submit("Tải tệp", self.chat.download_offered_file,
                                entry["metadata"]["sender_id"], entry["metadata"]["transfer_id"],
                                failed=restore)

    def _preview_ready(self, path, image):
        if image.isNull():
            return
        if len(self._preview_images) >= 32:
            self._preview_images.pop(next(iter(self._preview_images)))
        self._preview_images[path] = image
        for key, entry in self.transfers.items():
            if entry.get("preview_path") == path:
                entry["card"].set_preview(image, lambda path=path: self._open_image(path))
                self._refresh_inline_file(key)

    def _open_image(self, path):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).resolve()))):
            self._show_error("Không mở được ảnh trên máy.")

    def _refresh_typing(self):
        now = monotonic()
        for convo, peers in list(self._typing_peers.items()):
            for peer_id, expiry in list(peers.items()):
                if expiry <= now:
                    del peers[peer_id]
            if not peers:
                del self._typing_peers[convo]
        peers = self._typing_peers.get(self.selected, {})
        names = [self._name(peer_id) for peer_id in peers]
        self.typing_label.setText((", ".join(names[:3]) + " đang soạn tin…") if names else "")

    def _activity_tick(self):
        """GUI: chỉ xác nhận các bubble đang nhìn thấy trong cửa sổ hoạt động."""
        self._refresh_typing()
        if not self._ready or self._closing:
            return
        now = monotonic()
        focused = (self.isActiveWindow() and not self.isMinimized()
                   and QApplication.activeModalWidget() is None)
        active = bool(focused and self.selected and self.composer.hasFocus()
                      and self._last_edit_convo == self.selected and now - self._last_edit < 3
                      and self.composer.toPlainText().strip())
        ids = []
        if focused and self.selected is not None:
            visible = set()
            height = self.timeline.viewport().height()
            for identity, row in self._row_widgets:
                top = row.mapTo(self.timeline.viewport(), QPoint(0, 0)).y()
                if top < height and top + row.height() > 0:
                    visible.add(identity)
            ids = [row["msg_id"] for row in self._rendered
                   if record_key(row) in visible and row.get("kind", "text") == "text"
                   and row.get("sender_id") != self.chat.peer_id and row.get("msg_id")]
        payload = self.selected, active, tuple(ids)
        previous = self._last_activity
        if previous and previous[0] != self.selected:
            self.backend.post_activity(previous[0], False, [])
        if payload != previous or (self.selected and now - self._last_activity_time >= 2):
            self.backend.post_activity(self.selected, active, ids)
            self._last_activity = payload
            self._last_activity_time = now

    def _show_error(self, text):
        if not self._ready:
            self.lan_label.setText("●  KHÔNG MỞ ĐƯỢC LAN")
        self._show_notice(text, error=True)

    def _open_notifications(self):
        self._notice_unseen = 0
        self._rail_badge("Notifications", 0)
        self.notice_button.setToolTip("Trung tâm thông báo")
        self.notice_drawer.show()

    def _show_notice(self, text, *, error=False, banner=False, toast=True, key=None, interval=4):
        now = monotonic()
        key = key or text
        if now - self._notice_times.get(key, -float("inf")) < interval:
            return
        self._notice_times[key] = now
        if len(self._notice_times) > 200:
            self._notice_times = {k: stamp for k, stamp in self._notice_times.items() if now - stamp < 90}
        if error or banner:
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
        if len(self.notices) > 80:
            self.notices.pop(0).deleteLater()
        if not self.notice_drawer.isVisible():
            self._notice_unseen += 1
            self._rail_badge("Notifications", self._notice_unseen)
            self.notice_button.setToolTip(f"{self._notice_unseen} thông báo mới")
        if toast:
            self._pending_toasts.append((now, text, error))
            if not self.toast_timer.isActive():
                self._advance_toast()

    def _advance_toast(self):
        while self._pending_toasts and monotonic() - self._pending_toasts[0][0] > 6:
            self._pending_toasts.popleft()
        if not self._pending_toasts:
            self.toast.hide()
            return
        _, text, error = self._pending_toasts.popleft()
        self.toast.setProperty("severity", "error" if error else "info")
        self.toast.style().unpolish(self.toast)
        self.toast.style().polish(self.toast)
        self.toast_text.setText(text[:200])
        self._place_toast()
        self.toast.show()
        self.toast.raise_()
        self.toast_timer.start()

    def _place_toast(self):
        width = min(360, self.centralWidget().width() // 2)
        self.toast.setFixedWidth(width)
        self.toast.adjustSize()
        self.toast.move(self.centralWidget().width() - width - 18,
                        self.centralWidget().height() - self.toast.height() - 112)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "information_dialog"):
            wide = self.width() >= 1100
            if wide and self.information.parentWidget() is not self.splitter:
                self.splitter.addWidget(self.information)
                self.information_dialog.hide()
            if not self.information_dialog.isVisible():
                self.information.setVisible(self._info_requested and wide)
        if hasattr(self, "composer"):
            compact = self.width() < 900
            self.sidebar.setMaximumWidth(240 if compact else 320)
            if compact:
                sizes = self.splitter.sizes()
                sizes[0], sizes[1] = 240, max(1, self.splitter.width() - 241)
                sizes[2:] = [0] * (len(sizes) - 2)
                self.splitter.setSizes(sizes)
            self._update_actions()
            self._place_toast()
            QTimer.singleShot(0, self._resize_bubbles)
            QTimer.singleShot(0, self._resize_composer)
            QTimer.singleShot(0, self._update_actions)

    def closeEvent(self, event):
        if self._can_close:
            super().closeEvent(event)
            return
        event.ignore()
        if not self._closing:
            self._closing = True
            self.activity_timer.stop()
            self._update_actions()
            for drawer in (self.notice_drawer, self.invite_drawer, self.transfer_drawer):
                drawer.hide()
            self._show_notice("Đang đóng phiên LAN Chat…", banner=True, toast=False)
            self.backend.shutdown()

    def _finish_close(self):
        self._can_close = True
        self.close()


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="LAN Chat Desktop")
    parser.add_argument("--name", required=True, help="Tên hiển thị của bạn")
    parser.add_argument("--port", type=int, default=DEFAULT_TCP_PORT, help="Cổng TCP")
    parser.add_argument("--broadcast", default=BROADCAST_IP, help="auto hoặc IPv4 broadcast")
    parser.add_argument("--downloads-dir", default="downloads", help="Thư mục tệp nhận")
    parser.add_argument("--profile", default="default", help="Profile cục bộ; mỗi phiên chạy đồng thời dùng profile riêng")
    args = parser.parse_args()
    if not args.name.strip() or not 1 <= args.port <= 65535:
        parser.error("Tên phải có nội dung và cổng TCP nằm trong khoảng 1–65535")
    app = QApplication(sys.argv[:1])
    apply_theme(app)
    try:
        backend = GuiBackend(args.name.strip(), args.port, args.broadcast, args.downloads_dir,
                             profile_dir=profile_path(args.profile))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    window = MainWindow(backend)
    window.show()
    backend.start()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
