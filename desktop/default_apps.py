"""Per-user desktop associations and the regular Terminal and Files launchers."""

from configparser import ConfigParser
import os
from pathlib import Path
import sys

from autostart import config_home
from user_settings import APP, Changed, write_atomic

CATEGORIES = {
    "browser": ("Web browser", "chromium.desktop", "x-scheme-handler/https"),
    "terminal": ("Terminal", "foot.desktop", None),
    "files": ("Files", "thunar.desktop", "inode/directory"),
    "editor": ("Text editor", "org.gnome.TextEditor.desktop", "text/plain"),
    "images": ("Images", "org.xfce.ristretto.desktop", "image/png"),
    "video": ("Video", "mpv.desktop", "video/mp4"),
    "pdf": ("PDF", "org.gnome.Papers.desktop", "application/pdf"),
    "email": ("Email", None, "x-scheme-handler/mailto"),
}
GROUP = "Default Applications"


def mime_types():
    """Use the same file types as the system-wide Kazeni associations."""
    source = Path(__file__).with_name("mimeapps.list")
    if not source.is_file():
        source = Path("/usr/share/applications/hyprland-mimeapps.list")
    config = ConfigParser(interpolation=None)
    config.read(source, encoding="utf-8")
    defaults = config[GROUP] if config.has_section(GROUP) else {}
    types = {}
    for category, (_, default, primary) in CATEGORIES.items():
        if primary:
            related = (kind for kind, apps in defaults.items() if default in apps.split(";")
                       and (category != "video" or kind.startswith("video/")))
            types[category] = tuple(dict.fromkeys((primary, *related)))
    return types


