local shell = "qs -p /usr/share/kazeni/quickshell/shell.qml"

local function exists(path)
    local file, _, code = io.open(path)
    if file then
        file:close()
    end
    return file ~= nil or code ~= 2 -- 2 is ENOENT. A file that may not be read exists too.
end

-- Disposable agent guests show the same desktop without clipboard history and personal settings.
local agent_guest = exists("/dev/kazeni-task") or exists("/dev/virtio-ports/org.kazeni.agent")

hl.monitor({
    output = "",
    mode = "preferred",
    position = "auto",
    scale = "auto",
})

hl.on("hyprland.start", function()
    -- The shell holds the clipboard history, so a crash must not write its memory to the disk.
    -- The soft limit lets programs that it starts turn core dumps on again.
    hl.exec_cmd("ulimit -S -c 0; " .. shell .. " 2>&1 | systemd-cat -t kazeni-shell")
    hl.exec_cmd([[
        if [ -f /etc/kazeni-installed ] &&
            [ ! -e /dev/kazeni-task ] && [ ! -e /dev/virtio-ports/org.kazeni.agent ]; then
            exec kazeni-setup --first-boot
        fi
    ]])
    -- Hyprland reads a leading "[" as window rules, so these must start with a word.
    hl.exec_cmd("test -f /etc/kazeni-installed && exec hypridle -c /usr/share/kazeni/session/hypridle.conf")
    hl.exec_cmd("test -f /etc/kazeni-installed && exec /usr/lib/hyprpolkitagent/hyprpolkitagent")
    hl.exec_cmd([[
        kazeni-session-check && if [ -f "$XDG_RUNTIME_DIR/kazeni-ready" ] && [ -e /dev/kazeni-task ]; then
            if [ -e /dev/virtio-ports/org.kazeni.agent ]; then
                exec foot --hold --title="Kazeni · Coding session" /usr/bin/kazeni-coding-agent
            fi
            exec foot --hold --title="Kazeni task" /usr/bin/kazeni-task-agent
        fi
    ]])
end)

-- The keyboard chosen in Setup or System settings. Guests and the live image have no such file and use US English.
local input = { kb_layout = "us", kb_variant = "", kb_options = "" }
local console = io.open("/etc/vconsole.conf")
if console then
    for line in console:lines() do
        local key, value = line:match('^XKB(%u+)="?([%w_,:-]*)"?$')
        if key == "LAYOUT" and value ~= "" then
            input.kb_layout = value
        elseif key == "VARIANT" then
            input.kb_variant = value
        elseif key == "OPTIONS" then
            input.kb_options = value
        end
    end
    console:close()
end
hl.config({ input = input })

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
        background_color = "rgba(131a1cff)",
        disable_hyprland_logo = true,
        disable_splash_rendering = true,
        -- The live session starts Hyprland directly so that it can retry with software rendering.
        disable_watchdog_warning = true,
        -- An update replaces this file while the desktop runs. The new one applies at the next sign-in.
        disable_autoreload = true,
    },
    cursor = {
        -- Software cursors work with virtual DRM devices without cursor planes.
        no_hardware_cursors = 1,
    },
})

hl.animation({ leaf = "windows", enabled = true, speed = 1.6, bezier = "default" })
hl.animation({ leaf = "fade", enabled = true, speed = 1.6, bezier = "default" })
hl.animation({ leaf = "workspaces", enabled = true, speed = 1.6, bezier = "default", style = "fade" })
-- A screenshot must not show the frame that was used to select it.
hl.layer_rule({ match = { namespace = "^selection$" }, no_anim = true })

-- Every shortcut has a description, "Group: action". The shortcut list (Super+F1) reads the
-- bindings from the running Hyprland, so it always matches this file and the personal file.
-- Bindings with the same description become one line there. kazeni_shortcut lets that list
-- run a shortcut by its description.
local actions = {}
-- Each binding by its keys, so that settings.lua can change the keys that the user changed.
local bound = {}

local function bind(keys, description, dispatcher, options)
    options = options or {}
    options.description = description
    actions[description] = dispatcher
    bound[keys] = { description = description, dispatcher = dispatcher, options = options,
        object = hl.bind(keys, dispatcher, options) }
end

function kazeni_shortcut(description)
    return actions[description] or hl.dsp.no_op()
end

-- Hyprland tells the running shell directly. Starting a program for each key takes seconds on a busy computer.
local function call(name)
    return hl.dsp.global("kazeni:" .. name)
end

bind("SUPER + F1", "Desktop: Keyboard shortcuts", call("shortcuts"))
bind("SUPER + Space", "Desktop: Search and launch", call("launcher"))
bind("SUPER + Tab", "Desktop: All windows and workspaces", call("overview"))
bind("SUPER + Return", "Desktop: Terminal", hl.dsp.exec_cmd("foot"))
bind("SUPER + E", "Desktop: Files", hl.dsp.exec_cmd("thunar"))
bind("SUPER + S", "Desktop: Control centre", call("settings"))
bind("SUPER + N", "Desktop: Notifications", call("notifications"))
if not agent_guest then
    bind("SUPER + SHIFT + V", "Desktop: Clipboard history", call("clipboard"))
