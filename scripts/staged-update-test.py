#!/usr/bin/env python3
"""Upgrade a disposable encrypted installation twice using two TEST ONLY builds."""
import argparse
import importlib.util
from pathlib import Path
import subprocess
import tempfile

import stage_repository

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("update_trial", ROOT / "scripts/update-test.py")
update = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update)
require = update.require


def installed(trial, name, release):
    state = trial.state(name)
    require(state["version"] == f"{release.version} {release.version}" and not state["unfinished"], str(state))
    return state


def exercise(trial, first, second, fingerprint, staged):
    machine, server = trial.machine, trial.server
    initial = stage_repository.stage(first, staged, fingerprint, test=True)
    server.repository = staged
    with machine.boot("first"):
        update.started(trial, "first", first=True)
        setup = trial.step("start", f"""
set -eu
echo 1 >/home/tester/.local/state/kazeni/welcome-complete
echo first >/home/tester/staging-document
sha256sum /etc/locale.conf /etc/vconsole.conf >/home/tester/settings-before
{trial.add} --fingerprint {fingerprint}
echo ready""", 180)
        require(setup.rstrip().endswith("ready"), setup)
        before = trial.state("initial")
        server.repository = None
        unavailable = trial.step("unavailable", "kazeni-update; echo status-$?", 120)
        require("404" in unavailable and "status-1" in unavailable, unavailable)
        require(before == trial.state("after-unavailable"), "State changed on unavailable source")
        server.repository = staged
        trial.update("install-first", initial.version.split("-")[0])
        first_install = installed(trial, "first-installed", initial)
        trial.off()

    # Rotate while the client is offline. Keep the same server and main fingerprint.
    later = stage_repository.stage(second, staged, fingerprint, test=True)
    with machine.boot("second"):
        update.started(trial, "second")
        before = installed(trial, "before-preview", initial)
        preview = trial.step("decline", "printf 'n\\n' | kazeni-update", 360)
        require("Update cancelled" in preview and f"{initial.version} → {later.version}" in preview
                and stage_repository.updater.day(later.arch) in preview, preview)
        require(before == trial.state("after-preview"), "Declining modified active lists, packages or checkpoints")
        trial.update("install-second", later.version.split("-")[0])
        installed(trial, "second-installed", later)
        keys = trial.step("keys", "gpg --homedir /etc/pacman.d/gnupg --list-options show-unusable-subkeys "
                          f"--list-keys {fingerprint}")
        require("revoked:" in keys, "Pacman did not learn the old signing key's revocation")
        trial.off()

    with machine.boot("updated"):
        update.started(trial, "updated")
        installed(trial, "after-reboot", later)
        trial.tested("tested-set", later.arch)
        result = trial.step("up-to-date", "kazeni-update", 300)
        require("No updates are waiting" in result, result)
        report = trial.step("select-checkpoint", r"""
set -eu
sha256sum -c /home/tester/settings-before
echo latest >/home/tester/staging-document
entry=$(kazeni-recovery list | python -c 'import json,sys; p=json.load(sys.stdin)["checkpoints"][0]; assert p["complete"]; print(p["id"])')
bootctl set-oneshot "$entry.conf"
echo selected "$entry"
""", 180)
        require("selected kazeni-recovery-" in report, report)
        point = report.split("selected ")[-1].strip()
        trial.off()

    with machine.boot("recovery-staged"):
        update.started(trial, "recovery")
        recovered = installed(trial, "recovered", initial)
        require(recovered["root"] == "/" + point, str(recovered))
        require(recovered["packages"] == first_install["packages"], "Recovered package versions differ")
        report = trial.step("verify-home", """set -eu
sha256sum -c /home/tester/settings-before
test "$(cat /home/tester/staging-document)" = latest
echo preserved""")
        require(report.rstrip().endswith("preserved"), report)
        trial.off()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("first", type=Path, help="first signed build containing the preview")
    parser.add_argument("second", type=Path, help="later build with a replacement signer and revoked first signer")
    parser.add_argument("--fingerprint", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(mode=0o700, parents=True)
    image = args.image.resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=output) as temp:
        disk = Path(temp)
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "target.qcow2", "32G"], cwd=disk, check=True)
        machine = update.install_test.Console(disk, output)
        credentials = update.install_test.install(machine, image)
        machine.network = "user,model=virtio-net-pci"
        with update.Server(output, image, 0) as server:
            try:
                exercise(update.Trial(machine, server, {"secrets": credentials}), args.first.resolve(),
                         args.second.resolve(), args.fingerprint.upper(), disk / "stage")
            finally:
                server.shutdown()
    print("PASS: staged upgrades, revocation, cancellation, subsequent update and recovery boot.")


if __name__ == "__main__":
    main()