def read_bytes(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


class DefaultApps:
    def __init__(self, config=None):
        from gi.repository import Gio, GLib
        self.gio, self.glib = Gio, GLib
        config = config_home() if config is None else config
        self.mime_file = config / "mimeapps.list"
        self.terminal_file = config / "kazeni" / "terminal"
        self.types = mime_types()

    def desktop_app(self, app_id):
        if not app_id or not APP.fullmatch(app_id):
            return None
        app = self.gio.DesktopAppInfo.new(app_id)
        if app and not app.get_is_hidden():
            return app
        return None

    def terminal(self):
        raw = read_bytes(self.terminal_file)
        chosen = raw.decode("utf-8", errors="replace").strip() if raw else ""
        return self.desktop_app(chosen) or self.desktop_app(CATEGORIES["terminal"][1])

    def options(self):
        options = {category: {} for category in CATEGORIES}
        for app in self.gio.AppInfo.get_all():
            app_id = app.get_id()
            if not app_id or not APP.fullmatch(app_id) or not app.should_show():
                continue
            types = set(app.get_supported_types() or ())
            for category, kinds in self.types.items():
                if types.intersection(kinds) or app_id == CATEGORIES[category][1]:
                    options[category][app_id] = app.get_display_name()
            if app_id == CATEGORIES["terminal"][1] or "TerminalEmulator" in (app.get_categories() or "").split(";"):
                options["terminal"][app_id] = app.get_display_name()
        return options

    def current(self, category):
        if category == "terminal":
            app = self.terminal()
            return app.get_display_name() if app else "Foot"
        current = {}
        for kind in self.types[category]:
            if kind.startswith("x-scheme-handler/"):
                app = self.gio.AppInfo.get_default_for_uri_scheme(kind.split("/", 1)[1])
            else:
                app = self.gio.AppInfo.get_default_for_type(kind, False)
            current[app.get_id() if app else None] = app.get_display_name() if app else "No app set"
        return next(iter(current.values())) if len(current) == 1 else "Varies by file or link type"

    def update_mime(self, defaults):
        raw = read_bytes(self.mime_file)
        keyfile = self.glib.KeyFile()
        if raw:
            text = raw.decode("utf-8")
            keyfile.load_from_data(text, len(raw), self.glib.KeyFileFlags.KEEP_COMMENTS |
                                   self.glib.KeyFileFlags.KEEP_TRANSLATIONS)
        keys = set(keyfile.get_keys(GROUP)[0]) if keyfile.has_group(GROUP) else set()
        removed = "Removed Associations"
        removed_keys = set(keyfile.get_keys(removed)[0]) if keyfile.has_group(removed) else set()
        for kind, app in defaults.items():
            if app is None:
                if kind in keys:
                    keyfile.remove_key(GROUP, kind)
                continue
            keyfile.set_string_list(GROUP, kind, [app])
            # An existing removal takes precedence when a consumer resolves handlers.
            if kind in removed_keys:
                entries = [item for item in keyfile.get_string_list(removed, kind) if item != app]
                if entries:
                    keyfile.set_string_list(removed, kind, entries)
                else:
                    keyfile.remove_key(removed, kind)
        content = keyfile.to_data()[0].encode("utf-8")
        if content != (raw or b""):
            write_atomic(self.mime_file, content, unchanged=lambda: read_bytes(self.mime_file) == raw)

    def choose(self, category, app):
        if app not in self.options()[category]:
            raise ValueError("That app is no longer available for this category.")
        if category == "terminal":
            write_atomic(self.terminal_file, (app + "\n").encode())
        else:
            self.update_mime(dict.fromkeys(self.types[category], app))

    def restore(self):
        self.update_mime({
            kind: CATEGORIES[category][1] for category, kinds in self.types.items() for kind in kinds
        })
        self.terminal_file.unlink(missing_ok=True)

    def launch(self, category):
        if category == "terminal":
            app = self.terminal()
            if app and app.launch([], None):
                return
            os.execlp("foot", "foot")
        folder = self.gio.File.new_for_path(str(Path.home()))
        if not self.gio.AppInfo.launch_default_for_uri(folder.get_uri(), None):
            os.execlp("thunar", "thunar")


class DefaultAppsPage:
    def default_apps_page(self):
        from PySide6.QtWidgets import QComboBox, QLabel
        page = self.page("Default apps", "Default apps",
                         "Choose which apps open files and links for your account.",
                         self.refresh_default_apps)
        self.default_choices = {}
        self.default_app_monitor = None
        for category, (title, _, _) in CATEGORIES.items():
            card = self.card(page, title)
            current = QLabel()
            current.setWordWrap(True)
            card.addWidget(current)
            choice = QComboBox()
            choice.setAccessibleName(title)
            card.addWidget(choice)
            choice.activated.connect(lambda _, key=category: self.change_default_app(key))
            self.default_choices[category] = current, choice
        self.button(page, "Restore Kazeni defaults", self.restore_default_apps)
        page.addStretch()

    def refresh_default_labels(self):
        apps = DefaultApps()
        for category, (current, _) in self.default_choices.items():
            current.setText(apps.current(category))

    def refresh_default_apps(self):
        apps = DefaultApps()
        if self.default_app_monitor is None:
            self.default_app_monitor = apps.gio.AppInfoMonitor.get()
            self.default_app_monitor.connect("changed", lambda _: self.refresh_default_labels())
        self.refresh_default_labels()
        options = apps.options()
        for category, (_, choice) in self.default_choices.items():
            choice.clear()
            choice.addItem("Choose an app…" if options[category] else "No compatible apps installed")
            for app_id, name in sorted(options[category].items(), key=lambda item: (item[1].casefold(), item[0])):
                choice.addItem(name, app_id)
            choice.setEnabled(bool(options[category]))

    def save_default_apps(self, save):
        apps = DefaultApps()
        try:
            save(apps)
        except Changed:
            message = "App associations changed elsewhere. Choose the app again."
        except (apps.glib.Error, OSError, ValueError) as error:
            message = f"Could not save your app settings. {error}"
        else:
            message = "Default apps saved."
        self.refresh_default_apps()
        self.feedback.setText(message)

    def change_default_app(self, category):
        app = self.default_choices[category][1].currentData()
        if app:
            self.save_default_apps(lambda apps: apps.choose(category, app))

    def restore_default_apps(self):
        self.save_default_apps(lambda apps: apps.restore())


def main(args):
    if len(args) != 1 or args[0] not in ("terminal", "files"):
        return 2
    apps = DefaultApps()
    try:
        apps.launch(args[0])
    except apps.glib.Error:
        fallback = {"terminal": "foot", "files": "thunar"}[args[0]]
        os.execlp(fallback, fallback)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
