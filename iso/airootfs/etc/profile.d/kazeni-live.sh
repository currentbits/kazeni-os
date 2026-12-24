# Start the live or agent desktop on its autologin VT.
if [ ! -f /etc/kazeni-installed ] && [ "$(id -u)" = 1000 ] && [ "$(tty)" = /dev/tty1 ] && [ -z "${WAYLAND_DISPLAY:-}" ]; then
    export XDG_VTNR=1 XDG_SESSION_TYPE=wayland XDG_CURRENT_DESKTOP=Hyprland
    export QT_QPA_PLATFORM=wayland
    export LANG=C.UTF-8 LC_ALL=C.UTF-8
    # Launch the compositor directly so the launcher can retry with software rendering.
    kazeni_retry_software=0
    if [ "$(kazeni-hardware --graphics)" = accelerated ]; then
        if ! systemd-cat -t kazeni-desktop Hyprland -c /usr/share/kazeni/hypr/hyprland.lua; then
            echo "Desktop failed with accelerated graphics. Retrying with software rendering."
            kazeni_retry_software=1
        fi
    else
        kazeni_retry_software=1
    fi
    if [ "${kazeni_retry_software:-0}" = 1 ]; then
        LIBGL_ALWAYS_SOFTWARE=1 AQ_NO_MODIFIERS=1 QT_QUICK_BACKEND=software \
            systemd-cat -t kazeni-desktop Hyprland -c /usr/share/kazeni/hypr/hyprland.lua || :
    fi
    unset kazeni_retry_software
    echo "Desktop exited. Run journalctl -b -t kazeni-desktop for session diagnostics."
fi
