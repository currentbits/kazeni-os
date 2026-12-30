"""Exercise live firmware registration and the Adaptec build download."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
OVERLAY = ROOT / "iso/airootfs"
HOOK = OVERLAY / "usr/lib/initcpio/install/kazeni_local_firmware"

HARNESS = r"""
set -eo pipefail
shopt -s extglob
declare -A _addedmodules _modpaths
_optmoduleroot="$2"
KERNELVERSION=6.test
modules="$2/usr/lib/modules/$KERNELVERSION/kernel/drivers"
mkdir -p "$modules"/{scsi,usb/host}
wd="$modules/scsi/wd719x.ko.zst"
renesas="$modules/usb/host/xhci-pci-renesas.ko.zst"
touch "$wd" "$renesas"

scenario="$3"
modinfo() {
    case "${!#}" in
        wd719x)
            printf '%s\0' "filename: $wd" 'name: wd719x' 'depends: eeprom_93cx6' \
                'firmware: wd719x-risc.bin' 'firmware: wd719x-wcs.bin'
            case "$scenario" in
                extra) printf '%s\0' 'firmware: new.bin' ;;
                softdep) printf '%s\0' 'softdep: pre: extra_module' ;;
                error) return 1 ;;
            esac ;;
        xhci_pci_renesas)
            printf '%s\0' "filename: $renesas" 'name: xhci_pci_renesas' 'depends:' \
                'firmware: renesas_usb_fw.mem' ;;
    esac
    return 0
}

firmware_dir="$2/usr/lib/firmware"
mkdir -p "$firmware_dir"
case "$scenario" in
    local) touch "$firmware_dir"/{wd719x-risc.bin.zst,wd719x-wcs.bin,renesas_usb_fw.mem} ;;
    partial) touch "$firmware_dir/wd719x-risc.bin.zst" ;;
esac
add_firmware() {
    compgen -G "$firmware_dir/$1?(.zst)" >/dev/null || return 1
    printf 'included %s\n' "$1"
}
add_module() { printf 'standard add_module %s\n' "$1"; }
msg2() { printf "$1\n" "${@:2}"; }

source "$1"
build
for module in wd719x xhci_pci_renesas; do
    if [[ ${_addedmodules[$module]} == 1 ]]; then
        printf 'registered %s\n' "$module"
    else
        add_module "$module"
    fi
done
for path in "${!_modpaths[@]}"; do
    printf 'image module %s\n' "${path##*/}"
