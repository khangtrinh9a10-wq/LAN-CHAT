"""Design tokens và giao diện sáng của LAN Chat."""
from PySide6.QtGui import QColor, QPalette

COLORS = {
    "primary": "#6D45C6", "primary_hover": "#5B35B5", "selected": "#F3EFFB",
    "background": "#F7F7FA", "surface": "#FFFFFF", "text": "#272431",
    "muted": "#706B7B", "border": "#ECEAF1", "incoming": "#F5F4F7",
    "online": "#23854B", "away": "#986215", "offline": "#746F80", "error": "#C52F46",
}
AVATAR_COLORS = ("#E9E1FA", "#DFF0E8", "#FBE4DD", "#E2EAF9", "#F5E8C9")

def apply_theme(app):
    app.setStyle("Fusion")
    palette = QPalette()
    for role, value in {
        "Window": COLORS["background"], "WindowText": COLORS["text"],
        "Base": COLORS["surface"], "AlternateBase": COLORS["incoming"],
        "Text": COLORS["text"], "Button": COLORS["surface"], "ButtonText": COLORS["text"],
        "Highlight": COLORS["selected"], "HighlightedText": COLORS["text"],
        "PlaceholderText": COLORS["muted"],
    }.items():
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(value))
    app.setPalette(palette)
    app.setStyleSheet(LIGHT_STYLE)

