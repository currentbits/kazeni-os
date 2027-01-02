"""Review portable desktop preferences in Settings."""

from collections import Counter
import json
import os
from pathlib import Path
import re

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QDialog, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

import desktop_profile as profile
from desktop_i18n import tr
from profile_transaction import ProfileStores, Stale, record, shell_history, shortcut_changes, shortcut_overrides
from settings_pages import HYPRCTL, bind_keys
import user_settings


_STORE_ERRORS = (OSError, ValueError, user_settings.SettingsError)


def bar_label(items):
    labels = {"clock": tr("Clock"), "load": tr("System load"), "queue": tr("Local job counts")}
    return ", ".join(labels[item] for item in items) or tr("Hidden")


def dock_labels(dock):
    on = {True: tr("On"), False: tr("Off")}
    position = {"Left": tr("Left"), "Bottom": tr("Bottom"), "Right": tr("Right")}
    size = {36: tr("Small"), 44: tr("Medium"), 54: tr("Large")}
    return {
        tr("Dock"): on[dock["enabled"]],
        tr("Dock position"): position[dock["position"]],
        tr("Dock icon size"): size[dock["size"]],
        tr("Dock auto-hide"): on[dock["autoHide"]],
    }


def shortcut_label(keys):
    return user_settings.label(keys) if keys else tr("Off")


def note(text):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setObjectName("detail")
    return label


def colours(prefs):
    return profile.PALETTES[prefs["theme"]] | (prefs["palette"] or {})


def describe(prefs):
    palette = colours(prefs)
    description = {
        tr("Theme"): prefs["theme"],
        tr("Shell colours"): tr("Custom") if prefs["palette"] else tr("Built-in"),
        tr("Surface"): palette["base"],
        tr("Accent"): palette["accent"],
        tr("Wallpaper"): tr("Follow theme") if prefs["wallpaper"] == "Theme" else prefs["wallpaper"],
        tr("Kitsu"): tr("Visible") if prefs["showKitsu"] else tr("Hidden"),
        tr("Motion"): tr("Reduced") if prefs["reduceMotion"] else tr("Standard"),
    }
    if "bar" in prefs:
        description[tr("Bar items")] = bar_label(prefs["bar"])
    return description


class Sample(QWidget):
    """Paint a local preview. The wallpaper always comes from a bundled theme."""

    def __init__(self, prefs, assets):
        super().__init__()
        self.palette_values = colours(prefs)
        self.bar = prefs.get("bar", profile.DEFAULT_BAR)
        wallpaper = prefs["wallpaper"] if prefs["wallpaper"] != "Theme" else prefs["theme"]
        self.image = QPixmap(str(assets / f"{wallpaper.lower()}.webp"))
        self.setFixedHeight(152)
        self.setAccessibleName(tr("Shell preview with the {wallpaper} wallpaper").format(wallpaper=wallpaper))

    def paintEvent(self, event):
        palette = self.palette_values
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.fillRect(self.rect(), QColor(palette["base"]))
            if not self.image.isNull():
                image = self.image.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                          Qt.TransformationMode.SmoothTransformation)
                painter.drawPixmap((self.width() - image.width()) // 2, (self.height() - image.height()) // 2, image)
            painter.fillRect(0, 0, self.width(), 30, QColor(palette["base"]))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(palette["base"]))
            painter.drawRoundedRect(QRect(16, 48, min(248, self.width() - 32), 86), 12, 12)
            painter.setPen(QColor(palette["accent"]))
            painter.drawText(16, 20, "K     1   2   3   4")
            painter.drawText(32, 75, tr("Notifications"))
            painter.setPen(QColor(palette["text"]))
            items = {"clock": "09:41", "load": tr("Load"), "queue": tr("Jobs")}
            right = self.width() - 16
            for item in reversed(self.bar):
                text = items[item]
                right -= painter.fontMetrics().horizontalAdvance(text)
                painter.drawText(right, 20, text)
                right -= 12
            painter.drawText(32, 98, tr("Your desktop is ready"))
            painter.setPen(QColor(palette["muted"]))
            painter.drawText(32, 119, tr("Just now"))


