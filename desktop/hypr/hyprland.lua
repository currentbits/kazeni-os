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
    -- Quickshell only watches application directories that exist at startup.
    -- Create this one before it scans, so the first web app appears immediately.
    local prepare = ""
    if not agent_guest then
        prepare = [[case $XDG_DATA_HOME in /*) ;; *) unset XDG_DATA_HOME ;; esac; ]]
            .. [[mkdir -p -- "${XDG_DATA_HOME:-$HOME/.local/share}/applications"; ]]
    end
    -- The shell holds the clipboard history, so a crash must not write its memory to the disk.
    -- The soft limit lets programs that it starts turn core dumps on again.
    hl.exec_cmd("ulimit -S -c 0; " .. prepare .. shell .. " 2>&1 | systemd-cat -t kazeni-shell")
    hl.exec_cmd([[
        if [ -f /etc/kazeni-installed ] &&
            [ ! -e /dev/kazeni-task ] && [ ! -e /dev/virtio-ports/org.kazeni.agent ]; then
            exec kazeni-setup --first-boot
        fi
    ]])
    if not agent_guest then
        hl.exec_cmd("test -f /etc/kazeni-installed && dbus-update-activation-environment --systemd WAYLAND_DISPLAY XDG_CURRENT_DESKTOP HYPRLAND_INSTANCE_SIGNATURE")
        hl.exec_cmd("test -f /etc/kazeni-installed && exec kazeni-firewall notice")
    end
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

-- Group gestures by finger count and axis so one physical swipe has one owner.
function kazeni_swipe(fingers, direction, action)
    local axis = direction == "horizontal" and "x" or "y"
    local total = 0
    hl.gesture({
        fingers = fingers,
        direction = direction,
        action = {
            start = function() total = 0 end,
            update = function(event) total = total + event.delta[axis] end,
            finish = function(event)
                if event.cancelled or math.abs(total) < 40 then
                    return
                end
                local description
                if action == "workspaces" then
                    description = total < 0 and "Workspaces: Next workspace" or "Workspaces: Previous workspace"
                elseif action == "overview" then
                    description = "Desktop: All windows and workspaces"
                else
                    description = "Desktop: Search and launch"
                end
                -- Call the action directly. Rebinding or turning off its keys leaves the swipe usable.
                hl.dispatch(kazeni_shortcut(description))
            end,
        },
    })
end

-- These terminal emulators use Ctrl+Shift+C/V for the clipboard.
local terminal_clipboard = {
    foot = true, footclient = true, ["kazeni-drop-down-terminal"] = true,
    alacritty = true, kitty = true, ["org.kde.konsole"] = true, konsole = true,
    ["org.gnome.console"] = true, ["org.gnome.terminal"] = true, ["org.wezfurlong.wezterm"] = true,
}

local function clipboard_key(copy)
    return function()
        local window = hl.get_active_window()
        if not window then
            return
        end
        local terminal = terminal_clipboard[(window.initial_class or ""):lower()]
        -- Ctrl+Insert copies without ever sending the terminal's interrupt key.
        local mods = terminal and "CTRL SHIFT" or "CTRL"
        local key = copy and (terminal and "c" or "Insert") or "v"
        for _, state in ipairs({ "down", "up" }) do
            hl.dispatch(hl.dsp.send_key_state({ mods = mods, key = key, state = state }))
        end
    end
end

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

local function bind(keys, description, dispatcher, options, menu_action)
    options = options or {}
    options.description = description
    actions[description] = menu_action or dispatcher
    bound[keys] = { description = description, dispatcher = dispatcher, options = options,
        object = hl.bind(keys, dispatcher, options) }
end

bind("SUPER + ALT + C", "Desktop: Copy", clipboard_key(true))
bind("SUPER + ALT + V", "Desktop: Paste", clipboard_key(false))

function kazeni_shortcut(description)
    return actions[description] or hl.dsp.no_op()
end

-- Hyprland tells the running shell directly. Starting a program for each key takes seconds on a busy computer.
local function call(name)
    return hl.dsp.global("kazeni:" .. name)
end

local scratchpad = "kazeni-terminal"
local scratch_workspace = "special:" .. scratchpad
local scratch_app = "kazeni-drop-down-terminal"

hl.window_rule({
    match = { initial_class = "^" .. scratch_app .. "$" },
    workspace = scratch_workspace,
    float = true,
    size = "monitor_w*0.8 monitor_h*0.45",
    move = "monitor_w*0.1 48",
})
-- New windows normally join the visible special workspace. Keep other apps on the
-- monitor's active regular workspace (m+0) when the terminal is open.
hl.window_rule({
    match = { workspace = scratch_workspace, initial_class = "negative:^" .. scratch_app .. "$" },
    workspace = "m+0 silent",
})

-- Window rules only place the first window. A hidden terminal can outgrow its
-- monitor after a scale or output change. Keep the user's placement if it fits.
local function fit_drop_down(window, height)
    local monitor = window.monitor
    if not monitor or not window.floating or not window.workspace.active then
        return
    end
    local mode, origin = monitor.mode, monitor.position
    local at, size = window.at, window.size
    local x, y = at.x - origin.x, at.y - origin.y
    if x >= 0 and y >= 0 and x + size.x <= mode.width and y + size.y <= mode.height then
        return
    end
    hl.dispatch(hl.dsp.window.resize({
        window = window, x = math.floor(mode.width * 0.8), y = math.floor(mode.height * height),
    }))
    hl.dispatch(hl.dsp.window.move({
        window = window, x = origin.x + math.floor(mode.width * 0.1), y = origin.y + 48,
    }))
end

local function toggle_terminal()
    for _, window in ipairs(hl.get_windows()) do
        if window.initial_class == scratch_app then
            if not window.workspace or window.workspace.addressable_name ~= scratch_workspace then
                local moved = hl.dispatch(hl.dsp.window.move({
                    window = window, workspace = scratch_workspace, follow = false,
                }))
                if not moved.ok then
                    return moved
                end
            end
            local result = hl.dispatch(hl.dsp.workspace.toggle_special(scratchpad))
            fit_drop_down(window, 0.45)
            return result
        end
    end
    -- foot maps asynchronously. Hold a lock for its lifetime, even across config reloads.
    -- Close the lock descriptor in foot so commands run by the terminal cannot inherit it.
    hl.exec_cmd([[exec flock --nonblock --close "$XDG_RUNTIME_DIR/kazeni-terminal-$HYPRLAND_INSTANCE_SIGNATURE.lock"]]
        .. " foot --app-id=" .. scratch_app)
end

local agent_console = "kazeni-agent-console"
local console_workspace = "special:" .. agent_console
local console_app = "kazeni-drop-down-agent-console"
local mission_launcher = "/usr/local/bin/kazeni-mission"

local function toggle_agent_console()
    for _, window in ipairs(hl.get_windows()) do
        if window.initial_class == console_app then
            if not window.workspace or window.workspace.addressable_name ~= console_workspace then
                local moved = hl.dispatch(hl.dsp.window.move({
                    window = window, workspace = console_workspace, follow = false,
                }))
                if not moved.ok then
                    return moved
                end
            end
            -- toggle_special moves an open console to the focused output.
            local result = hl.dispatch(hl.dsp.workspace.toggle_special(agent_console))
            fit_drop_down(window, 0.78)
            return result
        end
    end
    hl.exec_cmd([[test -x ]] .. mission_launcher
        .. [[ && exec flock --nonblock --close "$XDG_RUNTIME_DIR/kazeni-agent-console-$HYPRLAND_INSTANCE_SIGNATURE.lock" ]]
        .. mission_launcher .. " --desktop-agent console")
end

bind("SUPER + F1", "Desktop: Keyboard shortcuts", call("shortcuts"))
bind("SUPER + Space", "Desktop: Search and launch", call("launcher"))
bind("SUPER + Tab", "Desktop: All windows and workspaces", call("overview"))
bind("SUPER + Return", "Desktop: Terminal", hl.dsp.exec_cmd(agent_guest and "foot"
    or "python3 /usr/share/kazeni/default_apps.py terminal"))
bind("SUPER + T", "Desktop: Drop-down terminal", toggle_terminal)
bind("SUPER + E", "Desktop: Files", hl.dsp.exec_cmd(agent_guest and "thunar"
    or "python3 /usr/share/kazeni/default_apps.py files"))
bind("SUPER + S", "Desktop: Control centre", call("settings"))
bind("SUPER + N", "Desktop: Notifications", call("notifications"))
if not agent_guest then
    bind("SUPER + SHIFT + A", "Desktop: Drop-down agent console", toggle_agent_console)
    bind("SUPER + SHIFT + V", "Desktop: Clipboard history", call("clipboard"))
    bind("SUPER + SHIFT + N", "Desktop: Scratchpad", call("scratchpad"))

    hl.window_rule({
        match = { initial_class = "^" .. console_app .. "$" },
        workspace = console_workspace,
        float = true,
        size = "monitor_w*0.84 monitor_h*0.78",
        move = "monitor_w*0.08 48",
    })
    hl.window_rule({
        match = { workspace = console_workspace, initial_class = "negative:^" .. console_app .. "$" },
        workspace = "m+0 silent",
    })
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

if not agent_guest then
    hl.window_rule({
        match = { initial_class = "^kazeni-screenshot-review$" },
        float = true,
        center = true,
        size = "monitor_w*0.84 monitor_h*0.84",
    })
    bind("CTRL + Print", "Screenshots: Review before sharing", hl.dsp.exec_cmd("kazeni-screenshot area --review"))
end

if not agent_guest and exists("/etc/kazeni-installed") then
    bind("SUPER + SHIFT + R", "Screenshots: Start or stop recording", hl.dsp.exec_cmd("kazeni-record toggle"))

    hl.window_rule({
        match = { initial_class = "^kazeni-dictate$" },
        float = true,
        size = "540 280",
        pin = true,
        center = true,
        no_initial_focus = true,
    })
    bind("SUPER + SHIFT + D", "Desktop: Start or stop dictation", hl.dsp.exec_cmd("kazeni-dictate toggle"))
    local show_dictation = hl.dsp.exec_cmd("kazeni-dictate")
    bind("SUPER + ALT + D", "Desktop: Insert the reviewed draft", hl.dsp.exec_cmd("kazeni-dictate insert"),
        nil, show_dictation)

    local function held_path()
        local runtime, display = os.getenv("XDG_RUNTIME_DIR"), os.getenv("WAYLAND_DISPLAY")
        if runtime and display and display:match("^wayland%-[0-9]+$") then
            return runtime .. "/kazeni-dictate-" .. display .. ".held"
        end
    end
    local function release_talk()
        local held = held_path()
        if held then
            os.remove(held)
        end
    end
    -- Both edges update the lease inside Hyprland. A short tap can end before the
    -- Python process even starts, and a delayed press cannot inherit a later hold.
    release_talk()
    bind("SUPER + D", "Desktop: Hold to talk", function()
        local held = held_path()
        local file = held and io.open(held, "w")
        if not file then
            return
        end
        local token = ("%08x%08x"):format(os.time(), math.random(0, 0x7fffffff))
        local ok = file:write(token)
        if file:close() and ok then
            hl.exec_cmd("kazeni-dictate hold " .. token)
        end
    end, nil, show_dictation)
    bind("SUPER + D", "Desktop: Release to transcribe", release_talk,
        { release = true, locked = true }, show_dictation)
end

bind("ALT + Tab", "Windows: Next window", hl.dsp.window.cycle_next())
bind("ALT + SHIFT + Tab", "Windows: Previous window", hl.dsp.window.cycle_next({ next = false }))
bind("SUPER + Q", "Windows: Close", hl.dsp.window.close())
bind("ALT + F4", "Windows: Close", hl.dsp.window.close())
bind("SUPER + F", "Windows: Maximise or restore", hl.dsp.window.fullscreen({ mode = "maximized", action = "toggle" }))
bind("SUPER + SHIFT + F", "Windows: Full screen", hl.dsp.window.fullscreen({ mode = "fullscreen", action = "toggle" }))
bind("SUPER + V", "Windows: Float or tile", hl.dsp.window.float({ action = "toggle" }))
local workspace_features = require("/usr/share/kazeni/hypr/workspaces")
workspace_features.install(agent_guest)
bind("SUPER + J", "Windows: Change the split direction", workspace_features.toggle_split)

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

-- Quickshell gives each output its own numbers. Resolve monitor and workspace
-- again in the compositor so a stale click after unplug cannot steal a workspace.
function kazeni_workspace(output, id, move)
    return function()
        local monitor = hl.get_monitor(output)
        local ws = hl.get_workspace(id)
        if not monitor or monitor.id ~= output or (ws and ws.monitor ~= monitor) then
            return
        end
        if move then
            local window = hl.get_active_window()
            if monitor ~= hl.get_active_monitor() or not window or window.monitor ~= monitor
                or not window.workspace or not window.workspace.id then
                return
            end
            return hl.dispatch(hl.dsp.window.move({ window = window, workspace = id }))
        end
        if monitor ~= hl.get_active_monitor() then
            monitor:set_workspace(id)
            return
        end
        return hl.dispatch(hl.dsp.focus({ workspace = id }))
    end
end

-- Keep single-screen shortcuts native even when the shell is restarting.
local function on_multiple(name, native)
    local mapped = call(name)
    return function()
        return hl.dispatch(#hl.get_monitors() > 1 and mapped or native)
    end
end

-- Key codes 10 to 18 are the number row in every keyboard layout.
for workspace = 1, 9 do
    bind("SUPER + code:" .. (9 + workspace), "Workspaces: Go to a workspace",
        on_multiple("goTo" .. workspace, hl.dsp.focus({ workspace = workspace })))
end
for workspace = 1, 9 do
    bind("SUPER + SHIFT + code:" .. (9 + workspace), "Workspaces: Move the window to a workspace",
        on_multiple("moveTo" .. workspace, hl.dsp.window.move({ workspace = workspace })))
end
bind("SUPER + CTRL + right", "Workspaces: Next workspace",
    on_multiple("nextWorkspace", hl.dsp.focus({ workspace = "r+1" })))
bind("SUPER + CTRL + left", "Workspaces: Previous workspace",
    on_multiple("previousWorkspace", hl.dsp.focus({ workspace = "r-1" })))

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
