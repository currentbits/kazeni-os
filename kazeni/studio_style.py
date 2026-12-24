"""Wind palette and line icons for the Studio workspace."""
from functools import lru_cache

from PySide6 import QtGui as G

from .controller import ROOT

ACCENT = "#ffb17a"
MINT = "#92d8bd"
INK = "#f7f2e7"
MUTED = "#a9b8b8"
EDITOR = "#101719"
GUTTER = "#131c1e"
LINE = "#1a2527"
EDGE = "#2b393b"

STYLE = """
QDialog#studio {background:#131a1c}
QDialog#studio QWidget {color:#f7f2e7; font-size:13px; font-weight:500}
QDialog#studio QFrame#studioHeader, QDialog#studio QFrame#studioFooter {background:#172022}
QDialog#studio QFrame#studioHeader {border-bottom:1px solid #2b393b}
QDialog#studio QFrame#studioFooter {border-top:1px solid #2b393b}
QDialog#studio QLabel#studioMark {background:#332821; border:1px solid #564032; border-radius:8px}
QDialog#studio QLabel#studioHeading {font-size:20px; font-weight:800}
QDialog#studio QLabel#studioProject, QDialog#studio QLabel#studioExplorerTitle {font-weight:750}
QDialog#studio QLabel#studioWorkspace {color:#92d8bd; background:#1b2b29; border:1px solid #304743;
    border-radius:6px; padding:3px 8px; font-size:12px; font-weight:650}
QDialog#studio QLabel#studioMuted {color:#a9b8b8; font-size:12px}
QDialog#studio QLabel#studioError {color:#ffb586; font-size:12px}
QDialog#studio QLabel#studioOk {color:#92d8bd; font-size:12px}
QDialog#studio QLabel#studioFilePath, QDialog#studio QLabel#studioCursor {
    color:#b5c5c1; font-family:"DejaVu Sans Mono"; font-size:11px}
QDialog#studio QFrame#studioDivider {background:#334144}

QDialog#studio QPushButton, QDialog#studio QLineEdit, QDialog#studio QComboBox,
QDialog#studio QSpinBox {
    background:#202b2d; border:1px solid #38484a; border-radius:6px;
    min-height:17px; padding:5px 10px; font-weight:650}
QDialog#studio QLineEdit {background:#121b1d; font-weight:500}
QDialog#studio QLineEdit:read-only {color:#a9b8b8}
QDialog#studio QPushButton:hover {background:#2a383a; border-color:#52676a}
QDialog#studio QPushButton:pressed {background:#344648}
QDialog#studio QPushButton:checked {color:#ffb586; border-color:#ffb17a; background:#322a24}
QDialog#studio QPushButton:disabled, QDialog#studio QPushButton#primary:disabled {
    background:#1b2426; color:#849394; border-color:#2b393b}
QDialog#studio QPushButton#primary {background:#ffb17a; border-color:#ffb17a; color:#271d19; font-weight:800}
QDialog#studio QPushButton#primary:hover {background:#ffc398; border-color:#ffc398}
QDialog#studio QPushButton#primary:pressed {background:#f3a570; border-color:#f3a570}
QDialog#studio QPushButton:focus, QDialog#studio QPushButton#primary:focus,
QDialog#studio QLineEdit:focus, QDialog#studio QComboBox:focus, QDialog#studio QSpinBox:focus {
    border-color:#92d8bd}
QDialog#studio QComboBox QAbstractItemView {
    background:#202b2d; selection-background-color:#35514d; selection-color:#fff9ed;
    border:1px solid #38484a; padding:3px}
QDialog#studio QCheckBox:focus {color:#92d8bd}

QDialog#studio QFrame#studioExplorer, QDialog#studio QFrame#studioEditorPane {
    background:#172022; border:1px solid #2b393b; border-radius:9px}
QDialog#studio QTreeWidget, QDialog#studio QListWidget {
    background:#151f21; border:1px solid #2b393b; border-radius:7px; outline:none;
    selection-background-color:#29423e; selection-color:#fff9ed}
QDialog#studio QTreeWidget#studioTree, QDialog#studio QListWidget#studioMatches {
    background:transparent; border:none}
QDialog#studio QTreeWidget::item, QDialog#studio QListWidget::item {
    padding:3px 4px; border:1px solid transparent; border-radius:4px}
QDialog#studio QTreeWidget::item:hover, QDialog#studio QListWidget::item:hover {background:#243335}
QDialog#studio QTreeWidget::item:selected, QDialog#studio QListWidget::item:selected {background:#29423e}
QDialog#studio QTreeWidget::item:focus, QDialog#studio QListWidget::item:focus {border-color:#92d8bd}
QDialog#studio QPlainTextEdit, QDialog#studio QTextBrowser {
    background:#101719; color:#e7ede7; border:1px solid #2b393b; border-radius:7px;
    selection-background-color:#3a5752; selection-color:#fff9ed}
QDialog#studio QPlainTextEdit#studioEditor {
    border-radius:0; border-left:none; border-right:none; font-family:"DejaVu Sans Mono"; font-size:13px}
QDialog#studio QPlainTextEdit#studioEditor:focus {border-color:#3c5a54}

QDialog#studio QTabWidget::pane {border:none; border-top:1px solid #2b393b; top:-1px; padding-top:9px}
QDialog#studio QTabBar::tab {
    background:transparent; color:#a9b8b8; border:1px solid transparent;
    border-bottom:2px solid transparent; padding:6px 11px; font-weight:650}
QDialog#studio QTabBar::tab:hover {color:#f7f2e7; background:#202b2d}
QDialog#studio QTabBar::tab:selected {color:#ffb586; border-bottom-color:#ffb17a}
QDialog#studio QTabBar::tab:focus {border-color:#92d8bd; border-radius:4px}
QDialog#studio QTabBar#studioNav::tab {margin:0 3px 6px 0; border:1px solid transparent; border-radius:6px}
QDialog#studio QTabBar#studioNav::tab:selected {background:#322a24; border-color:#5b4334}
QDialog#studio QTabBar#studioNav::tab:focus {border-color:#92d8bd}
QDialog#studio QTabBar#studioFileTabs::tab {
    padding:6px 8px; margin-right:4px; background:#1d282a;
    border-color:#2b393b; border-bottom:2px solid #2b393b; border-radius:5px}
QDialog#studio QTabBar#studioFileTabs::tab:selected {
    color:#f7f2e7; background:#263336; border-bottom-color:#ffb17a}
QDialog#studio QTabBar#studioFileTabs::tab:focus {border-color:#92d8bd}

QDialog#studio QScrollArea#studioHome, QDialog#studio QWidget#homeSurface {background:#131a1c}
QDialog#studio QFrame#homeHero {
    background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #243632,stop:0.64 #1b292a,stop:1 #1e2627);
    border:1px solid #3b514c; border-radius:12px}
QDialog#studio QLabel#homeTitle {font-size:30px; font-weight:800; color:#f7f2e7}
QDialog#studio QLabel#homeLead {font-size:14px; color:#c0cfca}
QDialog#studio QFrame#homeCheckout {
    background:#182224; border:1px solid #394b49; border-radius:9px}
QDialog#studio QLabel#homeCheckoutTitle {color:#b9c9c4; font-weight:700}
QDialog#studio QLabel#homeBranch {font-size:18px; font-weight:750}
QDialog#studio QLabel#homeCommit {font-family:"DejaVu Sans Mono"; font-size:11px; color:#a9b8b8}
QDialog#studio QLabel#homeChanges {
    background:#223431; border:1px solid #3a514c; border-radius:6px; padding:3px 7px;
    color:#b9dbcb; font-size:11px; font-weight:700}
QDialog#studio QPushButton#homeProfile {background:#253330; border-color:#4a5d55}
QDialog#studio QPushButton#homeProfile:hover {background:#344641; border-color:#739085}
QDialog#studio QLabel#homeSection {font-size:15px; font-weight:800}
QDialog#studio QPushButton#homeTool {
    background:#1b2527; border-color:#304042; border-radius:8px;
    padding:0; min-height:51px}
QDialog#studio QPushButton#homeTool:hover {background:#253637; border-color:#4b6b64}
QDialog#studio QPushButton#homeTool:focus, QDialog#studio QPushButton#homeProfile:focus {border-color:#92d8bd}
QDialog#studio QFrame#homePanel {background:#172021; border:1px solid #304042; border-radius:10px}
QDialog#studio QFrame#homeRow {border-top:1px solid #293638}
QDialog#studio QLabel#homeRowIcon {background:#23312f; border-radius:6px}
QDialog#studio QLabel#homeRowTitle {font-weight:750}
QDialog#studio QLabel#homeDetail, QDialog#studio QLabel#homeEmpty {color:#aec0ba; font-size:12px}
QDialog#studio QPushButton#homeLink {
    color:#bfe0d1; background:transparent; border-color:transparent; padding:3px 5px;
    font-size:12px; font-weight:750}
QDialog#studio QPushButton#homeLink:hover {background:#253637; border-color:#405753}
QDialog#studio QPushButton#homeLink:focus {border-color:#92d8bd}
QDialog#studio QPushButton#homeRowAction {font-size:12px; padding:3px 9px}

QDialog#studio QFrame#orchestrationHeader {
    background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #294139,stop:1 #1c2829);
    border:1px solid #3e554e; border-radius:10px}
QDialog#studio QFrame#orchestrationPanel {
    background:#182224; border:1px solid #303e41; border-radius:10px}
QDialog#studio QLabel#orchestrationTitle {font-size:23px; font-weight:800}
QDialog#studio QLabel#orchestrationSection {font-size:15px; font-weight:800}
QDialog#studio QLabel#orchestrationSessionTitle {font-size:19px; font-weight:800}
QDialog#studio QLabel#orchestrationMeta {color:#b4c6bf; font-size:12px}
QDialog#studio QListWidget#orchestrationSessions {background:#131c1e; padding:3px}
QDialog#studio QListWidget#orchestrationSessions::item {padding:8px 6px; margin-bottom:2px}
QDialog#studio QWidget#orchestrationScreen {background:#101719; border:1px solid #303e41; border-radius:7px}
QDialog#studio QSplitter#orchestrationSplit::handle {background:transparent}
QDialog#studio QSplitter#orchestrationSplit::handle:hover {background:#3c5a54}

QDialog#studio QSplitter::handle {background:#2b393b}
QDialog#studio QSplitter#studioFilesSplit::handle {background:transparent}
QDialog#studio QSplitter#studioFilesSplit::handle:hover {background:#3c5a54}
QDialog#studio QScrollBar {background:#131c1e; border:none; width:8px; height:8px}
QDialog#studio QScrollBar::handle {background:#3b4b4d; border-radius:4px; min-height:24px; min-width:24px}
QDialog#studio QScrollBar::handle:hover {background:#5b7170}
QDialog#studio QScrollBar::add-line, QDialog#studio QScrollBar::sub-line {width:0; height:0}
QDialog#studio QScrollBar::add-page, QDialog#studio QScrollBar::sub-page {background:none}
"""

