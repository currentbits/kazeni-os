local shell = "qs -p /usr/share/kazeni/quickshell/shell.qml"

hl.monitor({
    output = "",
    mode = "preferred",
    position = "auto",
    scale = "auto",
})

hl.on("hyprland.start", function()
    hl.exec_cmd(shell .. " 2>&1 | systemd-cat -t kazeni-shell")
    hl.exec_cmd([[
        if [ -f /etc/kazeni-installed ] &&
            [ ! -e /dev/kazeni-task ] && [ ! -e /dev/virtio-ports/org.kazeni.agent ]; then
            exec kazeni-setup --first-boot
        fi
    ]])
    hl.exec_cmd("[ -f /etc/kazeni-installed ] && exec hypridle -c /usr/share/kazeni/session/hypridle.conf")
    hl.exec_cmd("[ -f /etc/kazeni-installed ] && exec /usr/lib/hyprpolkitagent/hyprpolkitagent")
    hl.exec_cmd([[
        kazeni-session-check && if [ -f "$XDG_RUNTIME_DIR/kazeni-ready" ] && [ -e /dev/kazeni-task ]; then
            if [ -e /dev/virtio-ports/org.kazeni.agent ]; then
                exec foot --hold --title="Kazeni · Coding session" /usr/bin/kazeni-coding-agent
            fi
            exec foot --hold --title="Kazeni task" /usr/bin/kazeni-task-agent
        fi
    ]])
end)

hl.config({
    general = {
        layout = "dwindle",
        gaps_in = 4,
        gaps_out = 8,
        border_size = 2,
        resize_on_border = true,
        col = {
            active_border = "rgba(a45d3fff)",
            inactive_border = "rgba(c7c3b9ff)",
        },
    },
    dwindle = {
        preserve_split = true,
    },
    decoration = {
        rounding = 8,
        shadow = { enabled = false },
        blur = { enabled = false },
    },
    animations = {
        enabled = true,
    },
    misc = {
        background_color = "rgba(f5f2eaff)",
        disable_hyprland_logo = true,
        disable_splash_rendering = true,
        -- The live session starts Hyprland directly so that it can retry with software rendering.
        disable_watchdog_warning = true,
    },
    cursor = {
        -- Software cursors work with virtual DRM devices without cursor planes.
        no_hardware_cursors = 1,
    },
})

hl.animation({ leaf = "windows", enabled = true, speed = 1.6, bezier = "default" })
hl.animation({ leaf = "fade", enabled = true, speed = 1.6, bezier = "default" })
hl.animation({ leaf = "workspaces", enabled = true, speed = 1.6, bezier = "default", style = "fade" })

hl.bind("SUPER + Return", hl.dsp.exec_cmd("foot"))
hl.bind("SUPER + E", hl.dsp.exec_cmd("thunar"))
hl.bind("SUPER + Space", hl.dsp.exec_cmd(shell .. " ipc call kazeni launcher"))
hl.bind("SUPER + A", hl.dsp.exec_cmd(shell .. " ipc call kazeni agents"))
hl.bind("SUPER + Tab", hl.dsp.exec_cmd(shell .. " ipc call kazeni overview"))
hl.bind("SUPER + L", hl.dsp.exec_cmd("/usr/share/kazeni/session/lock"))
hl.bind("SUPER + S", hl.dsp.exec_cmd(shell .. " ipc call kazeni settings"))
hl.bind("SUPER + N", hl.dsp.exec_cmd(shell .. " ipc call kazeni notifications"))
hl.bind("SUPER + K", hl.dsp.exec_cmd(shell .. " ipc call kazeni kitsu"))
hl.bind("SUPER + Q", hl.dsp.window.close())
hl.bind("SUPER + F", hl.dsp.window.fullscreen({ mode = "maximized", action = "toggle" }))
hl.bind("SUPER + V", hl.dsp.window.float({ action = "toggle" }))
hl.bind("SUPER + J", hl.dsp.layout("togglesplit"))

for _, direction in ipairs({ "left", "right", "up", "down" }) do
    hl.bind("SUPER + " .. direction, hl.dsp.focus({ direction = direction }))
    hl.bind("SUPER + SHIFT + " .. direction, hl.dsp.window.move({ direction = direction }))
end

for workspace = 1, 4 do
    hl.bind("SUPER + " .. workspace, hl.dsp.focus({ workspace = workspace }))
    hl.bind("SUPER + SHIFT + " .. workspace, hl.dsp.window.move({ workspace = workspace }))
end

hl.bind("SUPER + mouse:272", hl.dsp.window.drag(), { mouse = true })
hl.bind("SUPER + mouse:273", hl.dsp.window.resize(), { mouse = true })
