#!/usr/bin/env python3
"""Check recovery storage and removal, then boot the survivor on a fresh encrypted QEMU disk."""
import argparse
import importlib.util
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("update_trial", ROOT / "scripts/update-test.py")
update = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update)

# Only the disposable installed guest runs these steps. No disk or checkpoint name comes from the operator.
SETUP = r"""
set -eu
echo 1 > /home/tester/.local/state/kazeni/welcome-complete
echo first > /etc/checkpoint-trial
kazeni-update --checkpoint-only
echo second > /etc/checkpoint-trial
kazeni-update --checkpoint-only
echo third > /etc/checkpoint-trial
echo latest > /home/tester/checkpoint-document
echo ready
"""
TOOLS = r"""
python -I - <<'PYTHON'
import json
from pathlib import Path
import subprocess

def listing():
    return json.loads(subprocess.check_output(['kazeni-recovery', 'list']))

def remove(row, token):
    return subprocess.run(['kazeni-recovery', 'remove', row['id'], token]).returncode

before = listing()
new, old = before['checkpoints']
"""
INTERRUPT = TOOLS + r"""
import runpy
from unittest.mock import patch

assert all(row['complete'] and row['boot_bytes'] > 0 for row in (new, old)), before
assert not new['token'] and new['reason'] and old['token'], before
print('protected', new['id'], new['reason'], flush=True)
assert remove(new, old['token']) != 0
entry = Path('/boot/loader/entries') / (old['id'] + '.conf')
with entry.open('a') as stream:
    stream.write('\n# changed after selection\n')
assert remove(old, old['token']) != 0
current, changed = listing()['checkpoints']
assert current['id'] == new['id'] and changed['id'] == old['id']
assert changed['token'] and changed['token'] != old['token']
print('stale selection rejected', flush=True)

# Fail immediately after removing the menu entry. Only this process runs
# the fault injection. The next boot uses the installed helper unmodified.
main = runpy.run_path('/usr/local/bin/kazeni-recovery')['main']
unlink = Path.unlink
def interrupt(path, *args, **kwargs):
    unlink(path, *args, **kwargs)
    if path == entry:
        raise OSError('simulated interruption after removing menu entry')

with patch.object(Path, 'unlink', interrupt):
    assert main(['remove', changed['id'], changed['token']]) == 1
assert not entry.exists()
assert (Path('/boot/kazeni-recovery') / old['id'] / 'vmlinuz-linux').is_file()
print('removal interrupted')
PYTHON
"""
CLEANUP = TOOLS + r"""
assert new['complete'] and not new['token'], before
assert not old['complete'] and old['token'] and old['boot_bytes'] > 0, before
assert remove(old, old['token']) == 0
assert remove(old, old['token']) != 0
after = listing()
assert after['boot_free'] > before['boot_free'], (before, after)
assert [point['id'] for point in after['checkpoints']] == [new['id']], after
assert not (Path('/boot/kazeni-recovery') / old['id']).exists()
assert not (Path('/boot/loader/entries') / (old['id'] + '.conf')).exists()
assert old['id'] not in subprocess.check_output(['btrfs', 'subvolume', 'list', '/'], text=True)
assert Path('/etc/checkpoint-trial').read_text().strip() == 'third'
print('EFI bytes recovered', after['boot_free'] - before['boot_free'])
subprocess.run(['bootctl', 'set-oneshot', new['id'] + '.conf'], check=True)
print('cleanup passed')
PYTHON
"""
VERIFY = r"""
python -I - <<'PYTHON'
from pathlib import Path
import json
import subprocess

point, = json.loads(subprocess.check_output(['kazeni-recovery', 'list']))['checkpoints']
assert point['running'] and point['complete'] and not point['token'], point
assert subprocess.check_output(['findmnt', '-no', 'FSROOT', '/'], text=True).strip() == '/' + point['id']
assert Path('/etc/checkpoint-trial').read_text().strip() == 'second'
assert Path('/home/tester/checkpoint-document').read_text().strip() == 'latest'
print('recovery boot passed')
PYTHON
"""


def exercise(trial):
    machine = trial.machine
    with machine.boot("checkpoints"):
        update.started(trial, "checkpoints", first=True)
        setup = trial.step("create-points", SETUP, 240)
        update.require(setup.rstrip().endswith("ready"), setup)
        interrupted = trial.step("interrupt", INTERRUPT, 360)
        update.require(interrupted.rstrip().endswith("removal interrupted"), interrupted)
        trial.off()
    with machine.boot("resume-cleanup"):
        update.started(trial, "resume-cleanup")
        cleanup = trial.step("cleanup", CLEANUP, 360)
        update.require(cleanup.rstrip().endswith("cleanup passed"), cleanup)
        trial.off()
    with machine.boot("recovery-survivor"):
        update.started(trial, "survivor")
        report = trial.step("check-survivor", VERIFY, 120)
        update.require(report.rstrip().endswith("recovery boot passed"), report)
        trial.off()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--output", type=Path, required=True, help="new directory for test records")
    args = parser.parse_args()
    image = args.image.resolve(strict=True)
    output = args.output.resolve()
    output.mkdir(mode=0o700, parents=True)
    with tempfile.TemporaryDirectory(dir=output) as temp:
        disk = Path(temp)
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "target.qcow2", "32G"], cwd=disk, check=True)
        machine = update.install_test.Console(disk, output)
        credentials = update.install_test.install(machine, image)
        machine.network = "user,model=virtio-net-pci"
        with update.Server(output, image, 0) as server:
            try:
                exercise(update.Trial(machine, server, {"secrets": credentials}))
            finally:
                server.shutdown()
    print("PASS: removed an older checkpoint and booted the surviving recovery entry with current home data.")


if __name__ == "__main__":
    main()
