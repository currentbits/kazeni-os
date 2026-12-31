"""Find the exact editable GNOME Text Editor document through the local AT-SPI bus."""

import json
import os
from pathlib import Path
import re
import time
from typing import NamedTuple

ACCESSIBLE = "org.a11y.atspi.Accessible"
TEXT = "org.a11y.atspi.Text"
EDITABLE = "org.a11y.atspi.EditableText"
PROPERTIES = "org.freedesktop.DBus.Properties"
DBUS = "org.freedesktop.DBus"
REGISTRY = ("org.a11y.atspi.Registry", "/org/a11y/atspi/accessible/root")
EDITOR = "org.gnome.TextEditor"
EDITOR_EXE = "/usr/bin/gnome-text-editor"
# Stable AT-SPI role and state enum values used on the wire.
FRAME, TEXT_VIEW = 23, 61
ACTIVE = 1 << 1
FOCUSED = 1 << 12
EDITABLE_VIEW = sum(1 << bit for bit in (7, 12, 17, 24, 25, 30))
UNSAFE_VIEW = sum(1 << bit for bit in (3, 6, 16, 26, 27, 43))


class Unverified(Exception):
    pass


class Target(NamedTuple):
    window: tuple
    frame: tuple
    field: tuple
    caret: int
    characters: int


def active_editor(query):
    try:
        window = json.loads(query("j/activewindow"))
        if (window["initialClass"] == EDITOR == window["class"] and window["mapped"] is True
                and window["xwayland"] is False and window["hidden"] is False
                and window["visible"] is True and window["acceptsInput"] is True
                and re.fullmatch(r"0x[0-9a-f]+", window["address"])
                and re.fullmatch(r"[0-9a-f]+", window["stableId"])
                and type(window["pid"]) is int and window["pid"] > 0):
            process = Path("/proc") / str(window["pid"])
            if process.stat().st_uid == os.getuid() and os.readlink(process / "exe") == EDITOR_EXE:
                return window["address"], window["pid"], window["stableId"], window["title"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    raise Unverified


class Accessibility:
    def __init__(self):
        try:
            from gi.repository import Gio, GLib
        except ImportError as exc:
            raise Unverified from exc
        self.gio, self.glib = Gio, GLib
        try:
            session = Gio.bus_get_sync(Gio.BusType.SESSION)
            address, = session.call_sync(
                "org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus", "GetAddress",
                None, GLib.VariantType.new("(s)"), Gio.DBusCallFlags.NONE, 400, None).unpack()
            if not all(endpoint.startswith("unix:") for endpoint in address.split(";")):
                raise Unverified
            self.bus = Gio.DBusConnection.new_for_address_sync(
                address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
        except GLib.Error as exc:
            raise Unverified from exc

    def close(self):
        try:
            self.bus.close_sync(None)
        except self.glib.Error:
            pass

    def call(self, item, interface, method, result, signature=None, args=None):
        seconds = self.deadline - time.monotonic()
        if seconds <= 0:
            raise Unverified
        gio, glib = self.gio, self.glib
        try:
            values = self.bus.call_sync(
                *item, interface, method, glib.Variant(signature, args) if signature else None,
                glib.VariantType.new(result), gio.DBusCallFlags.NO_AUTO_START,
                max(1, int(seconds * 1000)), None).unpack()
        except glib.Error as exc:
            raise Unverified from exc
        return values[0]

    def children(self, item):
        return self.call(item, ACCESSIBLE, "GetChildren", "(a(so))")

    def state(self, item):
        words = self.call(item, ACCESSIBLE, "GetState", "(au)")
        if len(words) != 2:
            raise Unverified
        return words[0] | words[1] << 32

    def role(self, item):
        return self.call(item, ACCESSIBLE, "GetRole", "(u)")

    def document(self, window):
        # A complete walk can exceed a second with software rendering in a VM.
        self.deadline = time.monotonic() + 1.5
        apps = self.children(REGISTRY)
        if len(apps) > 64:
            raise Unverified
        matching = [app for app in apps if app[0].startswith(":") and self.call(
            (DBUS, "/org/freedesktop/DBus"), DBUS, "GetConnectionUnixProcessID",
            "(u)", "(s)", (app[0],)) == window[1]]
        if len(matching) != 1:
            raise Unverified
        app = matching[0]
        frames = [frame for frame in self.children(app) if frame[0] == app[0] and self.state(frame) & ACTIVE]
        if len(frames) != 1 or self.role(frames[0]) != FRAME or self.state(frames[0]) & UNSAFE_VIEW:
            raise Unverified
        frame = frames[0]
        pending = list(self.children(frame))
        seen = {frame}
        focused = []
        while pending:
            item = pending.pop()
            if item[0] != app[0] or item in seen or len(seen) >= 256:
                raise Unverified
            seen.add(item)
            state = self.state(item)
            if state & FOCUSED:
                focused.append((item, state))
            pending.extend(self.children(item))
        if len(focused) != 1:
            raise Unverified
        field, state = focused[0]
        if (state & EDITABLE_VIEW != EDITABLE_VIEW or state & UNSAFE_VIEW
                or self.role(field) != TEXT_VIEW or self.state(field) != state):
            raise Unverified
        if not {TEXT, EDITABLE}.issubset(self.call(field, ACCESSIBLE, "GetInterfaces", "(as)")):
            raise Unverified
        if self.call(field, TEXT, "GetNSelections", "(i)") != 0:
            raise Unverified
        caret = self.call(field, PROPERTIES, "Get", "(v)", "(ss)", (TEXT, "CaretOffset"))
        count = self.call(field, PROPERTIES, "Get", "(v)", "(ss)", (TEXT, "CharacterCount"))
        if type(caret) is not int or type(count) is not int or not 0 <= caret <= count:
            raise Unverified
        return Target(window, frame, field, caret, count)

    def verify(self, query, target):
        window = active_editor(query)
        if window != target.window or self.document(window) != target or active_editor(query) != window:
            raise Unverified

    def insert(self, target, text):
        self.deadline = time.monotonic() + 0.35
        # GTK's GtkTextView bridge passes the length directly to gtk_text_buffer_insert.
        return self.call(target.field, EDITABLE, "InsertText", "(b)", "(isi)",
                         (target.caret, text, len(text.encode("utf-8")))) is True