class ProfileDialog(QDialog):
    def __init__(self, parent, assets, current, desired, action, review=None):
        super().__init__(parent)
        self.current = current
        self.desired = desired
        self.shortcut_opt = None
        self.setWindowTitle({"edit": tr("Edit shell colours"), "import": tr("Review desktop profile"),
                             "undo": tr("Review previous settings")}[action])
        self.resize(490, 478)
        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        scroll.setWidget(body)
        layout = QVBoxLayout(body)
        outer.addWidget(scroll)
        self.sample = Sample(desired, assets)
        layout.addWidget(self.sample)
        buttons = QHBoxLayout()
        outer.addLayout(buttons)
        buttons.addStretch()
        cancel = QPushButton(tr("Cancel"))
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.apply = QPushButton({"edit": tr("Apply colours"), "import": tr("Apply profile"), "undo": tr("Undo import")}[action])
        self.apply.setObjectName("primary")
        self.apply.clicked.connect(self.accept)
        buttons.addWidget(self.apply)
        if action == "edit":
            self.build_editor(layout)
        else:
            before, after = describe(current), describe(desired)
            if review and review["dock"]:
                dock = review["dock_before"]
                before.update(dock_labels(dock))
                after.update(dock_labels(dock | {name: pair[1] for name, pair in review["dock"].items()}))
            rows = [(key, before[key], value) for key, value in after.items() if before[key] != value]
            self.add_rows(layout, rows)
            if review:
                self.build_review(layout, review, action, bool(rows or desired != current))
            layout.addWidget(note(tr("Later changes stay in place.") if action == "undo" else
                                  tr("Applying this profile replaces the previous undo point.")))
        layout.addStretch()
        cancel.setDefault(True)
        cancel.setFocus()

    @staticmethod
    def add_rows(layout, rows):
        if not rows:
            return
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        for col, title in enumerate((tr("Setting"), tr("Current"), tr("After"))):
            heading = QLabel(title)
            heading.setObjectName("brand")
            grid.addWidget(heading, 0, col)
        for row, values in enumerate(rows, 1):
            for col, value in enumerate(values):
                grid.addWidget(note(value), row, col)
        grid.setColumnStretch(0, 1)
        layout.addLayout(grid)

    def build_review(self, layout, review, action, other_changes):
        for message in review["notes"]:
            layout.addWidget(note(message))
        if review["dock"]:
            layout.addWidget(note(tr("Pinned apps stay with this desktop.")))
        if not review["show_shortcuts"]:
            self.apply.setEnabled(other_changes)
            return
        if action == "import":
            self.shortcut_opt = QCheckBox(tr("Apply built-in shortcuts"))
            self.shortcut_opt.setEnabled(bool(review["shortcuts"]))
            self.shortcut_opt.toggled.connect(lambda checked: self.apply.setEnabled(other_changes or checked))
            layout.addWidget(self.shortcut_opt)
        descriptions = {name: tr(label) for name, _, label in user_settings.catalog()}
        defaults = user_settings.shortcut_defaults()
        rows = []
        for name, (_, keys) in review["shortcuts"].items():
            rows.append((descriptions.get(name, name), shortcut_label(review["resolved"].get(name)),
                         shortcut_label(defaults[name] if keys is None else keys)))
        for name, keys in review["conflicts"].items():
            rows.append((descriptions.get(name, name), shortcut_label(review["resolved"].get(name)),
                         tr("Skipped · {keys} is in use").format(keys=shortcut_label(keys))))
        for name in sorted(review["missing"]):
            rows.append((descriptions.get(name, name), tr("Unavailable"), tr("Skipped")))
        self.add_rows(layout, rows)
        self.apply.setEnabled(other_changes or (action == "undo" and bool(review["shortcuts"])))

    def build_editor(self, layout):
        self.stock = profile.PALETTES[self.current["theme"]]
        self.fields = {}
        grid = QGridLayout()
        layout.addLayout(grid)
        for row, (key, title) in enumerate((("base", tr("Surface")), ("accent", tr("Accent")))):
            line = QLineEdit(self.sample.palette_values[key])
            line.setAccessibleName(tr("{setting} hex colour").format(setting=title))
            line.setMaxLength(7)
            line.textChanged.connect(self.validate)
            pick = QPushButton(tr("Choose…"))
            pick.setAccessibleName(tr("Choose {setting} colour").format(setting=title.lower()))
            pick.clicked.connect(lambda checked=False, key=key: self.pick(key))
            grid.addWidget(QLabel(title), row, 0)
            grid.addWidget(line, row, 1)
            grid.addWidget(pick, row, 2)
            self.fields[key] = line
        reset = QPushButton(tr("Use {theme} colours").format(theme=self.current["theme"]))
        reset.clicked.connect(self.reset)
        layout.addWidget(reset)
        self.message = note("")
        layout.addWidget(self.message)
        layout.addWidget(note(tr("Custom colours apply to the shell. Apps and the lock screen keep the built-in theme.")))
        self.validate()

    def pick(self, key):
        selected = QColorDialog.getColor(QColor(self.sample.palette_values[key]), self, tr("Choose colour"))
        if selected.isValid():
            self.fields[key].setText(selected.name())

    def reset(self):
        for key, line in self.fields.items():
            line.setText(self.stock[key])

    def validate(self):
        values = {key: line.text().lower() for key, line in self.fields.items()}
        self.apply.setEnabled(False)
        if not all(re.fullmatch(r"#[a-f0-9]{6}", value) for value in values.values()):
            self.message.setText(tr("Enter six hex digits after #, for example #ffb17a."))
            return
        custom = values if any(value != self.stock[k] for k, value in values.items()) else None
        try:
            self.desired = profile.snapshot(dict(self.current, palette=custom))
        except ValueError:
            self.message.setText(tr("Use a dark surface with at least 4.5 to 1 contrast for the accent and text."))
            return
        self.sample.palette_values = colours(self.desired)
        self.sample.update()
        ratio = profile.contrast(values["base"], values["accent"])
        self.message.setText(tr("Accent contrast  {ratio:.1f} to 1").format(ratio=ratio))
        self.apply.setEnabled(self.desired != self.current)


