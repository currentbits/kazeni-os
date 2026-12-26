"""A file that looks like a Kazeni guest image to kazeni.guest_image. It holds nothing else."""


def write(path, name="KAZENI 0.51.0, GUEST PROTOCOL 1", date="2026122411205600"):
    descriptor = bytearray(2048)
    descriptor[:7] = b"\x01CD001\x01"
    descriptor[574:702] = name.encode().ljust(128)
    descriptor[813:829] = date.encode()
    path.write_bytes(bytes(16 * 2048) + descriptor)
    return path
