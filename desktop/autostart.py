"""Apps that start with the desktop: the user's entries in ${XDG_CONFIG_HOME:-~/.config}/autostart.

Apps write .desktop files there by themselves, and System settings adds, turns off and removes them.
`kazeni-autostart` starts them once per session on an installed system, following the parts of the
XDG Autostart and Desktop Entry specifications that matter: Hidden, OnlyShowIn, NotShowIn, TryExec,
Terminal, Path and the quoting and field codes of Exec. Exec never goes through a shell, and one app
that fails does not hold up the others.

Each app runs in its own systemd scope in the slice of this sign-in, kazeni-apps-<session>.slice. An
app that stops takes no other with it, and the session's start script stops the slice at sign-out,
so background apps do not run twice after the next sign-in. `kazeni-autostart --app NAME.desktop`
starts one installed app the same way, for the user's own shortcuts.
"""

import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from user_settings import write_atomic  # noqa: E402 - an isolated interpreter does not search this folder

GROUP = "[Desktop Entry]"
LIMIT = 64 * 1024
APP = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,200}\.desktop")
SESSION = re.compile(r"[A-Za-z0-9]{1,32}")
SLICE = re.compile(r"kazeni-apps-([A-Za-z0-9]{1,32})\.slice")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def read_limited(path):
    """The bytes of a regular file of at most LIMIT bytes. Raises OSError or ValueError.

    It never waits for a pipe and never reads more than LIMIT + 1 bytes of a huge file."""
    handle = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(handle, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("It is not a regular file.")
        data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("The file is too large.")
    return data


def config_home(environ=os.environ):
    base = environ.get("XDG_CONFIG_HOME", "")
    return Path(base) if base.startswith("/") else Path(environ.get("HOME") or Path.home()) / ".config"


def folder(environ=os.environ):
    return config_home(environ) / "autostart"


def application_folders(environ=os.environ):
    """Where installed apps keep their entries, the user's own first."""
    data = environ.get("XDG_DATA_HOME", "")
    home = Path(data) if data.startswith("/") else Path(environ.get("HOME") or Path.home()) / ".local/share"
    dirs = [Path(d) for d in (environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
            if d.startswith("/")]
    return [d / "applications" for d in (home, *dirs)]


def unescape(value):
    """The escapes of string values: \\s, \\n, \\t, \\r and \\\\."""
    result, index = [], 0
    while index < len(value):
        char = value[index]
        if char == "\\" and index + 1 < len(value):
            index += 1
            char = {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}.get(value[index], "\\" + value[index])
        result.append(char)
        index += 1
    return "".join(result)


def parse(text):
    """The keys of the [Desktop Entry] group without translations. Raises ValueError."""
    keys, group = {}, None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            group = line
            continue
        if group != GROUP or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if "[" not in key:
            keys.setdefault(key, value.strip())
    if not keys:
        raise ValueError("It has no [Desktop Entry] group.")
    return keys


def boolean(keys, name):
    return keys.get(name, "").lower() == "true"


def split_exec(value, keys, path):
    """Exec as a list of words, by the rules of the Desktop Entry specification. Raises ValueError."""
    value = unescape(value)
    words, word, quoted, index, started = [], [], False, 0, False
    while index < len(value):
        char = value[index]
        if quoted:
            if char == "\\" and index + 1 < len(value) and value[index + 1] in '"`$\\':
                index += 1
                word.append(value[index])
            elif char == '"':
                quoted = False
            else:
                word.append(char)
        elif char == '"':
            quoted = started = True
        elif char in " \t":
            if started:
                words.append("".join(word))
            word, started = [], False
        else:
            word.append(char)
            started = True
        index += 1
    if quoted:
        raise ValueError("Exec has a quote that is not closed.")
    if started:
        words.append("".join(word))
    result = []
    for word in words:
        if word in ("%f", "%F", "%u", "%U", "%d", "%D", "%n", "%N", "%v", "%m"):
            continue  # Files and links: none at startup. The rest is deprecated.
        if word == "%i":
            if keys.get("Icon"):
                result += ["--icon", unescape(keys["Icon"])]
            continue
        out, position = [], 0
        while position < len(word):
            char = word[position]
            if char == "%":
                code = word[position + 1:position + 2]
                if code == "%":
                    out.append("%")
                elif code == "c":
                    out.append(unescape(keys.get("Name", "")))
                elif code == "k":
                    out.append(str(path))
                else:
                    raise ValueError(f"Exec has an unknown field code %{code}.")
                position += 2
                continue
            out.append(char)
            position += 1
        result.append("".join(out))
    if not result or not result[0]:
        raise ValueError("Exec names no program.")
    return result


def found(program, environ=os.environ):
    if "\0" in program:
        return False
    if "/" in program:
        return os.access(program, os.X_OK) and Path(program).is_file()
    return shutil.which(program, path=environ.get("PATH", os.defpath)) is not None


class Entry:
    """One file in the folder, as the page shows it and as the runner starts it."""

    def __init__(self, path, environ=os.environ):
        self.path = Path(path)
        self.problem = ""
        self.keys = {}
        try:
            self.keys = parse(read_limited(self.path).decode("utf-8"))
        except UnicodeDecodeError:
            self.problem = "The file is not UTF-8 text."
        except OSError as error:
            self.problem = f"It cannot be read: {error.strerror}."
        except ValueError as error:
            self.problem = str(error)
        self.name = unescape(self.keys.get("Name", "")) or self.path.stem
        self.enabled = not (boolean(self.keys, "Hidden")
                            or self.keys.get("X-GNOME-Autostart-enabled", "").lower() == "false")
        self.argv = []
        if not self.problem:
            if self.keys.get("Type", "Application") != "Application":
                self.problem = "It is not an application."
            elif "Exec" not in self.keys:
                self.problem = "It has no Exec line."
            else:
                try:
                    self.argv = split_exec(self.keys["Exec"], self.keys, self.path)
                    if any("\0" in word for word in self.argv):
                        raise ValueError("Exec holds a NUL character.")
                except ValueError as error:
                    self.problem = str(error)

    def skip_reason(self, environ=os.environ):
        """Why it does not start here, or ""."""
        if self.problem:
            return self.problem
        if not self.enabled:
            return "It is turned off."
        desktops = {d for d in environ.get("XDG_CURRENT_DESKTOP", "").split(":") if d}
        only = {d for d in self.keys.get("OnlyShowIn", "").split(";") if d}
        if only and not only & desktops:
            return "It starts only in " + ", ".join(sorted(only)) + "."
        if {d for d in self.keys.get("NotShowIn", "").split(";") if d} & desktops:
            return "It does not start in this desktop."
        if self.keys.get("TryExec") and not found(unescape(self.keys["TryExec"]), environ):
            return "Its program is not installed."
        if not found(self.argv[0], environ):
            return f"{self.argv[0]} is not installed."
        return ""

    def command(self):
        return ["foot", "--", *self.argv] if boolean(self.keys, "Terminal") else self.argv


def entries(environ=os.environ):
    directory = folder(environ)
    try:
        files = sorted(p for p in directory.iterdir() if p.suffix == ".desktop" and p.is_file())
    except OSError:
        return []
    return [Entry(p, environ) for p in files]


def installed(environ=os.environ, startable=False):
    """Installed apps that a person can open: [(desktop id, name, path)], sorted by name.

    With startable, only apps that would start with this desktop, so that Startup apps does not
    offer one that is then skipped, such as an app for another desktop only."""
    apps = {}
    for base in application_folders(environ):
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.desktop")):
            app = path.relative_to(base).as_posix().replace("/", "-")
            if app in apps:
                continue  # The first folder wins, as in the specification.
            entry = Entry(path, environ)
            hidden = boolean(entry.keys, "NoDisplay") or boolean(entry.keys, "Hidden")
            unusable = entry.problem or hidden or not entry.keys.get("Name")
            if startable and not unusable:
                unusable = entry.skip_reason(environ)
            apps[app] = None if unusable else (app, entry.name, path)
    return sorted((a for a in apps.values() if a), key=lambda a: a[1].lower())


def find_app(app, environ=os.environ):
    """The entry of an installed app by its desktop id, such as org.gnome.Maps.desktop, or None."""
    if not isinstance(app, str) or not APP.fullmatch(app):
        return None
    for base in application_folders(environ):
        if (base / app).is_file():
            return base / app
        if "-" in app and base.is_dir():
            for path in sorted(base.rglob("*.desktop")):
                if path.relative_to(base).as_posix().replace("/", "-") == app:
                    return path
    return None


def add(source, environ=os.environ, app=None):
    """Start an installed app with the desktop: copy its entry, as other desktops do.

    app is its desktop id, which also tells apps with the same file name in different folders apart."""
    source = Path(source)
    target = folder(environ) / (app if app and APP.fullmatch(app) else source.name)
    if not target.exists():
        write_atomic(target, source.read_bytes(), 0o644)
    set_enabled(target, True)
    return target


def set_enabled(path, on):
    """Turn an entry on or off and keep the file. Off is Hidden=true, which every desktop knows."""
    path = Path(path)
    lines, group, done = [], None, False
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if group == GROUP and not on and not done:
                lines.append("Hidden=true")
                done = True
            group = stripped
        elif group == GROUP and stripped.partition("=")[0].strip() in ("Hidden", "X-GNOME-Autostart-enabled"):
            continue
        lines.append(line)
    if group == GROUP and not on and not done:
        lines.append("Hidden=true")
    write_atomic(path, ("\n".join(lines) + "\n").encode(), 0o644)


def installed_session(root=Path("/")):
    return ((root / "etc/kazeni-installed").is_file() and not (root / "run/archiso").exists()
            and not (root / "dev/kazeni-task").exists()
            and not (root / "dev/virtio-ports/org.kazeni.agent").exists())


def systemd_tool(name, environ):
    """A systemd tool when the user's service manager runs, or None."""
    runtime = environ.get("XDG_RUNTIME_DIR", "")
    if not runtime.startswith("/") or not (Path(runtime) / "systemd/private").exists():
        return None
    return shutil.which(name, path=environ.get("PATH", os.defpath))


def session_slice(environ):
    session = environ.get("XDG_SESSION_ID", "")
    return f"kazeni-apps-{session}.slice" if SESSION.fullmatch(session) else ""


def launch(argv, directory, name, environ=os.environ):
    """Start one app in its own scope in the slice of this sign-in. Raises OSError or ValueError."""
    command = list(argv)
    run, part = systemd_tool("systemd-run", environ), session_slice(environ)
    if run and part:
        label = CONTROL.sub("", name)[:100] or "app"
        # An app that ignores the request to stop is ended after 5 seconds, so it never holds up signing
        # out. Exec runs without a shell, so systemd must not expand $ in it either.
        command = [run, "--user", "--scope", "--quiet", "--collect", "--expand-environment=no",
                   "--property=TimeoutStopSec=5", f"--slice={part}",
                   f"--description=Kazeni startup app: {label}", "--", *argv]
    subprocess.Popen(command, cwd=directory, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True, env=dict(environ))


def stop_earlier_sessions(environ, root=Path("/")):
    """Stop the apps of sign-ins that ended without stopping them, for example when the desktop crashed."""
    control = systemd_tool("systemctl", environ)
    if not control:
        return
    try:
        listed = subprocess.run([control, "--user", "list-units", "--type=slice", "--all", "--plain",
                                 "--no-legend", "kazeni-apps-*.slice"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return
    current = session_slice(environ)
    for line in listed.stdout.splitlines():
        unit = (line.split() or [""])[0]
        match = SLICE.fullmatch(unit)
        if match and unit != current and not (root / "run/systemd/sessions" / match[1]).exists():
            print(f"Stopping the startup apps of an earlier sign-in: {unit}")
            try:
                subprocess.run([control, "--user", "stop", unit], capture_output=True, timeout=30)
            except (OSError, subprocess.SubprocessError):
                pass


def start(environ=os.environ, root=Path("/")):
    """Start every entry that should start. Returns the number of entries that failed."""
    if not installed_session(root):
        return 0
    runtime = environ.get("XDG_RUNTIME_DIR", "")
    session = environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
    if not runtime.startswith("/") or not session or "/" in session:
        print("No session to start apps in.", file=sys.stderr)
        return 0
    try:
        # Once per session, also when Hyprland calls this twice.
        os.close(os.open(Path(runtime) / f"kazeni-autostart-{session}", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError:
        return 0
    stop_earlier_sessions(environ, root)
    failed = 0
    for entry in entries(environ):
        # One entry, whatever is wrong with it, never stops the others.
        try:
            reason = entry.skip_reason(environ)
            if reason:
                print(f"{entry.path.name}: not started. {reason}")
                failed += bool(entry.problem)
                continue
            launch(entry.command(), directory(entry, environ), entry.name, environ)
            print(f"{entry.path.name}: started.")
        except Exception as error:  # noqa: BLE001 - see above
            print(f"{entry.path.name}: could not start. {getattr(error, 'strerror', None) or error}")
            failed += 1
    return failed


def directory(entry, environ):
    home = environ.get("HOME") or str(Path.home())
    path = unescape(entry.keys.get("Path", "")) or home
    return path if Path(path).is_dir() else home


def start_app(app, environ=os.environ):
    """Start one installed app, for an own shortcut. Returns 0 when it started."""
    path = find_app(app, environ)
    if not path:
        print(f"{app}: this app is not installed.", file=sys.stderr)
        return 1
    entry = Entry(path, environ)
    try:
        if entry.problem:
            raise ValueError(entry.problem)
        launch(entry.command(), directory(entry, environ), entry.name, environ)
    except Exception as error:  # noqa: BLE001 - a plain message instead of a trace
        print(f"{app}: could not start. {getattr(error, 'strerror', None) or error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--app"] and len(sys.argv) == 3:
        sys.exit(start_app(sys.argv[2]))
    start()
