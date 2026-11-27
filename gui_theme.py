"""Màu sắc cho giao diện desktop LAN Chat."""

from PySide6.QtGui import QColor, QPalette


def apply_theme(app):
    app.setStyle("Fusion")
    palette = QPalette()
    colors = {
        "Window": "#111420", "WindowText": "#e8ebf5", "Base": "#101421",
        "AlternateBase": "#1a2030", "Text": "#e8ebf5", "Button": "#252d42",
        "ButtonText": "#e8ebf5", "Highlight": "#6054ae", "HighlightedText": "#ffffff",
    }
    for role, color in colors.items():
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(color))
    app.setPalette(palette)
    app.setStyleSheet(DARK_STYLE)


DARK_STYLE = """
QWidget { font-family: "Segoe UI"; font-size: 13px; color: #e8ebf5; }
QMainWindow, QDialog { background: #111420; }
QToolTip { background: #242a3d; color: #eff2fd; border: 1px solid #424c68; padding: 5px; }
QFrame#rail { background: #151926; border-right: 1px solid #272e43; }
QFrame#sidebar { background: #1a2030; }
QFrame#chat { background: #101421; }
QWidget#timelineCanvas { background: #101421; }
QFrame#chatHeader { background: #171d2c; border-bottom: 1px solid #293147; }
QFrame#footer, QFrame#composerPanel { background: #171d2c; border: 1px solid #2b344c; border-radius: 10px; }
QFrame#banner { background: #232b47; border: 1px solid #464f79; border-radius: 8px; }
QFrame#banner[severity="error"] { background: #382735; border: 1px solid #734559; }
QFrame#bubbleIn { background: #222b40; border: 1px solid #303c55; border-radius: 12px; }
QFrame#bubbleOut { background: #3b3672; border: 1px solid #53498a; border-radius: 12px; }
QFrame#transferRow { background: #1d2436; border: 1px solid #303a53; border-radius: 9px; }
QLabel#brand { font-size: 25px; font-weight: 750; color: #f4f3ff; }
QLabel#heading { font-size: 19px; font-weight: 700; }
QLabel#hero { font-size: 28px; font-weight: 700; color: #f1efff; }
QLabel#eyebrow { color: #b4a8fd; font-size: 11px; font-weight: 700; }
QLabel#muted { color: #a7b0c9; font-size: 12px; }
QLabel#status { color: #b8adff; font-size: 11px; font-weight: 650; }
QLabel#peerName, QLabel#sender { font-weight: 650; }
QLabel#sender { color: #d1c6ff; font-size: 11px; }
QLabel#badge { background: #7166d6; color: #ffffff; border-radius: 10px; padding: 2px 7px; font-size: 11px; font-weight: 700; }
QLabel#mark { background: #7563df; color: white; border-radius: 13px; font-weight: 800; font-size: 20px; }
QPushButton, QComboBox {
    background: #252d42; border: 1px solid #37415b; border-radius: 7px;
    padding: 6px 10px; color: #edf0fa;
}
QPushButton:hover, QComboBox:hover { background: #303a55; }
QPushButton:pressed { background: #394461; }
QPushButton:disabled, QComboBox:disabled { color: #7e89a4; background: #1e2537; border-color: #2a3349; }
QPushButton#accent { background: #7868e7; border-color: #8a79ed; color: white; font-weight: 700; }
QPushButton#accent:hover { background: #8a7af0; }
QPushButton#accent:disabled { background: #35334f; border-color: #474561; color: #aca7c4; }
QPushButton#railAction { background: transparent; color: #c4c8dc; border: none; padding: 7px 3px; border-radius: 8px; font-size: 11px; }
QPushButton#railAction:hover { background: #303650; color: white; }
QPushButton#dismiss { background: transparent; border: none; font-size: 17px; padding: 2px 6px; }
QComboBox QAbstractItemView { background: #232b40; selection-background-color: #554c8b; }
QMenu { background: #232b40; border: 1px solid #3b4561; padding: 4px; }
QMenu::item { padding: 7px 16px; border-radius: 4px; }
QMenu::item:selected { background: #554c8b; }
QLineEdit, QPlainTextEdit { background: #141a29; color: #eef0fa; border: 1px solid #303a52; border-radius: 8px; padding: 8px; selection-background-color: #6054ae; }
QLineEdit:focus, QPlainTextEdit:focus { border: 1px solid #8676ea; }
QPlainTextEdit#composer { background: transparent; border: none; padding: 6px 1px; }
QListWidget { background: transparent; border: none; outline: 0; }
QListWidget::item { border-radius: 8px; padding: 3px; }
QListWidget::item:hover { background: #242e43; }
QListWidget::item:selected { background: #323752; color: #ffffff; }
QScrollArea { border: none; background: transparent; }
QScrollBar:vertical { background: transparent; width: 9px; margin: 2px; }
QScrollBar::handle:vertical { background: #424b67; border-radius: 3px; min-height: 25px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QSplitter::handle { background: #2a3146; }
QProgressBar { background: #111727; border: none; border-radius: 4px; text-align: center; color: #edeafd; }
QProgressBar::chunk { background: #6acaac; border-radius: 4px; }
"""
