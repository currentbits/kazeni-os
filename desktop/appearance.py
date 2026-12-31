"""Apply the shell theme to applications that have their own settings."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time

SHARE = Path('/usr/share/kazeni')
# These are the base, text, accent and mint tokens in quickshell/Theme.qml.
PALETTES = {
    'Wind': ('131a1c', 'f7f2e7', 'ffb17a', '92d8bd', '6ab2bb'),
    'Orbit': ('0e1020', 'f3f5ff', 'b4a2ff', '8edfff', '91aff8'),
    'Porcelain': ('191d26', 'f9fbff', 'a7c7ff', 'b6dfed', '94aedf'),
}
EDITOR_SCHEMES = {theme: f'kazeni-{theme.lower()}' for theme in PALETTES}


def xdg(name, default):
    path = Path(os.environ.get(name, ''))
    return path if path.is_absolute() else Path.home() / default


def selected_theme():
    settings = xdg('XDG_STATE_HOME', '.local/state') / 'kazeni/shell.json'
    try:
        # A broken preferences file must not delay the lock screen. In particular,
        # opening a FIFO in the usual way waits for somebody to write to it.
        with open(settings, 'rb', opener=lambda path, flags: os.open(path, flags | os.O_NONBLOCK)) as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return 'Wind'
            data = stream.read(65537)
        if len(data) > 65536:
            return 'Wind'
        theme = json.loads(data).get('theme')
        if isinstance(theme, str) and theme in PALETTES:
            return theme
    except (OSError, ValueError, AttributeError, RecursionError):
        pass
    return 'Wind'


def foot_config(stock, theme):
    base, foreground, accent, mint, blue = PALETTES[theme]
    main = stock.split('[colors-dark]', 1)[0]
    return (f'{main}[colors-dark]\n'
            f'background={base}\nforeground={foreground}\n'
            f'regular2={mint}\nregular3={accent}\nregular4={blue}\n'
            f'cursor={base} {accent}\n')


def apply_foot(theme):
    """Refresh stock profiles and leave hand-edited files and symlinks alone."""
    path = xdg('XDG_CONFIG_HOME', '.config') / 'foot/foot.ini'
    stock = (SHARE / 'foot/foot.ini').read_bytes()
    configs = {name: foot_config(stock.decode(), name).encode() for name in PALETTES}
    desired = configs[theme]
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            return
        current = path.read_bytes()
        if current == desired or (current != stock and current not in configs.values()):
            return
    except FileNotFoundError:
        info = None

    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as draft:
        temporary = Path(draft.name)
        try:
            if info is not None:
                os.fchmod(draft.fileno(), stat.S_IMODE(info.st_mode))
            draft.write(desired)
            draft.close()
            if info is None:
                try:
                    path.hardlink_to(temporary)
                except FileExistsError:
                    pass
            else:
                latest = path.lstat()
                if latest.st_ino == info.st_ino and latest.st_ctime_ns == info.st_ctime_ns:
                    temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def apply_editor(theme):
    # Gio distinguishes an explicit preference from the default, even if they have the same value.
    from gi.repository import Gio

    source = Gio.SettingsSchemaSource.get_default()
    schema = source.lookup('org.gnome.TextEditor', True) if source else None
    if schema is None:
        return
    settings = Gio.Settings.new_full(schema, None, None)
    key = 'style-scheme'
    current = settings.get_string(key)
    desired = EDITOR_SCHEMES[theme]
    if current == desired:
        return
    if current in EDITOR_SCHEMES.values() or (current == 'Adwaita' and settings.get_user_value(key) is None):
        settings.set_string(key, desired)
        Gio.Settings.sync()


def lock(runtime):
    custom = xdg('XDG_CONFIG_HOME', '.config') / 'hypr/hyprlock.conf'
    command = ['/usr/bin/hyprlock', '--no-fade-in', '-c']
    try:
        if custom.is_file():
            if subprocess.call([*command, custom]) == 0:
                return 0
        else:
            theme = selected_theme()
            base, foreground, accent, *_ = PALETTES[theme]
            template = (SHARE / 'session/hyprlock.conf.in').read_text()
            with tempfile.NamedTemporaryFile(mode='w', dir=runtime, prefix='kazeni-hyprlock-',
                                             suffix='.conf') as config:
                config.write(template.format(wallpaper=theme.lower(), base=base, foreground=foreground,
                                             accent=accent))
                config.flush()
                if subprocess.call([*command, config.name]) == 0:
                    return 0
    except (OSError, ValueError, KeyError, IndexError) as error:
        print(f'Kazeni lock appearance: {error}', file=sys.stderr)
    return subprocess.call([*command, SHARE / 'session/hyprlock.conf'])


def notify_shell(state):
    # A review may be waiting in the area picker or starting Qt. Remember
    # the transition even if the user unlocks before it processes events.
    runtime = os.environ.get('XDG_RUNTIME_DIR')
    if runtime:
        try:
            marker = Path(runtime) / 'kazeni-review-session'
            # Never follow a link or block the lock screen on a named pipe.
            with tempfile.NamedTemporaryFile(dir=runtime, delete=False) as pending:
                pending.write(b'locked' if state == 'lock' else str(time.monotonic_ns()).encode())
            try:
                os.replace(pending.name, marker)
            finally:
                Path(pending.name).unlink(missing_ok=True)
        except OSError:
            pass
    # Do not let a missing or unresponsive shell prevent locking the session.
    try:
        subprocess.run(['/usr/bin/qs', '-p', str(SHARE / 'quickshell/shell.qml'),
                        'ipc', 'call', 'kazeni', 'sessionLock', state],
                       timeout=0.75, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        pass


def main(args):
    if len(args) == 2 and args[0] == 'apply' and args[1] in PALETTES:
        theme = args[1]
        for apply in (apply_foot, apply_editor):
            try:
                apply(theme)
            except (OSError, ImportError) as error:
                print(f'Kazeni appearance: {error}', file=sys.stderr)
        return 0
    if args == ['lock']:
        notify_shell('lock')
        try:
            return lock(os.environ['XDG_RUNTIME_DIR'])
        finally:
            notify_shell('unlock')
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
