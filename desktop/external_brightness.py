"""Read or set only the continuous DDC/CI luminance control of one DRM connector."""

from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys

DRM = Path("/sys/class/drm")


def identify(name):
    if not re.fullmatch(r"(?:DP|HDMI-A|DVI-[DI])-[0-9]+(?:-[0-9]+)*", name):
        raise ValueError("Select an external display with DDC/CI support.")
    matches = [p for p in DRM.glob("card*-" + name)
               if re.fullmatch(r"card[0-9]+-" + name, p.name)
               and (p / "status").read_text().strip() == "connected"]
    if len(matches) != 1:
        raise ValueError("Could not identify a single connected display.")
    connector = matches[0]
    bus = re.fullmatch(r"i2c-([0-9]+)", (connector / "ddc").resolve(strict=True).name)
    edid = (connector / "edid").read_bytes()
    if not bus or len(edid) < 128:
        raise ValueError("The display has no usable DDC/CI connection.")
    return bus[1], sha256(connector.name.encode() + edid).hexdigest()


def command(bus, *args):
    return subprocess.run(["/usr/bin/ddcutil", "--bus", bus, "--terse", *args],
                          timeout=5, capture_output=True, check=True, text=True).stdout


def read(bus):
    value = re.search(r"^VCP 10 C\s+(\d+)\s+(\d+)\s*$", command(bus, "getvcp", "10"), re.M)
    if value and 0 <= int(value[1]) <= int(value[2]) <= 65535 and int(value[2]):
        return int(value[1]), int(value[2])
    raise ValueError("This display did not report a usable brightness range.")


def brightness(name, identity=None, percent=None):
    bus, token = identify(name)
    if identity is not None and (identity != token or not 1 <= int(percent) <= 100):
        raise ValueError("Check the selected display and brightness again.")
    current, maximum = read(bus)
    if identity is not None:
        if identify(name) != (bus, token):
            raise ValueError("The connected display changed.")
        target = max(1, round(int(percent) * maximum / 100))
        command(bus, "setvcp", "10", str(target))
        current, maximum = read(bus)
    return dict(identity=token, percent=round(100 * current / maximum))


if __name__ == "__main__":
    try:
        if len(sys.argv) not in (2, 4):
            raise ValueError("Choose a display.")
        print(json.dumps(brightness(*sys.argv[1:])))
    except ValueError as error:
        sys.exit(str(error))
    except (OSError, subprocess.SubprocessError):
        sys.exit("Could not reach this display. Check its DDC/CI setting and cable, then try again.")
