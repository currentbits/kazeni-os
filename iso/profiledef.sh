#!/usr/bin/env bash
iso_name=kazeni
iso_label=KAZENI_M0
iso_publisher="Kazeni Project"
iso_application="Kazeni 0.51.0, guest protocol 1"
iso_version=0.51.0
install_dir=kazeni
bootmodes=('uefi.systemd-boot')
pacman_conf=pacman.conf
airootfs_image_type=squashfs
airootfs_image_tool_options=(-comp zstd -Xcompression-level 5 -b 128K -processors 3 -mem 512M)
# The packages set the permissions of all other files.
file_permissions=(
    ["/etc/shadow"]="0:0:400"
)