done
"""


class LiveFirmware(unittest.TestCase):
    def run_hook(self, scenario):
        with tempfile.TemporaryDirectory() as root:
            result = subprocess.run(
                ["bash", "-c", HARNESS, "bash", HOOK, root, scenario],
                capture_output=True, text=True, check=True,
            )
        return result.stdout

    def test_hook_runs_before_block(self):
        conf = (OVERLAY / "etc/mkinitcpio.conf.d/archiso.conf").read_text()
        self.assertIn(" kazeni_local_firmware block ", conf)

    def test_missing_firmware_keeps_both_real_modules_and_wd_dependency(self):
        output = self.run_hook("missing")
        self.assertIn("standard add_module eeprom_93cx6", output)
        self.assertIn("image module wd719x.ko.zst", output)
        self.assertIn("image module xhci-pci-renesas.ko.zst", output)
        self.assertIn("wd719x local-only firmware missing: wd719x-risc.bin wd719x-wcs.bin.", output)
        self.assertIn("xhci_pci_renesas local-only firmware missing: renesas_usb_fw.mem.", output)

    def test_all_local_firmware_leaves_registration_to_mkinitcpio(self):
        output = self.run_hook("local")
        for firmware in ("wd719x-risc.bin", "wd719x-wcs.bin", "renesas_usb_fw.mem"):
            self.assertIn(f"included {firmware}", output)
        self.assertIn("standard add_module wd719x", output)
        self.assertIn("standard add_module xhci_pci_renesas", output)
        self.assertNotIn("local-only firmware missing:", output)

    def test_partial_local_firmware_names_only_the_missing_file(self):
        output = self.run_hook("partial")
        self.assertIn("included wd719x-risc.bin", output)
        self.assertIn("wd719x local-only firmware missing: wd719x-wcs.bin.", output)
        self.assertIn("image module wd719x.ko.zst", output)

    def test_unrecognized_or_failed_metadata_uses_standard_registration(self):
        for scenario in ("extra", "softdep", "error"):
            with self.subTest(scenario=scenario):
                output = self.run_hook(scenario)
                self.assertIn("standard add_module wd719x", output)
                self.assertNotIn("wd719x local-only firmware missing:", output)
                self.assertIn("image module xhci-pci-renesas.ko.zst", output)


DOWNLOAD_HARNESS = r"""
curl() {
    local output=${@: -2:1} url=${!#}
    case "$url" in
        https://web.archive.org/*)
            echo primary
            if [[ $SCENARIO != primary && $SCENARIO != wrong-primary ]]; then
                echo partial > "$output"
                return 22
            fi
            echo archive > "$output" ;;
        https://vault.centos.org/7.9.2009/os/Source/SPackages/aic94xx-firmware-30-6.el7.src.rpm)
            echo vault
            if [[ $SCENARIO == wrong-rpm ]]; then
                echo corrupt > "$output"
            else
                echo source-rpm > "$output"
            fi ;;
        https://aur.archlinux.org/*)
            echo licence
            echo licence > "$output" ;;
        *) return 99 ;;
    esac
}
sha256sum() {
    local digest file
    while read -r digest file; do
        case "$digest" in
            45e0f9d84d05c478f30f253c913ff2e784ba5e7fbe9b1ca9dd92af182eb3378f)
                echo check-rpm
                [[ $(cat "$file") == source-rpm ]] || return 1 ;;
            0608a919b95e65e8fe3c0cbc15f7e559716bda39a6efca863417a65f75e15478)
                echo check-archive
                [[ $(cat "$file") == archive && $SCENARIO != wrong-primary ]] || return 1 ;;
            6e0dd2831a66437e87659ed31384f11bdc7720bc539d2efa063fbb7f4ac0e46c)
                echo check-licence
                [[ $(cat "$file") == licence ]] || return 1 ;;
            9e50d13ca69e03cf51f44e49035910c252c89c21497e2b78a35b16b5018c76d5)
                echo check-firmware
                [[ $(cat "$file") == firmware ]] || return 1 ;;
            *) return 99 ;;
        esac
    done
}
bsdtar() {
    [[ $# == 3 && $1 == -xOf ]] || return 99
    echo "$3" >&2
    case "$(cat "$2"):$3" in
        source-rpm:aic94xx-seq-30-1.tar.gz)
            if [[ $SCENARIO == wrong-archive ]]; then
                echo corrupt
            else
                echo archive
            fi ;;
        archive:aic94xx_seq-30-1.noarch.rpm) echo binary-rpm ;;
        archive:README-94xx.pdf) echo readme ;;
        binary-rpm:lib/firmware/aic94xx-seq.fw) echo firmware ;;
        *) return 99 ;;
    esac
}
"""


@unittest.skipIf(os.geteuid() == 0, "firmware preparation requires an unprivileged user")
class AdaptecDownload(unittest.TestCase):
    def run_download(self, scenario):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            harness = directory / "harness.sh"
            harness.write_text(DOWNLOAD_HARNESS)
            output = directory / "output"
            result = subprocess.run(
                ["bash", ROOT / "packaging/prepare-aic94xx-firmware", output],
                env={**os.environ, "BASH_ENV": str(harness), "SCENARIO": scenario, "TMPDIR": root},
                capture_output=True, text=True,
            )
            self.assertCountEqual(directory.iterdir(), [harness, output])
            self.assertEqual((output / "COPYRIGHT.aic94xx").exists(), result.returncode == 0)
            return result

    def test_primary_success_skips_vault(self):
        result = self.run_download("primary")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         ["primary", "licence", "check-archive", "check-licence", "check-firmware"])

    def test_transfer_failure_uses_verified_vault_archive(self):
        result = self.run_download("fallback")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         ["primary", "vault", "check-rpm", "licence", "check-archive",
                          "check-licence", "check-firmware"])
        self.assertEqual(result.stderr.splitlines()[1:],
                         ["aic94xx-seq-30-1.tar.gz", "aic94xx_seq-30-1.noarch.rpm",
                          "README-94xx.pdf", "lib/firmware/aic94xx-seq.fw"])

    def test_invalid_downloads_stop_before_extracting_firmware(self):
        cases = {
            "wrong-primary": ["primary", "licence", "check-archive"],
            "wrong-rpm": ["primary", "vault", "check-rpm"],
            "wrong-archive": ["primary", "vault", "check-rpm", "licence", "check-archive"],
        }
        for scenario, checks in cases.items():
            with self.subTest(scenario=scenario):
                result = self.run_download(scenario)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout.splitlines(), checks)
                self.assertNotIn("aic94xx_seq-30-1.noarch.rpm", result.stderr)
                if scenario == "wrong-rpm":
                    self.assertNotIn("aic94xx-seq-30-1.tar.gz", result.stderr)
