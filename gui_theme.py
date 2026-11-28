"""Màu sắc cho giao diện desktop LAN Chat."""

from PySide6.QtGui import QColor, QPalette


def apply_theme(app):
    app.setStyle("Fusion")
    palette = QPalette()
    colors = {
        "Window": "#0e1823", "WindowText": "#e3eef8", "Base": "#101d2a",
        "AlternateBase": "#172634", "Text": "#e3eef8", "Button": "#252d42",
        "ButtonText": "#e3eef8", "Highlight": "#256897", "HighlightedText": "#ffffff",
    }
    for role, color in colors.items():
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(color))
    app.setPalette(palette)
    app.setStyleSheet(DARK_STYLE)


DARK_STYLE = """
QWidget { font-family: "Segoe UI"; font-size: 13px; color: #e3eef8; }
QMainWindow, QDialog { background: #0e1823; }
QToolTip { background: #242a3d; color: #eff2fd; border: 1px solid #424c68; padding: 5px; }
QFrame#rail { background: #111d29; border-right: 1px solid #272e43; }
QFrame#sidebar { background: #172634; }
QFrame#chat { background: #101d2a; }
QWidget#timelineCanvas { background: #101d2a; }
QFrame#chatHeader { background: #172635; border-bottom: 1px solid #293147; }
QFrame#footer, QFrame#composerPanel { background: #172635; border: 1px solid #2b344c; border-radius: 10px; }
QFrame#banner { background: #232b47; border: 1px solid #464f79; border-radius: 8px; }
QFrame#banner[severity="error"] { background: #382735; border: 1px solid #734559; }
QFrame#bubbleIn { background: #213449; border: 1px solid #303c55; border-radius: 12px; }
QFrame#bubbleOut { background: #17496a; border: 1px solid #24618b; border-radius: 12px; }
QFrame#transferRow { background: #1d2436; border: 1px solid #303a53; border-radius: 9px; }
QLabel#brand { font-size: 24px; font-weight: 700; color: #f3f8fc; }
QLabel#heading { font-size: 19px; font-weight: 700; }
QLabel#hero { font-size: 28px; font-weight: 700; color: #eef7ff; }
QLabel#eyebrow { color: #a5bbce; font-size: 11px; font-weight: 700; }
QLabel#muted { color: #9fb6c9; font-size: 12px; }
QLabel#status { color: #a8bbce; font-size: 11px; font-weight: 650; }
QLabel#peerName, QLabel#sender { font-weight: 650; }
QLabel#sender { color: #82caf2; font-size: 11px; }
QLabel#badge { background: #1674ad; color: #ffffff; border-radius: 10px; padding: 2px 7px; font-size: 11px; font-weight: 700; }
QLabel#mark { background: #177eb8; color: white; border-radius: 13px; font-weight: 700; font-size: 18px; }
QPushButton, QComboBox {
    background: #252d42; border: 1px solid #37415b; border-radius: 7px;
    padding: 6px 10px; color: #edf0fa;
}
QPushButton:hover, QComboBox:hover { background: #303a55; }
QPushButton:pressed { background: #394461; }
QPushButton:disabled, QComboBox:disabled { color: #7e89a4; background: #1e2537; border-color: #2a3349; }
QPushButton#accent { background: #167ab4; border-color: #2f94cb; color: white; font-weight: 700; }
QPushButton#accent:hover { background: #1a8dc7; }
QPushButton#accent:disabled { background: #244153; border-color: #325267; color: #aca7c4; }
QPushButton#railAction { background: transparent; color: #c4c8dc; border: none; padding: 7px 3px; border-radius: 8px; font-size: 11px; }
QPushButton#railAction:hover { background: #303650; color: white; }
QPushButton#dismiss { background: transparent; border: none; font-size: 17px; padding: 2px 6px; }
QComboBox QAbstractItemView { background: #232b40; selection-background-color: #20567b; }
QMenu { background: #232b40; border: 1px solid #3b4561; padding: 4px; }
QMenu::item { padding: 7px 16px; border-radius: 4px; }
QMenu::item:selected { background: #20567b; }
QLineEdit, QPlainTextEdit { background: #141a29; color: #eef0fa; border: 1px solid #303a52; border-radius: 8px; padding: 8px; selection-background-color: #256897; }
QLineEdit:focus, QPlainTextEdit:focus { border: 1px solid #399acb; }
QPlainTextEdit#composer { background: transparent; border: none; padding: 6px 1px; }
QListWidget { background: transparent; border: none; outline: 0; }
QListWidget::item { border-radius: 8px; padding: 3px; }
QListWidget::item:hover { background: #1e3449; }
QListWidget::item:selected { background: #1e4b6d; color: #ffffff; }
QScrollArea { border: none; background: transparent; }
QScrollBar:vertical { background: transparent; width: 9px; margin: 2px; }
QScrollBar::handle:vertical { background: #42607a; border-radius: 3px; min-height: 25px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QSplitter::handle { background: #2a3146; }
QProgressBar { background: #111727; border: none; border-radius: 4px; text-align: center; color: #edeafd; }
QProgressBar::chunk { background: #4cc7ba; border-radius: 4px; }
QLabel#preview { color: #afc0d0; font-size: 12px; }
QLabel#rowStatus { color: #98adbf; font-size: 10px; }
QLabel#messageMeta { color: #c2d2e3; font-size: 11px; }
QLabel#systemLine, QLabel#daySeparator {
    color: #b8cfdf; background: #1c3040; border-radius: 10px; padding: 4px 10px;
}
QLabel#daySeparator { font-size: 11px; font-weight: 700; }
QFrame#toast { background: #244963; border: 1px solid #3b6380; border-radius: 12px; }
QFrame#toast[severity="error"] { background: #422a37; border-color: #925671; }
QFrame#toast QLabel { color: #f1f7fb; }
QFrame#bubbleOut, QFrame#bubbleIn { border-radius: 14px; }
"""
