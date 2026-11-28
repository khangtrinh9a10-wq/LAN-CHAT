"""Màu sắc cho giao diện desktop LAN Chat."""

from PySide6.QtGui import QColor, QPalette


def apply_theme(app):
    app.setStyle("Fusion")
    palette = QPalette()
    colors = {
        "Window": "#F8FAFC", "WindowText": "#1E293B", "Base": "#F8FAFC",
        "AlternateBase": "#FFFFFF", "Text": "#1E293B", "Button": "#FFFFFF",
        "ButtonText": "#1E293B", "Highlight": "#2563EB", "HighlightedText": "#ffffff",
    }
    for role, color in colors.items():
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(color))
    app.setPalette(palette)
    app.setStyleSheet(LIGHT_STYLE)


LIGHT_STYLE = """
QWidget { font-family: "Segoe UI"; font-size: 13px; color: #1E293B; }
QMainWindow, QDialog { background: #F8FAFC; }
QToolTip { background: #FFFFFF; color: #1E293B; border: 1px solid #E2E8F0; padding: 5px; }
QFrame#rail { background: #FFFFFF; border-right: 1px solid #E2E8F0; }
QFrame#sidebar { background: #FFFFFF; }
QFrame#chat { background: #F8FAFC; }
QWidget#timelineCanvas { background: #F8FAFC; }
QFrame#chatHeader { background: #FFFFFF; border-bottom: 1px solid #E2E8F0; }
QFrame#footer, QFrame#composerPanel { background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 10px; }
QFrame#banner { background: #EFF6FF; border: 1px solid #BFDBFE; border-radius: 8px; }
QFrame#banner[severity="error"] { background: #FFF1F2; border: 1px solid #FECDD3; }
QFrame#bubbleIn { background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 12px; }
QFrame#bubbleOut { background: #2563EB; border: 1px solid #2563EB; border-radius: 12px; }
QFrame#transferRow { background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 9px; }
QLabel#brand { font-size: 24px; font-weight: 700; color: #1E293B; }
QLabel#heading { font-size: 19px; font-weight: 700; }
QLabel#hero { font-size: 28px; font-weight: 700; color: #1E293B; }
QLabel#eyebrow { color: #64748B; font-size: 11px; font-weight: 700; }
QLabel#muted { color: #64748B; font-size: 12px; }
QLabel#status { color: #64748B; font-size: 11px; font-weight: 650; }
QLabel#peerName, QLabel#sender { font-weight: 650; }
QLabel#sender { color: #2563EB; font-size: 11px; }
QLabel#badge { background: #2563EB; color: #ffffff; border-radius: 10px; padding: 2px 7px; font-size: 11px; font-weight: 700; }
QLabel#mark { background: #2563EB; color: white; border-radius: 13px; font-weight: 700; font-size: 18px; }
QPushButton, QComboBox {
    background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 7px;
    padding: 6px 10px; color: #1E293B;
}
QPushButton:hover, QComboBox:hover { background: #EFF6FF; }
QPushButton:pressed { background: #DBEAFE; }
QPushButton:disabled, QComboBox:disabled { color: #94A3B8; background: #F1F5F9; border-color: #E2E8F0; }
QPushButton#accent { background: #2563EB; border-color: #2563EB; color: white; font-weight: 700; }
QPushButton#accent:hover { background: #1D4ED8; }
QPushButton#accent:disabled { background: #DBEAFE; border-color: #BFDBFE; color: #64748B; }
QPushButton#railAction { background: transparent; color: #64748B; border: none; padding: 7px 3px; border-radius: 8px; font-size: 11px; }
QPushButton#railAction:hover { background: #EFF6FF; color: white; }
QPushButton#dismiss { background: transparent; border: none; font-size: 17px; padding: 2px 6px; }
QComboBox QAbstractItemView { background: #FFFFFF; selection-background-color: #EFF6FF; }
QMenu { background: #FFFFFF; border: 1px solid #E2E8F0; padding: 4px; }
QMenu::item { padding: 7px 16px; border-radius: 4px; }
QMenu::item:selected { background: #EFF6FF; }
QLineEdit, QPlainTextEdit { background: #F8FAFC; color: #1E293B; border: 1px solid #E2E8F0; border-radius: 8px; padding: 8px; selection-background-color: #2563EB; }
QLineEdit:focus, QPlainTextEdit:focus { border: 1px solid #2563EB; }
QPlainTextEdit#composer { background: transparent; border: none; padding: 6px 1px; }
QListWidget { background: transparent; border: none; outline: 0; }
QListWidget::item { border-radius: 8px; padding: 3px; }
QListWidget::item:hover { background: #F1F5F9; }
QListWidget::item:selected { background: #EFF6FF; color: #ffffff; }
QScrollArea { border: none; background: transparent; }
QScrollBar:vertical { background: transparent; width: 9px; margin: 2px; }
QScrollBar::handle:vertical { background: #CBD5E1; border-radius: 3px; min-height: 25px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QSplitter::handle { background: #E2E8F0; }
QProgressBar { background: #E2E8F0; border: none; border-radius: 4px; text-align: center; color: #1E293B; }
QProgressBar::chunk { background: #2563EB; border-radius: 4px; }
QLabel#preview { color: #64748B; font-size: 12px; }
QLabel#rowStatus { color: #94A3B8; font-size: 10px; }
QLabel#messageMeta { color: #64748B; font-size: 11px; }
QLabel#systemLine, QLabel#daySeparator {
    color: #64748B; background: #E8EFF7; border-radius: 10px; padding: 4px 10px;
}
QLabel#daySeparator { font-size: 11px; font-weight: 700; }
QFrame#toast { background: #EFF6FF; border: 1px solid #BFDBFE; border-radius: 12px; }
QFrame#toast[severity="error"] { background: #FFF1F2; border-color: #FECDD3; }
QFrame#toast QLabel { color: #1E293B; }
QFrame#bubbleOut, QFrame#bubbleIn { border-radius: 14px; }
QPushButton#imagePreview { padding: 4px; background: transparent; border-radius: 8px; }
QLabel#typingIndicator { color: #2563EB; font-size: 12px; font-style: italic; }
QFrame#bubbleOut QLabel { color: #FFFFFF; }
QFrame#bubbleOut QFrame#transferRow QLabel { color: #1E293B; }
QWidget#informationBody { background: #FFFFFF; }
QFrame#information { background: #FFFFFF; border-left: 1px solid #E2E8F0; }
QPushButton#railAction:checked { background: #DBEAFE; color: #2563EB; }
QLabel#lanStatus { background: #F0FDF4; color: #16A34A; padding: 10px; border-radius: 8px; }
QFrame#sidebar { border-right: 1px solid #E2E8F0; }
QLabel#brand { font-size: 22px; }
"""