# Paths use a shared 24px grid so tabs, controls and file types align at the same size.
PATHS = {
    "home": "M3 11l9-8 9 8 M5 10v11h14V10 M10 21v-6h4v6",
    "approval": "M12 3l8 3v5c0 5-3 8-8 10-5-2-8-5-8-10V6z M8 12l3 3 5-6",
    "file": "M6 3h8l4 4v14H6z M14 3v5h4 M9 13h6 M9 17h4",
    "folder": "M3 6h7l2 2h9v12H3z",
    "changes": "M3 8h8 M7 4v8 M13 16h8",
    "forge": "M5 5h14l-2 6H7z M12 11v4l-3 4h6 M19 6h2",
    "agent": "M12 3v3 M5 8h14v11H5z M2 12v4 M22 12v4 M9 13v1 M15 13v1",
    "terminal": "M3 5h18v14H3z M6 9l3 3-3 3 M12 15h5",
    "git": "M7 8v8 M17 8v2a4 4 0 0 1-4 4H7 M7 3a2.5 2.5 0 1 0 0 5 2.5 2.5 0 1 0 0-5z"
           " M7 16a2.5 2.5 0 1 0 0 5 2.5 2.5 0 1 0 0-5z M17 3a2.5 2.5 0 1 0 0 5 2.5 2.5 0 1 0 0-5z",
    "screen": "M3 4h18v13H3z M9 21h6 M12 17v4",
    "orchestration": "M3 5h18v14H3z M9 5v14 M9 12h12 M5 9h2 M5 13h2",
    "fleet": "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
    "refresh": "M20 5v5h-5 M4 19v-5h5 M4.8 9a7.5 7.5 0 0 1 12.5-3L20 9 M4 15l2.7 3A7.5 7.5 0 0 0 19.2 15",
    "workflow": "M3 3h6v6H3z M15 3h6v6h-6z M15 15h6v6h-6z M9 6h6 M6 9v9h9",
    "plus": "M12 5v14 M5 12h14",
    "search": "M10 4a6 6 0 1 0 0 12 6 6 0 1 0 0-12z M14.5 14.5 20 20",
    "save": "M4 3h13l3 3v15H4z M8 3v6h7V3 M8 21v-7h8v7",
    "link": "M10 8l3-3a4 4 0 0 1 6 6l-3 3 M14 16l-3 3a4 4 0 0 1-6-6l3-3 M9 15l6-6",
}


@lru_cache(maxsize=64)
def icon(name, color=MUTED, *, active=""):
    result = G.QIcon()
    colors = [(G.QIcon.Normal, G.QIcon.Off, color), (G.QIcon.Disabled, G.QIcon.Off, "#849394")]
    if active:
        colors.extend(((G.QIcon.Normal, G.QIcon.On, active), (G.QIcon.Selected, G.QIcon.Off, active)))
    for mode, state, ink in colors:
        for size in (16, 20, 32, 40):
            svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 24 24">'
                   f'<path fill="none" stroke="{ink}" stroke-width="1.7" stroke-linecap="round" '
                   f'stroke-linejoin="round" d="{PATHS[name]}"/></svg>')
            pixmap = G.QPixmap()
            pixmap.loadFromData(svg.encode(), "SVG")
            result.addPixmap(pixmap, mode, state)
    return result


def brand_mark(size):
    source = (ROOT / "design/assets/kazeni.svg").read_bytes()
    source = source.replace(b"#11594d", ACCENT.encode())
    source = source.replace(b'viewBox=', f'width="{size}" height="{size}" viewBox='.encode())
    pixmap = G.QPixmap()
    pixmap.loadFromData(source, "SVG")
    return pixmap
