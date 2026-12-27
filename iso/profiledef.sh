#!/usr/bin/env bash
iso_name=kazeni
iso_label=KAZENI_M0
iso_publisher="Kazeni Project"
iso_application="Kazeni 0.53.0, guest protocol 1"
iso_version=0.53.0
install_dir=kazeni
bootmodes=('uefi.systemd-boot')
pacman_conf=pacman.conf
airootfs_image_type=squashfs
# Level 19 keeps the ISO below the 2 GiB that GitHub accepts for a file. With the apps of 0.53 the root file system
# took 2105 MB with level 5, and 1975 MB with level 19. Unpacking zstd is as fast at every level; only the build takes
# longer. Blocks stay at 128 KiB: with 1 MiB blocks the root took 1861 MB, but every small read unpacked a whole block,
# and the live desktop needed about 50 s more to start.
airootfs_image_tool_options=(-comp zstd -Xcompression-level 19 -b 128K -processors 3 -mem 512M)
# The packages set the permissions of all other files.
file_permissions=(
    ["/etc/shadow"]="0:0:400"
)
