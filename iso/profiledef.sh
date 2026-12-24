#!/usr/bin/env bash
iso_name=kazeni
iso_label=KAZENI_M0
iso_publisher="Kazeni Project"
iso_application="Kazeni Live Desktop"
iso_version=0.50.0
install_dir=kazeni
bootmodes=('uefi.systemd-boot')
pacman_conf=pacman.conf
airootfs_image_type=squashfs
airootfs_image_tool_options=(-comp zstd -Xcompression-level 5 -b 128K -processors 3 -mem 512M)
file_permissions=(
    ["/etc/shadow"]="0:0:400"
    ["/usr/local/bin/kazeni"]="0:0:755"
    ["/usr/local/bin/kazeni-install"]="0:0:755"
    ["/usr/local/bin/kazeni-mission"]="0:0:755"
    ["/usr/local/bin/kazeni-setup"]="0:0:755"
    ["/usr/local/bin/kazeni-store"]="0:0:755"
    ["/usr/local/bin/kazeni-settings"]="0:0:755"
    ["/opt/kazeni/scripts/kazeni-mcp"]="0:0:755"
    ["/etc/sudoers.d/kazeni-live"]="0:0:440"
)
