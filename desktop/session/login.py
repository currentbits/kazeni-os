"""Kazeni's unprivileged Wayland greeter. Only greetd may start a session."""
import json
import os
from pathlib import Path
import pwd
import struct
import sys

from PySide6.QtCore import QDateTime, QEvent, QProcess, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QIcon, QLinearGradient, QPainter,
                           QPainterPath, QPixmap)
from PySide6.QtNetwork import QLocalSocket
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPushButton, QWidget

ASSETS = Path("/usr/share/kazeni/assets")
START = "/usr/share/kazeni/session/start"
SYSTEMCTL = "/usr/bin/systemctl"
HEADER = struct.Struct("=I")
# The greeter script starts Cage again with the other keyboard layout first.
OTHER_LAYOUT = 10
NEXT_GROUP = 0xfe08  # The XKB symbol ISO_Next_Group, which Alt+Shift gives
PEACH = "#ffb78d"
ICONS = {
    "arrow": "M4 12h16m-7-7 7 7-7 7",
    "lock": "M6 10h12q2 0 2 2v7q0 2-2 2H6q-2 0-2-2v-7q0-2 2-2 M7 10V7a5 5 0 0 1 10 0v3 M12 14v3",
    "switch": "M4 8h16l-4-4 M20 16H4l4 4",
    "restart": "M4 10a8.5 8.5 0 1 1 1.8 7 M4 4v6h6",
    "power": "M12 2v10 M6.5 5.5a9 9 0 1 0 11 0",
    "keyboard": "M4 6h16q2 0 2 2v8q0 2-2 2H4q-2 0-2-2V8q0-2 2-2 M6 10h0 M10 10h0 M14 10h0 M18 10h0 M8 14h8",
    "user": "M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0 M4 21a8 7 0 0 1 16 0",
}


def icon(name, color="#f4f1ed"):
    data = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
            f'stroke="{color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
            f'<path d="{ICONS[name]}"/></svg>')
    return render(data.encode(), 60)


def render(svg, size):
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    with QPainter(pix) as painter:
        QSvgRenderer(svg).render(painter)
    return pix


def layout_names(environment=os.environ):
    """Names of the layouts that Cage uses, in the order of Alt+Shift."""
    layouts = environment.get("XKB_DEFAULT_LAYOUT", "us").split(",")
    variants = environment.get("XKB_DEFAULT_VARIANT", "").split(",")
    keys = [":".join(filter(None, pair)) for pair in zip(layouts, variants + [""] * len(layouts))]
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from setup_region import region
        known = dict(region.keyboards())
    except Exception:  # A name is only a help. Nothing about it may stop the sign-in.
        known = {}
    return [known.get(key, key) for key in keys]


