"""Decide whether a guest image and these tools understand each other.

The host code and the code in a guest are updated at different times. An installed system gets new
packages, but keeps the image that it was installed from. Both sides therefore state the number of
their protocol: the image in its ISO volume descriptor, which the image's checksum covers.

The protocol is everything that the host expects inside a Linux guest: the operations and replies of
desktop/coding-agent and desktop/task-agent, the names and permissions of the virtio disks and ports,
the job disk under /scratch, the package channel, and the programs that CI steps and containers need.
Raise PROTOCOL when one of these changes. Raise OLDEST when the host no longer works with an earlier
image, or when an earlier image must not be used any more for a security reason.

This is a check for compatibility, not for trust. The host treats every guest as hostile.
"""
import re

PROTOCOL = 1
OLDEST = 1
_NAME = re.compile(rb"Kazeni (\d{1,4}\.\d{1,4}\.\d{1,4}), guest protocol (\d{1,4})", re.I)  # xorriso writes capitals.


def describe(path):
    """Return the version, protocol and build date of an image. It is read, not mounted."""
    with open(path, "rb") as stream:
        stream.seek(16 * 2048)
        block = stream.read(2048)
    if len(block) != 2048 or block[:7] != b"\x01CD001\x01":
        raise ValueError("This file is not a Kazeni guest image.")
    if not (match := _NAME.fullmatch(block[574:702].rstrip(b" \0"))):
        raise ValueError("This guest image does not state its guest protocol. It is older than Kazeni 0.51 "
                         "or not from Kazeni. A new image is needed.")
    date = block[813:821]
    return dict(version=match[1].decode(), protocol=int(match[2]),
                built=b"-".join((date[:4], date[4:6], date[6:])).decode() if date.isdigit() else None)


def check(path):
    """Refuse an image that these tools cannot use. Return its description."""
    image = describe(path)
    if image["protocol"] < OLDEST:
        raise ValueError(f"The guest image from Kazeni {image['version']} is too old for these tools. "
                         f"It has guest protocol {image['protocol']}, and at least {OLDEST} is needed. A new image is needed.")
    if image["protocol"] > PROTOCOL:
        raise ValueError(f"The guest image from Kazeni {image['version']} is newer than these tools. "
                         f"It has guest protocol {image['protocol']}, and they know {PROTOCOL}. Update Kazeni first.")
    return image