LIGHT_STYLE = """
QWidget { font-family: "Segoe UI"; font-size: 14px; color: @text; }
QMainWindow, QDialog { background: @surface; }
QToolTip { background: @text; color: white; border: none; padding: 8px; }
QFrame#rail { background: #FAF9FC; border-right: 1px solid @border; }
QFrame#sidebar { background: @surface; border-right: 1px solid @border; }
QFrame#chat, QWidget#timelineCanvas { background: @surface; }
QFrame#chatHeader { background: @surface; border-bottom: 1px solid @border; }
QWidget#composerFooter { background: @surface; }
QFrame#composerPanel { background: @background; border: 1px solid @border; border-radius: 28px; }
QFrame#banner { background: @selected; border: 1px solid #D9CCF2; border-radius: 8px; }
QFrame#banner[severity="error"] { background: #FFF1F3; border-color: #F4BBC5; }
QFrame#bubbleIn { background: @incoming; border: 1px solid @incoming; border-radius: 10px; }
QFrame#bubbleOut { background: @primary; border: 1px solid @primary; border-radius: 10px; }
QFrame#transferRow { background: @surface; border: 1px solid @border; border-radius: 10px; }
QLabel#brand { font-size: 23px; font-weight: 700; color: @text; }
QLabel#heading { font-size: 18px; font-weight: 650; }
QLabel#hero { font-size: 27px; font-weight: 700; }
QLabel#eyebrow { color: @muted; font-size: 12px; font-weight: 600; padding-top: 8px; }
QLabel#muted, QLabel#status, QLabel#rowStatus, QLabel#messageMeta { color: @muted; font-size: 12px; }
QLabel#peerName { font-weight: 650; }
QLabel#sender { color: @primary; font-size: 12px; font-weight: 650; }
QLabel#preview { color: @muted; font-size: 12px; }
QLabel#fileKind { background: @selected; color: @primary; font-size: 11px; font-weight: 700; border-radius: 8px; }
QLabel#badge { background: @primary; color: white; border-radius: 10px; padding: 2px 6px; font-size: 12px; font-weight: 650; }
QLabel#unreadTotal { color: @primary; font-size: 20px; font-weight: 650; }
QLabel#mark { background: @primary; color: white; border-radius: 10px; font-weight: 700; font-size: 14px; }
QPushButton, QComboBox {
    background: @surface; border: 1px solid @border; border-radius: 8px;
    padding: 8px 12px; color: @text; min-height: 20px;
}
QPushButton:hover, QComboBox:hover { background: @selected; border-color: #D9CCF2; }
QPushButton:pressed { background: #E7DDF7; }
QPushButton:focus, QComboBox:focus, QListWidget:focus { border: 2px solid @primary; }
QPushButton:disabled, QComboBox:disabled { color: #85808E; background: #F2F1F5; border-color: @border; }
QPushButton#accent { background: @primary; border-color: @primary; color: white; font-weight: 650; }
QPushButton#accent:hover { background: @primary_hover; border-color: @primary_hover; }
QPushButton#accent:focus { border: 2px solid #392065; }
QPushButton#accent:disabled { background: #E3DBF2; border-color: #E3DBF2; color: #6F6287; }
QPushButton#attachAction { background: transparent; border: 2px solid transparent; border-radius: 22px; padding: 0px; min-width: 40px; max-width: 40px; min-height: 40px; max-height: 40px; }
QPushButton#attachAction:hover { background: @selected; }
QPushButton#attachAction:pressed { background: #E7DDF7; }
QPushButton#attachAction:focus { border-color: @primary; }
QPushButton#sendAction { background: @primary_hover; border: 2px solid @primary_hover; border-radius: 22px; padding: 0px; min-width: 40px; max-width: 40px; min-height: 40px; max-height: 40px; }
QPushButton#sendAction:hover { background: #4C2A9C; border-color: #4C2A9C; }
QPushButton#sendAction:pressed { background: #42228D; border-color: #42228D; }
QPushButton#sendAction:focus { border: 2px solid #C5B2EF; }
QPushButton#sendAction:disabled { background: #E3DBF2; border-color: #E3DBF2; }
QPushButton#railAction { background: transparent; border: 2px solid transparent; padding: 6px; border-radius: 10px; }
QPushButton#railAction:hover { background: @selected; }
QPushButton#railAction:checked { background: #EAE2F8; border-left: 2px solid @primary; }
QPushButton#railAction:focus, QPushButton#iconAction:focus { border: 2px solid @primary; }
QPushButton#iconAction { background: transparent; border: 2px solid transparent; padding: 7px; border-radius: 8px; }
QPushButton#iconAction:hover { background: @selected; }
QPushButton#filter { border: 1px solid transparent; background: transparent; color: @muted; padding: 6px 8px; font-size: 12px; min-height: 16px; }
QPushButton#filter:checked { color: @primary; background: @selected; font-weight: 650; }
QPushButton#filter:focus { border-color: @primary; }
QPushButton#dismiss { background: transparent; border: 1px solid transparent; padding: 4px 8px; font-size: 18px; }
QPushButton#dismiss:focus { border-color: @primary; }
QComboBox QAbstractItemView { background: @surface; selection-background-color: @selected; selection-color: @text; }
QComboBox#selfStatus { padding: 0px; border: none; font-size: 12px; }
QComboBox#selfStatus::drop-down { width: 10px; border: none; }
QMenu { background: @surface; border: 1px solid @border; padding: 6px; }
QMenu::item { padding: 8px 16px; border-radius: 6px; }
QMenu::item:selected { background: @selected; }
QLineEdit, QPlainTextEdit { background: @background; color: @text; border: 1px solid @border; border-radius: 8px; padding: 9px; selection-background-color: @primary; selection-color: white; }
QLineEdit:focus, QPlainTextEdit:focus { border: 1px solid @primary; }
QPlainTextEdit#composer { background: transparent; border: none; padding: 6px 0px; }
QListWidget { background: transparent; border: 2px solid transparent; }
QListWidget::item { border-radius: 9px; padding: 1px; }
QListWidget::item:hover { background: #F9F7FC; }
QListWidget::item:selected { background: @selected; color: @text; }
QScrollArea { border: none; background: transparent; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }
QScrollBar::handle:vertical { background: #D8D4E0; border-radius: 3px; min-height: 28px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QSplitter::handle { background: @border; }
QProgressBar { background: #ECE7F4; border: none; border-radius: 4px; text-align: center; color: @text; font-size: 12px; }
QProgressBar::chunk { background: @primary; border-radius: 4px; }
QLabel#systemLine { color: @muted; background: @background; border-radius: 10px; padding: 5px 12px; font-size: 12px; }
QLabel#daySeparator { color: @muted; font-size: 12px; padding: 14px 12px; }
QFrame#toast { background: @surface; border: 1px solid #D9CCF2; border-radius: 10px; }
QFrame#toast[severity="error"] { background: #FFF1F3; border-color: #F4BBC5; }
QFrame#toast QLabel { color: @text; }
QPushButton#imagePreview { padding: 4px; background: transparent; border-radius: 8px; }
QLabel#typingIndicator { color: @primary; font-size: 12px; }
QFrame#bubbleOut QLabel { color: white; }
QFrame#bubbleOut QFrame#transferRow QLabel { color: @text; }
QWidget#informationBody, QFrame#information { background: @surface; }
QFrame#information { border-left: 1px solid @border; }
QLabel#lanStatus { background: #EFF8F1; color: @online; padding: 10px; border-radius: 8px; font-size: 12px; }
"""
for _name in sorted(COLORS, key=len, reverse=True):
    _value = COLORS[_name]
    LIGHT_STYLE = LIGHT_STYLE.replace("@" + _name, _value)