end
bind("SUPER + A", "Desktop: Agent commands", call("agents"))
bind("SUPER + K", "Desktop: Kitsu", call("kitsu"))
bind("SUPER + L", "Desktop: Lock the screen", hl.dsp.exec_cmd("/usr/share/kazeni/session/lock"))

bind("Print", "Screenshots: Area or window", hl.dsp.exec_cmd("kazeni-screenshot area"))
bind("SUPER + SHIFT + S", "Screenshots: Area or window", hl.dsp.exec_cmd("kazeni-screenshot area"))
bind("SUPER + Print", "Screenshots: Active window", hl.dsp.exec_cmd("kazeni-screenshot window"))
-- The kernel often takes Alt+Print for itself (SysRq), so the key above is the documented one.
bind("ALT + Print", "Screenshots: Active window", hl.dsp.exec_cmd("kazeni-screenshot window"))
bind("SHIFT + Print", "Screenshots: Whole screen", hl.dsp.exec_cmd("kazeni-screenshot screen"))

bind("ALT + Tab", "Windows: Next window", hl.dsp.window.cycle_next())
bind("ALT + SHIFT + Tab", "Windows: Previous window", hl.dsp.window.cycle_next({ next = false }))
bind("SUPER + Q", "Windows: Close", hl.dsp.window.close())
bind("ALT + F4", "Windows: Close", hl.dsp.window.close())
bind("SUPER + F", "Windows: Maximise or restore", hl.dsp.window.fullscreen({ mode = "maximized", action = "toggle" }))
bind("SUPER + SHIFT + F", "Windows: Full screen", hl.dsp.window.fullscreen({ mode = "fullscreen", action = "toggle" }))
bind("SUPER + V", "Windows: Float or tile", hl.dsp.window.float({ action = "toggle" }))
bind("SUPER + J", "Windows: Change the split direction", hl.dsp.layout("togglesplit"))

local directions = { "left", "right", "up", "down" }
for _, direction in ipairs(directions) do
    bind("SUPER + " .. direction, "Windows: Go to the window on that side", hl.dsp.focus({ direction = direction }))
end
for _, direction in ipairs(directions) do
    bind("SUPER + SHIFT + " .. direction, "Windows: Move the window to that side", hl.dsp.window.move({ direction = direction }))
end
for _, direction in ipairs(directions) do
    bind("SUPER + ALT + " .. direction, "Windows: Move the window to the monitor on that side",
        hl.dsp.window.move({ monitor = direction:sub(1, 1) }))
end
bind("SUPER + mouse:272", "Windows: Move with the mouse", hl.dsp.window.drag(), { mouse = true })
bind("SUPER + mouse:273", "Windows: Resize with the mouse", hl.dsp.window.resize(), { mouse = true })

-- Key codes 10 to 18 are the number row in every keyboard layout.
for workspace = 1, 9 do
    bind("SUPER + code:" .. (9 + workspace), "Workspaces: Go to a workspace", hl.dsp.focus({ workspace = workspace }))
end
for workspace = 1, 9 do
    bind("SUPER + SHIFT + code:" .. (9 + workspace), "Workspaces: Move the window to a workspace",
        hl.dsp.window.move({ workspace = workspace }))
end
bind("SUPER + CTRL + right", "Workspaces: Next workspace", hl.dsp.focus({ workspace = "r+1" }))
bind("SUPER + CTRL + left", "Workspaces: Previous workspace", hl.dsp.focus({ workspace = "r-1" }))

-- The shell changes the setting and shows it on the screen. These keys also work while it is locked.
for _, key in ipairs({
    { "XF86AudioRaiseVolume", "Volume up", "volumeUp", true },
    { "XF86AudioLowerVolume", "Volume down", "volumeDown", true },
    { "XF86AudioMute", "Mute", "volumeMute" },
    { "XF86AudioMicMute", "Mute the microphone", "microphoneMute" },
    { "XF86MonBrightnessUp", "Brightness up", "brightnessUp", true },
    { "XF86MonBrightnessDown", "Brightness down", "brightnessDown", true },
    { "XF86AudioPlay", "Play or pause", "mediaPlay" },
    { "XF86AudioPause", "Play or pause", "mediaPlay" },
    { "XF86AudioNext", "Next track", "mediaNext" },
    { "XF86AudioPrev", "Previous track", "mediaPrevious" },
}) do
    bind(key[1], "Sound and screen: " .. key[2], hl.dsp.global("kazeni:" .. key[3]),
        { locked = true, repeating = key[4] or false })
end

-- Personal settings come last, so that a mistake in them cannot remove anything above: first the
-- choices from System settings, then the user's own file, which has the last word.
if not agent_guest then
    -- A mistake in the module itself makes require return an empty table.
    local settings = require("/usr/share/kazeni/hypr/settings")
    if type(settings.apply) == "function" then
        settings.apply(bind, bound)
    end
    dofile("/usr/share/kazeni/hypr/personal.lua")
end