class Greeter(QWidget):
    authenticated = Signal()
    other_layout = Signal()

    def __init__(self, account, assets=ASSETS, layouts=("English (US)",)):
        super().__init__()
        self.layouts = list(layouts)
        self.layout_index = 0
        self.setWindowTitle("Kazeni")
        self.setStyleSheet("""
            QWidget { color: #fffaf3; background: transparent; font-family: Manrope; }
            QPushButton { border: 1px solid transparent; border-radius: 12px; }
            QPushButton:hover { background: rgba(255,255,255,28); }
            QPushButton:focus { border-color: #ffb78d; }
            QPushButton#layout { text-align: right; padding-right: 9px; }
            QLineEdit { background: rgba(21,27,45,218); border: 1px solid #83889a;
                        border-radius: 17px; color: #fffaf3; placeholder-text-color: #c1c5d3; selection-background-color: #795644; }
            QLineEdit:focus { border: 2px solid #ffc198; }
            QPushButton#go { background: #ffb78d; border-radius: 12px; }
            QPushButton#go:hover { background: #ffd1af; }
            QPushButton#go:focus { border: 2px solid white; }
            QPushButton#go:disabled { background: #c19b88; }
        """)
        self.background = QPixmap(str(assets / "orbit.webp"))
        self.fitted = QPixmap()
        self.mark = render((assets / "kazeni.svg").read_bytes().replace(b"#11594d", PEACH.encode()), 128)
        sheet = QPixmap(str(assets / "fox.webp"))
        self.fox = sheet.copy(0, 0, sheet.width() // 2, sheet.height() // 2)
        self.default = account
        self.account = account
        self.field = QLineEdit(self)
        self.field.setMaxLength(1024)
        self.field.setContextMenuPolicy(Qt.NoContextMenu)
        self.field.setAcceptDrops(False)
        self.field.returnPressed.connect(self.submit)
        self.field.textEdited.connect(self.clear_power)
        self.symbol = QLabel(self.field)
        self.symbol.setScaledContents(True)
        self.go = self.button("Sign in", "arrow", self.submit, self.field, text=False)
        self.go.setObjectName("go")
        self.go.setIcon(QIcon(icon("arrow", "#211a21")))
        self.switch = self.button("Switch user", "switch", self.change_account)
        self.keyboard = self.button("Keyboard", "keyboard", self.change_layout)
        self.keyboard.setObjectName("layout")
        # One layout is only a label.
        self.keyboard.setAttribute(Qt.WA_TransparentForMouseEvents, len(self.layouts) < 2)
        self.keyboard.setFocusPolicy(Qt.StrongFocus if len(self.layouts) > 1 else Qt.NoFocus)
        self.restart = self.button("Restart", "restart", lambda: self.power("reboot"))
        self.off = self.button("Shut down", "power", lambda: self.power("poweroff"))
        self.feedback = QLabel(self)
        self.feedback.setTextFormat(Qt.PlainText)
        self.feedback.setWordWrap(True)
        self.feedback.setStyleSheet("color:#ffc19e")
        self.tick = QTimer(self)
        self.tick.timeout.connect(self.update)
        self.tick.start(10000)
        self.channel = QLocalSocket(self)
        self.channel.readyRead.connect(self.receive)
        self.channel.errorOccurred.connect(self.unavailable)
        self.channel.setReadBufferSize(65540)
        self.buffer = bytearray()
        self.accepted = False
        self.pending = None
        self.action = None
        self.reset()
        QApplication.instance().installEventFilter(self)

    def eventFilter(self, watched, event):
        # Cage does not tell which layout is active, so follow the keys. The window sees each key once.
        if event.type() == QEvent.KeyPress and len(self.layouts) > 1 and watched is self.windowHandle():
            if event.nativeVirtualKey() == NEXT_GROUP:
                self.show_layout((self.layout_index + 1) % len(self.layouts))
            elif event.text().isalpha():
                # In the pairs that Kazeni offers, only US English types Latin letters.
                english = [name in ("English (US)", "us") for name in self.layouts]
                if sorted(english) == [False, True]:
                    self.show_layout(english.index(event.text().isascii()))
        return super().eventFilter(watched, event)

    def show_layout(self, index):
        self.layout_index = index
        name = self.layouts[index]
        room = self.keyboard.width() - self.keyboard.iconSize().width() - round(30 * self.scale)
        self.keyboard.setText("  " + self.keyboard.fontMetrics().elidedText(name, Qt.ElideRight, room))
        self.keyboard.setAccessibleName(f"Keyboard layout: {name}")
        self.keyboard.setToolTip(name + ("\nAlt+Shift or a click changes it" if len(self.layouts) > 1 else ""))

    def change_layout(self):
        if len(self.layouts) > 1 and not self.request and not self.accepted:
            self.other_layout.emit()

    def button(self, title, symbol, slot, parent=None, text=True):
        button = QPushButton("  " + title if text else "", parent or self)
        button.setIcon(QIcon(icon(symbol)))
        button.setAccessibleName(title)
        button.setCursor(Qt.PointingHandCursor)
        button.clicked.connect(slot)
        return button

    def resizeEvent(self, event):
        w, h = self.width(), self.height()
        s = min(1.7, max(.74, min(w / 1120, h / 780)))
        self.scale = s
        self.left = min(round(w * .095), max(14, w - round(408*s)))
        self.middle = h // 2
        x, y = self.left, self.middle
        width = min(round(388*s), w - 2*min(x, 16))
        self.field.setGeometry(x, y+round(84*s), width, round(60*s))
        self.field.setTextMargins(round(47*s), 0, round(61*s), 0)
        self.field.setFont(self.font_at(17))
        self.symbol.setGeometry(round(18*s), round(20*s), round(20*s), round(20*s))
        self.go.setGeometry(width-round(52*s), round(8*s), round(44*s), round(44*s))
        self.go.setIconSize(QSize(round(21*s), round(21*s)))
        self.feedback.setGeometry(x, y+round(150*s), width, round(53*s))
        self.feedback.setFont(self.font_at(15))
        self.switch.setGeometry(x-9, y+round(198*s), round(142*s), round(40*s))
        side = self.switch.geometry().right() + 1
        self.keyboard.setGeometry(side, self.switch.y(), x+width+9-side, self.switch.height())
        pad = round(min(w, h)*.053)
        self.off.setGeometry(w-pad-round(130*s), h-pad-round(42*s), round(130*s), round(42*s))
        self.restart.setGeometry(self.off.x()-round(114*s), self.off.y(), round(112*s), round(42*s))
        for button in (self.off, self.restart, self.switch, self.keyboard):
            button.setFont(self.font_at(15, 550))
            button.setIconSize(QSize(round(18*s), round(18*s)))
        self.show_layout(self.layout_index)

    def font_at(self, px, weight=500):
        font = QFont("Manrope")
        font.setPixelSize(round(px*self.scale))
        font.setWeight(QFont.Weight(weight))
        font.setVariableAxis(QFont.Tag("wght"), weight)
        return font

    def paintEvent(self, event):
        w, h, s = self.width(), self.height(), self.scale
        with QPainter(self) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            p.fillRect(self.rect(), QColor("#090f21"))
            if not self.background.isNull():
                # Scale the large picture once for each window size, not on every key press.
                ratio = self.devicePixelRatioF()
                size = self.background.size().scaled(self.size() * ratio, Qt.KeepAspectRatioByExpanding)
                if self.fitted.size() != size:
                    self.fitted = self.background.scaled(size, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
                bw, bh = size.width()/ratio, size.height()/ratio
                p.drawPixmap(QRectF((w-bw)/2, (h-bh)/2, bw, bh), self.fitted, QRectF(self.fitted.rect()))
            shade = QLinearGradient(0, 0, w, 0)
            for pos, alpha in ((0, 210), (.26, 160), (.64, 15), (1, 0)):
                shade.setColorAt(pos, QColor(5, 10, 26, alpha))
            p.fillRect(self.rect(), shade)
            footer = QLinearGradient(0, h*.78, 0, h)
            footer.setColorAt(0, QColor(4, 8, 24, 0))
            footer.setColorAt(1, QColor(4, 8, 24, 205))
            p.fillRect(self.rect(), footer)
            pad = round(min(w, h)*.053)
            p.drawPixmap(pad, pad, round(32*s), round(32*s), self.mark)
            p.setFont(self.font_at(22, 750))
            p.setPen(QColor("#fffaf3"))
            p.drawText(pad+round(42*s), pad+round(24*s), "Kazeni")
            p.translate(self.left, self.middle)
            now = QDateTime.currentDateTime()
            p.setFont(self.font_at(112, 400))
            p.drawText(round(-4*s), round(-95*s), now.toString("HH:mm"))
            p.setFont(self.font_at(22))
            p.setPen(QColor("#e0e1ed"))
            p.drawText(round(3*s), round(-51*s), now.toString("dddd, d MMMM"))
            p.scale(s, s)
            path = QPainterPath()
            path.addEllipse(QRectF(0, 8, 54, 54))
            p.fillPath(path, QColor("#ffe0c1"))
            p.setClipPath(path)
            p.drawPixmap(-13, 7, 86, 86, self.fox)
            p.setClipping(False)
            p.resetTransform()
            p.setFont(self.font_at(24, 700))
            p.setPen(QColor("#fffaf3"))
            p.drawText(self.left+round(69*s), self.middle+round(44*s),
                       p.fontMetrics().elidedText(self.account or "Other user", Qt.ElideRight,
                                                   self.field.width()-round(70*s)))

    def prompt(self, label, secret):
        self.field.clear()
        self.field.setEchoMode(QLineEdit.Password if secret else QLineEdit.Normal)
        self.field.setPlaceholderText(label)
        self.field.setAccessibleName(label)
        self.symbol.setPixmap(icon("lock" if secret else "user", "#e7dfdc"))
        self.field.setEnabled(True)
        self.switch.setEnabled(True)
        self.field.setFocus()

    def reset(self, message=""):
        self.pending = None
        self.request = None
        self.feedback.setText(message)
        self.switch.setText("  Switch user" if self.account else "  Go back")
        self.switch.setAccessibleName(self.switch.text().strip())
        self.prompt("Password" if self.account else "Username", bool(self.account))
        self.update()

    def change_account(self):
        if self.request:
            self.send("cancel_session")
        else:
            self.account = "" if self.account else self.default
            self.reset()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.action = None
            self.feedback.clear()
            self.field.clear()
            if self.request and self.field.isEnabled():
                self.send("cancel_session")
            elif not self.account or self.field.isEnabled():
                self.account = self.default
                self.reset()
        else:
            super().keyPressEvent(event)

    def power(self, action):
        if self.action != action:
            self.field.clear()
            self.action = action
            self.feedback.setText("Press again to confirm restart." if action == "reboot"
                                  else "Press again to shut down.")
            QTimer.singleShot(5000, self, self.clear_power)
        else:
            self.clear_power()
            command = QProcess(self)
            command.finished.connect(self.power_answer)
            command.finished.connect(command.deleteLater)
            command.start(SYSTEMCTL, [action])

    def power_answer(self, code, *_):
        # An update goes on after its owner signed out, and it holds off a shutdown until the computer can start again.
        if code:
            self.feedback.setText("This computer is still busy, for example with an update. Try again in a few minutes.")

    def clear_power(self):
        if self.action:
            self.action = None
            self.feedback.clear()

    def submit(self):
        self.clear_power()
        if not self.field.isEnabled():
            return
        answer = self.field.text()
        self.field.clear()
        self.feedback.clear()
        if not self.account:
            if answer.strip():
                self.account = answer.strip()
                self.reset()
        elif self.request:
            self.send("post_auth_message_response", response=answer)
        elif answer:
            self.pending = answer
            self.send("create_session", username=self.account)

    def send(self, kind, **properties):
        self.request = kind
        self.switch.setDisabled(True)
        self.field.setDisabled(True)
        body = json.dumps(dict(type=kind, **properties)).encode()
        self.channel.write(HEADER.pack(len(body)) + body)

    def unavailable(self):
        if self.request == "start_session" and self.accepted:
            return
        self.pending = None
        self.channel.abort()
        self.field.clear()
        self.field.setDisabled(True)
        self.switch.setDisabled(True)
        self.feedback.setText("Sign-in unavailable. Use Ctrl+Alt+F2 for console login.")

    def receive(self):
        self.buffer.extend(self.channel.readAll().data())
        if len(self.buffer) < HEADER.size:
            return
        size, = HEADER.unpack_from(self.buffer)
        if not 0 < size <= 65536:
            self.unavailable()
            return
        if len(self.buffer) < HEADER.size + size:
            return
        try:
            reply = json.loads(self.buffer[HEADER.size:])
            self.buffer.clear()
            if not isinstance(reply, dict):
                raise ValueError
            self.handle(reply)
        except (ValueError, KeyError, TypeError):
            self.unavailable()

    def handle(self, reply):
        kind = reply["type"]
        if self.request == "cancel_session":
            self.reset(self.feedback.text())
        elif kind == "error":
            self.pending = None
            self.feedback.setText("Sign-in failed. Try again.")
            self.send("cancel_session")
        elif kind == "auth_message":
            mode = reply["auth_message_type"]
            if mode in ("info", "error"):
                self.feedback.setText(reply["auth_message"][:160])
                self.send("post_auth_message_response", response=None)
            elif mode == "secret" and self.pending is not None:
                answer, self.pending = self.pending, None
                self.send("post_auth_message_response", response=answer)
            elif mode in ("visible", "secret"):
                self.pending = None
                self.prompt(reply["auth_message"][:80], mode == "secret")
            else:
                self.send("cancel_session")
        elif kind == "success" and self.request == "start_session":
            self.accepted = True
            self.authenticated.emit()
        elif kind == "success" and self.request in ("create_session", "post_auth_message_response"):
            self.pending = None
            self.accepted = False
            self.send("start_session", cmd=[START], env=[])
        else:
            self.unavailable()


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    try:
        account = pwd.getpwuid(1000).pw_name
    except KeyError:
        account = ""
    window = Greeter(account, layouts=layout_names())
    window.other_layout.connect(lambda: app.exit(OTHER_LAYOUT))
    window.authenticated.connect(app.quit)
    window.channel.connectToServer(os.environ["GREETD_SOCK"])
    window.showFullScreen()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