class ProfileControls:
    def __init__(self, window, page, assets):
        self.window = window
        self.assets = assets
        self.stores = ProfileStores(window.user)
        self.active = None
        card = window.card(page, tr("Desktop profile"))
        self.summary = note("")
        card.addWidget(self.summary)
        self.edit = window.button(card, tr("Edit shell colours…"), self.edit_colours)
        self.save = window.button(card, tr("Export profile…"), self.export_profile)
        self.load = window.button(card, tr("Import profile…"), self.import_profile)
        self.undo = window.button(card, tr("Undo import…"), self.undo_import)
        self.buttons = (self.edit, self.save, self.load, self.undo)
        self.refresh({})
        QTimer.singleShot(0, window, self.recover_if_pending)
        window.destroyed.connect(self.release)

    def recover_if_pending(self):
        if not os.path.lexists(self.stores.journal):
            return
        try:
            if self.stores.read()["pending"]:
                self.window.refresh_appearance()
        except _STORE_ERRORS:
            self.report(tr("Could not read the desktop profile or finish recovery."))

    def release(self, *_):
        if self.active is not None:
            lease, _ = self.active
            self.active = None
            lease.__exit__(None, None, None)

    def refresh(self, data):
        for button in self.buttons:
            button.setEnabled(False)
        self.current = self.history = self.shell_undo = self.record = None
        version = data.get("profileVersion")
        if type(version) is not int or version != profile.VERSION or "palette" not in data:
            self.summary.setText(tr("Sign in to an updated desktop to use profiles."))
            return
        try:
            self.current = profile.snapshot(data)
            self.shell_undo = shell_history(data)
            if os.path.lexists(self.stores.journal):
                with self.stores.locked():
                    self.record, recovered = self.stores.settle(self.shell_undo, self.current)
                if recovered is not None:
                    self.report(tr("Desktop profile change recovered.") if recovered else
                                tr("Interrupted profile change rolled back where it was still applied."))
            if self.record is not None and self.record["anchor"] != self.shell_undo:
                self.record = None
            self.history = self.shell_undo if self.record is None or self.record["shell"] else None
        except _STORE_ERRORS:
            self.summary.setText(tr("Could not read the desktop profile or finish recovery."))
            self.edit.setEnabled(self.current is not None)
            return
        name = (tr("{theme} with custom colours").format(theme=self.current["theme"])
                if self.current["palette"] else self.current["theme"])
        self.summary.setText(tr("{theme} · Share appearance, bar and dock settings. Shortcuts are optional.")
                             .format(theme=name))
        for button in (self.edit, self.save, self.load):
            button.setEnabled(True)
        self.undo.setEnabled(bool(self.undo_changes() or self.has_local_undo()))

    def has_local_undo(self):
        if not self.record:
            return False
        readers = {"dock": self.stores.dock, "shortcuts": lambda: shortcut_overrides(self.stores.shortcut_data())}
        for source, changes in self.record["changes"].items():
            try:
                current = readers[source]()
                if any(current.get(name) == applied for name, (_, applied) in changes.items()):
                    return True
            except _STORE_ERRORS:
                continue
        return False

    def report(self, message):
        self.window.feedback.setText(message)

    def edit_colours(self):
        self.review(self.current, "edit")

    def export_profile(self):
        self.window.appearance_request("desktopPreferences", refreshed=self.save_current)

    def export_shortcuts(self):
        dialog = QDialog(self.window)
        dialog.setWindowTitle(tr("Share desktop settings"))
        layout = QVBoxLayout(dialog)
        layout.addWidget(note(tr("Share appearance, bar and dock settings. Pinned apps stay on this desktop.")))
        include = QCheckBox(tr("Include custom keys for built-in shortcuts"))
        layout.addWidget(include)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        cancel = QPushButton(tr("Cancel"))
        cancel.setDefault(True)
        cancel.clicked.connect(dialog.reject)
        buttons.addWidget(cancel)
        save = QPushButton(tr("Continue to save"))
        save.clicked.connect(dialog.accept)
        buttons.addWidget(save)
        accepted = dialog.exec()
        result = include.isChecked() if accepted else None
        dialog.deleteLater()
        return result

    def save_current(self):
        if not self.save.isEnabled():
            return
        dock = shortcuts = None
        # Older shells have no portable bar or dock UI in Settings.
        if "bar" in self.current:
            include = self.export_shortcuts()
            if include is None:
                return
            try:
                dock = self.stores.dock()
                if include:
                    shortcuts = shortcut_overrides(self.stores.shortcut_data())
            except _STORE_ERRORS:
                self.report(tr("Could not read the selected settings for export."))
                return
        path, _ = QFileDialog.getSaveFileName(
            self.window, tr("Export desktop profile"), "kazeni-profile.json", tr("Kazeni desktop profile (*.json)"),
            options=QFileDialog.Option.DontResolveSymlinks)
        if not path:
            return
        target = Path(path)
        # Keep the existing safeguard for unrelated settings files.
        try:
            profile.read_profile(target)
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            self.report(tr("Choose a new file or an existing Kazeni desktop profile."))
            return
        try:
            profile.write_profile(target, self.current, dock=dock, shortcuts=shortcuts)
        except (OSError, ValueError):
            self.report(tr("Could not save this profile. Choose a writable file."))
            return
        self.report(tr("Desktop profile exported."))

    def import_profile(self):
        path, _ = QFileDialog.getOpenFileName(
            self.window, tr("Import desktop profile"), "", tr("Kazeni desktop profile (*.json)"),
            options=QFileDialog.Option.DontResolveSymlinks)
        if not path:
            return
        try:
            desired = profile.read_profile(Path(path))
        except OSError:
            self.report(tr("Could not open this profile."))
            return
        except ValueError:
            self.report(tr("Invalid or incompatible desktop profile. Nothing changed."))
            return
        self.review(desired, "import")

    def undo_changes(self):
        if self.history is None:
            return {}
        return profile.undo_profile(self.history["before"], self.history["applied"], self.current)

    def undo_import(self):
        self.review(self.current | self.undo_changes(), "undo")

    def review(self, desired, action):
        recorded = self.record["changes"] if action == "undo" and self.record else {}
        if action == "edit" or ("bar" not in self.current and self.record is None
                               and not {"bar", "dock", "shortcuts"} & desired.keys()):
            self.review_legacy(desired, action)
            return
        if desired.get("shortcuts") or recorded.get("shortcuts"):
            self.request_bindings(lambda binds: self.review_extended(desired, action, recorded, binds))
        else:
            self.review_extended(desired, action, recorded, None)

    def review_legacy(self, desired, action):
        if desired == self.current and action != "edit":
            self.report(tr("These settings already match.") if action == "import"
                        else tr("No imported changes remain to undo."))
            return
        expected = self.current if action != "undo" else {"current": self.current, "undo": self.history}
        dialog = ProfileDialog(self.window, self.assets, self.current, desired, action)
        accepted = dialog.exec()
        result = dialog.desired
        dialog.deleteLater()
        if accepted:
            self.apply_shell(expected, result, action)

    def request_bindings(self, finished):
        def received(ok, result):
            try:
                binds = json.loads(result) if ok else None
                if isinstance(binds, list) and all(
                        isinstance(bind, dict) and type(bind.get("modmask", 0)) is int
                        and isinstance(bind.get("key") or "", str)
                        and isinstance(bind.get("description") or "", str) for bind in binds):
                    binds = [bind for bind in binds if not bind.get("submap")]
                else:
                    binds = None
            except (TypeError, ValueError):
                binds = None
            finished(binds)
        self.window.query([HYPRCTL, "-j", "binds"], received)

    def plan_shortcuts(self, data, requested, binds):
        values = user_settings.effective(user_settings.check(data)[0])
        known = Counter(self.window.settings_binds(values, user_settings.resolved(values)))
        fixed = set()
        for bind in binds:
            keys = bind_keys(bind)
            if keys is None:
                continue
            key = (bind.get("description") or "", keys)
            if known[key]:
                known[key] -= 1
            else:
                fixed.add(keys)
        return shortcut_changes(data, requested, fixed), fixed

    def local_review(self, desired, recorded, binds):
        info = {"dock": {}, "dock_before": {}, "shortcuts": {}, "resolved": {}, "notes": [],
                "conflicts": {}, "missing": set(), "show_shortcuts": bool(desired.get("shortcuts") or
                                                                        recorded.get("shortcuts"))}
        if "dock" in desired or recorded.get("dock"):
            try:
                dock = self.stores.dock()
                target = desired.get("dock", {})
                if "dock" in recorded:
                    target = {name: before for name, (before, applied) in recorded["dock"].items()
                              if dock[name] == applied}
                info["dock_before"] = dock
                info["dock"] = {name: [dock[name], after] for name, after in target.items() if dock[name] != after}
            except _STORE_ERRORS:
                info["notes"].append(tr("Dock settings are unavailable and will be skipped."))
        if info["show_shortcuts"]:
            try:
                if binds is None:
                    raise ValueError()
                data = self.stores.shortcut_data()
                requested = desired.get("shortcuts", {})
                if "shortcuts" in recorded:
                    current = shortcut_overrides(data)
                    requested = {name: before for name, (before, applied) in recorded["shortcuts"].items()
                                 if current.get(name) == applied}
                (patch, conflicts, missing, resolved), _ = self.plan_shortcuts(data, requested, binds)
                info.update(shortcuts=patch, conflicts=conflicts, missing=missing, resolved=resolved)
            except _STORE_ERRORS:
                info["notes"].append(tr("Shortcut bindings cannot be checked right now and will be skipped."))
        return info

    def review_extended(self, desired, action, recorded, binds):
        current, history, shell_undo, previous = self.current, self.history, self.shell_undo, self.record
        if current is None or self.window.appearance_busy:
            self.report(tr("Desktop settings changed. Review the current settings and try again."))
            return
        info = self.local_review(desired, recorded, binds)
        shell = current | profile.snapshot(desired)
        if "bar" not in current and "bar" in shell:
            del shell["bar"]
            info["notes"].append(tr("This shell does not support portable bar settings."))
        if shell == current and not any(info[key] for key in ("dock", "shortcuts", "notes", "conflicts", "missing")):
            self.report(tr("These settings already match.") if action == "import"
                        else tr("No imported changes remain to undo."))
            return
        dialog = ProfileDialog(self.window, self.assets, current, shell, action, info)
        accepted = dialog.exec()
        include_shortcuts = action == "undo" or (dialog.shortcut_opt is not None and dialog.shortcut_opt.isChecked())
        dialog.deleteLater()
        if not accepted:
            return
        changes = {}
        if info["dock"]:
            changes["dock"] = info["dock"]
        if include_shortcuts and info["shortcuts"]:
            changes["shortcuts"] = info["shortcuts"]
        if shell == current and not changes:
            return
        if changes.get("shortcuts"):
            self.request_bindings(lambda latest: self.commit(
                action, current, history, shell_undo, previous, shell, changes, latest))
        else:
            self.commit(action, current, history, shell_undo, previous, shell, changes, None)

    def commit(self, action, current, history, shell_undo, previous, desired, changes, binds):
        lease = None
        try:
            if (self.window.appearance_busy or (current, shell_undo, previous)
                    != (self.current, self.shell_undo, self.record)):
                raise Stale()
            fixed = set()
            if changes.get("shortcuts"):
                if binds is None:
                    raise Stale()
                data = self.stores.shortcut_data()
                requested = {name: after for name, (_, after) in changes["shortcuts"].items()}
                (patch, _, _, _), fixed = self.plan_shortcuts(data, requested, binds)
                if patch != changes["shortcuts"]:
                    raise Stale()
            shell_change = current != desired or (action == "undo" and history is not None)
            if action == "import":
                anchor = {"before": current, "applied": desired} if shell_change else shell_undo
                next_record = record(anchor, shell_change, changes)
            else:
                next_record = record(None if shell_change else shell_undo, False, {})
            lock = self.stores.locked()
            lock.__enter__()
            lease = lock
            state = self.stores.read()
            journal_record = state["record"]
            effective = journal_record if journal_record and journal_record["anchor"] == shell_undo else None
            if state["pending"] or effective != previous:
                raise Stale()
            same_anchor = shell_change and next_record["anchor"] == shell_undo
            self.stores.stage(state, next_record, changes, shell_change, fixed, same_anchor=same_anchor)
            if not shell_change:
                self.record = next_record
                self.history = None
                self.undo.setEnabled(action == "import")
                self.report(tr("Desktop profile applied.") if action == "import" else tr("Import undone."))
                return
            expected = current if action == "import" else {"current": current, "undo": history}
            args = self.shell_arguments(expected, desired, action)
            self.active = (lease, args)
            lease = None
            self.window.appearance_request(*args)
        except Stale:
            self.report(tr("Desktop settings changed. Review the current settings and try again."))
        except _STORE_ERRORS:
            self.report(tr("Could not complete the profile change. Reopen Appearance to check recovery."))
        finally:
            if lease is not None:
                lease.__exit__(None, None, None)

    @staticmethod
    def shell_arguments(expected, desired, action):
        return "applyDesktopProfile", json.dumps(expected), json.dumps(desired), action

    def apply_shell(self, expected, desired, action):
        self.window.appearance_request(*self.shell_arguments(expected, desired, action))

    def apply_response(self, ok, data, args):
        """Settle an extended apply reply before Settings refreshes its appearance controls."""
        extended = self.active is not None and tuple(args) == self.active[1]
        try:
            if not ok:
                self.report(tr("Could not confirm the change. Review the current appearance and try again."))
            else:
                current = profile.snapshot(data)
                if extended:
                    _, committed = self.stores.settle(shell_history(data), current)
                else:
                    committed = current == json.loads(args[2])
                if committed:
                    messages = {"import": tr("Desktop profile applied."), "undo": tr("Import undone."),
                                "edit": tr("Shell colours updated.")}
                    self.report(messages[args[3]])
                else:
                    self.report(tr("The desktop returned different settings. Review the current appearance."))
        except _STORE_ERRORS:
            self.report(tr("Could not complete the profile change. Reopen Appearance to check recovery."))
        finally:
            if extended:
                self.release()
        return True
