-- Applies the choices from System settings: ${XDG_CONFIG_HOME:-~/.config}/kazeni/settings.json.
--
-- hyprland.lua calls this after Kazeni's own settings and before the user's own hyprland.lua, which
-- keeps the last word. The rules are the same as in desktop/user_settings.py. A part that is wrong is
-- skipped and the rest still works, with one notice. A file that cannot be read changes nothing. The
-- file is never written here.
local here = debug.getinfo(1, "S").source:match("^@(.*/)") or "/usr/share/kazeni/hypr/"
local json = require(here .. "json")
local ids = require(here .. "shortcuts")

local CAPS_LOCK = { caps = "", ctrl = "ctrl:nocaps", escape = "caps:escape", compose = "compose:caps", off = "caps:none" }
local CAPS_NAMES = "caps, ctrl, escape, compose, off"
local POSITIONS = { auto = true, ["auto-right"] = true, ["auto-left"] = true, ["auto-up"] = true, ["auto-down"] = true }
local MODIFIERS = { "SUPER", "CTRL", "ALT", "SHIFT" }
local LAUNCHER = "launcher"
local MAX_DISPLAYS, MAX_COMMANDS, MAX_ARGUMENTS = 16, 50, 64
local RECORD = "kazeni-record"

-- Key names as Hyprland knows them. FREE keys may stand alone, the others need SUPER, CTRL or ALT.
local KEYS, FREE, CONSOLE = {}, {}, {}
for _, name in ipairs({ "Return", "Space", "Tab", "BackSpace", "Escape", "Delete", "Insert", "Home", "End", "Prior", "Next" }) do
    KEYS[name:lower()] = name
end
for _, name in ipairs({ "Print", "Pause" }) do
    KEYS[name:lower()], FREE[name] = name, true
end
for number = 1, 24 do
    KEYS["f" .. number], FREE["F" .. number], CONSOLE["F" .. number] = "F" .. number, true, number <= 12
end
for code = string.byte("A"), string.byte("Z") do
    KEYS[string.char(code):lower()] = string.char(code)
end

local function is_array(value)
    return type(value) == "table" and getmetatable(value) == json.array
end

local function is_object(value)
    return type(value) == "table" and value ~= json.null and getmetatable(value) == nil
end

local function is_number(value)
    return type(value) == "number" and value == value and value ~= math.huge and value ~= -math.huge
end

local function is_int(value)
    return math.type(value) == "integer"
end

local function text(value, longest)
    if type(value) ~= "string" or value == "" then
        return false
    end
    local length = utf8.len(value)
    return length ~= nil and length <= longest and not value:find("[%z\1-\31\127]")
end

local function trim(value)
    return value:match("^%s*(.-)%s*$")
end

-- The canonical form of a key combination, such as "SUPER + SHIFT + E", or nil and the reason.
local function keys(value)
    if type(value) ~= "string" or #value > 80 then
        return nil, "Keys must be text such as SUPER + E."
    end
    local parts = {}
    for part in (value .. "+"):gmatch("(.-)%+") do
        parts[#parts + 1] = trim(part)
    end
    local key = table.remove(parts)
    local held = {}
    for _, mod in ipairs(parts) do
        mod = mod:upper()
        local known = false
        for _, name in ipairs(MODIFIERS) do
            known = known or name == mod
        end
        if not known or held[mod] then
            return nil, ("%q: use SUPER, CTRL and ALT and SHIFT, each once, then one key."):format(value)
        end
        held[mod] = true
    end
    local name = KEYS[key:lower()]
    if not name then
        return nil, ("%q: this key cannot be used."):format(value)
    end
    if not FREE[name] and not (held.SUPER or held.CTRL or held.ALT) then
        return nil, ("%q: this key needs SUPER, CTRL or ALT."):format(value)
    end
    if held.CTRL and held.ALT and CONSOLE[name] then
        return nil, ("%q: CTRL + ALT + F1 to F12 switch to a text console."):format(value)
    end
    local result = {}
    for _, mod in ipairs(MODIFIERS) do
        if held[mod] then
            result[#result + 1] = mod
        end
    end
    result[#result + 1] = name
    return table.concat(result, " + ")
end

local function mode_ok(mode)
    if mode == "preferred" then
        return true
    end
    if type(mode) ~= "string" then
        return false
    end
    local width, height, rate = mode:match("^(%d+)x(%d+)(.*)$")
    if not width or #width < 2 or #width > 5 or #height < 2 or #height > 5 then
        return false
    end
    if rate == "" then
        return true
    end
    local whole, fraction = rate:match("^@(%d+)(.*)$")
    if not whole or #whole > 3 then
        return false
    end
    if fraction == "" then
        return true
    end
    local digits = fraction:match("^%.(%d+)$")
    return digits ~= nil and #digits <= 3
end

local function display_problem(item)
    if not is_object(item) then
        return "must be an object."
    end
    -- Only a missing value counts as empty: false is a wrong value, as in Python.
    local description, connector = item.description, item.connector
    if description == nil then
        description = ""
    end
    if connector == nil then
        connector = ""
    end
    if description ~= "" and not (text(description, 200) and not description:find(",")) then
        return "description must be text of up to 200 characters without commas."
    end
    if connector ~= "" and not (type(connector) == "string" and #connector <= 40 and not connector:find("[^%w_.%-]")) then
        return "connector must be a name such as DP-1."
    end
    if description == "" and connector == "" then
        return "needs a description or a connector."
    end
    if not mode_ok(item.mode == nil and "preferred" or item.mode) then
        return "mode must be preferred or a mode such as 1920x1080@60."
    end
    if item.scale ~= nil and not (is_number(item.scale) and item.scale >= 0.5 and item.scale <= 4) then
        return "scale must be a number from 0.5 to 4."
    end
    if item.position ~= nil and not POSITIONS[item.position] then
        return "position must be one of auto, auto-right, auto-left, auto-up, auto-down."
    end
end

local function command(item)
    if not is_object(item) then
        return nil, "must be an object."
    end
    if not text(item.name, 40) then
        return nil, "name must be text of up to 40 characters."
    end
    local combination, problem = keys(item.keys)
    if not combination then
        return nil, problem
    end
    if (item.app == nil) == (item.command == nil) then
        return nil, "needs either app or command."
    end
    if item.app ~= nil then
        local stem = type(item.app) == "string" and item.app:match("^([%w_][%w_.%-]*)%.desktop$")
        if not stem or #stem > 201 then
            return nil, "app must be the name of a .desktop file."
        end
        return { name = item.name, keys = combination, app = item.app }
    end
    local argv = item.command
    local fine = is_array(argv) and #argv > 0 and #argv <= MAX_ARGUMENTS
    for _, part in ipairs(fine and argv or {}) do
        fine = fine and text(part, 4096)
    end
    if not fine then
        return nil, ("command must be a list of 1 to %d words without control characters."):format(MAX_ARGUMENTS)
    end
    return { name = item.name, keys = combination, command = argv }
end

local function sorted_keys(map)
    local list = {}
    for key in pairs(map) do
        list[#list + 1] = key
    end
    table.sort(list)
    return list
end

-- The valid values and the problems, by the rules of user_settings.check.
local function check(data)
    local problems, clean = {}, {}
    local function bad(where, reason)
        problems[#problems + 1] = where .. ": " .. reason
    end
    if not is_object(data) then
        return {}, { "The file must contain one JSON object." }
    end
    if data.version ~= nil and not (is_int(data.version) and data.version >= 1) then
        bad("version", "must be 1.")
    end

    local function object(name)
        if data[name] == nil then
            return nil
        end
        if not is_object(data[name]) then
            bad(name, "must be an object.")
            return nil
        end
        return data[name]
    end

    local function list(name)
        if data[name] == nil then
            return nil
        end
        if not is_array(data[name]) then
            bad(name, "must be a list.")
            return nil
        end
        return data[name]
    end

    local function boolean(section, target, key, value)
        if type(value) == "boolean" then
            target[key] = value
        else
            bad(section .. "." .. key, "must be true or false.")
        end
    end

    local keyboard = object("keyboard")
    if keyboard then
        clean.keyboard = {}
        -- In a fixed order, so that the notice lists its problems in the same order on every reload.
        for _, key in ipairs(sorted_keys(keyboard)) do
            local value = keyboard[key]
            if key == "repeat_rate" or key == "repeat_delay" then
                local low, high = key == "repeat_rate" and 1 or 100, key == "repeat_rate" and 100 or 2000
                if is_int(value) and value >= low and value <= high then
                    clean.keyboard[key] = value
                else
                    bad("keyboard." .. key, ("must be a whole number from %d to %d."):format(low, high))
                end
            elseif key == "numlock" then
                boolean("keyboard", clean.keyboard, key, value)
            elseif key == "caps_lock" then
                if type(value) == "string" and CAPS_LOCK[value] then
                    clean.keyboard[key] = value
                else
                    bad("keyboard.caps_lock", "must be one of " .. CAPS_NAMES .. ".")
                end
            end
        end
    end

    local pointer = object("pointer")
    if pointer then
        clean.pointer = {}
        for _, key in ipairs(sorted_keys(pointer)) do
            local value = pointer[key]
            if key == "speed" then
                if is_number(value) and value >= -1 and value <= 1 then
                    clean.pointer.speed = value
                else
                    bad("pointer.speed", "must be a number from -1 to 1.")
                end
            elseif key == "acceleration" or key == "left_handed" or key == "natural_scroll" then
                boolean("pointer", clean.pointer, key, value)
            elseif key == "touchpad" then
                if not is_object(value) then
                    bad("pointer.touchpad", "must be an object.")
                else
                    local pad = {}
                    for _, sub in ipairs(sorted_keys(value)) do
                        local entry = value[sub]
                        if sub == "tap_to_click" or sub == "natural_scroll" then
                            boolean("pointer.touchpad", pad, sub, entry)
                        elseif sub == "scroll_speed" then
                            if is_number(entry) and entry >= 0.1 and entry <= 5 then
                                pad.scroll_speed = entry
                            else
                                bad("pointer.touchpad.scroll_speed", "must be a number from 0.1 to 5.")
                            end
                        end
                    end
                    clean.pointer.touchpad = pad
                end
            end
        end
    end

    local updates = object("updates")
    if updates then
        clean.updates = {}
        if updates.check ~= nil then
            boolean("updates", clean.updates, "check", updates.check)
        end
    end

    local displays = list("displays")
    if displays then
        clean.displays = {}
        for index, item in ipairs(displays) do
            if index > MAX_DISPLAYS then
                bad("displays", ("only the first %d are used."):format(MAX_DISPLAYS))
                break
            end
            local problem = display_problem(item)
            if problem then
                bad("displays." .. index, problem)
            else
                clean.displays[#clean.displays + 1] = { description = item.description, connector = item.connector,
                    mode = item.mode, scale = item.scale, position = item.position }
            end
        end
    end

    local shortcuts = object("shortcuts")
    clean.shortcuts = {}
    if shortcuts then
        for _, id in ipairs(sorted_keys(shortcuts)) do
            local value = shortcuts[id]
            if not ids[id] then
                bad("shortcuts." .. id, "Kazeni has no shortcut with this name.")
            elseif value == "" then
                if id == LAUNCHER then
                    bad("shortcuts." .. id, "this shortcut opens the search. It can be changed but not turned off.")
                else
                    clean.shortcuts[id] = ""
                end
            else
                local combination, problem = keys(value)
                if combination then
                    clean.shortcuts[id] = combination
                else
                    bad("shortcuts." .. id, problem)
                end
            end
        end
    end

    local commands = list("commands")
    clean.commands = {}
    if commands then
        for index, item in ipairs(commands) do
            if index > MAX_COMMANDS then
                bad("commands", ("only the first %d are used."):format(MAX_COMMANDS))
                break
            end
            local entry, problem = command(item)
            if entry then
                clean.commands[#clean.commands + 1] = entry
            else
                bad("commands." .. index, problem)
            end
        end
    end

    -- Two things on the same keys would both run. The search keeps its keys, and the first one wins.
    local launcher = clean.shortcuts[LAUNCHER] or ids[LAUNCHER]
    local taken = {}
    for _, id in ipairs(sorted_keys(clean.shortcuts)) do
        local combination = clean.shortcuts[id]
        if combination ~= "" then
            if combination == launcher and id ~= LAUNCHER then
                bad("shortcuts." .. id, combination .. " opens the search.")
                clean.shortcuts[id] = nil
            elseif taken[combination] then
                bad("shortcuts." .. id, combination .. " is already used by " .. taken[combination] .. ".")
                clean.shortcuts[id] = nil
            else
                taken[combination] = id
            end
        end
    end
    local accepted = {}
    for index, entry in ipairs(clean.commands) do
        if entry.keys == launcher then
            bad("commands." .. index, entry.keys .. " opens the search.")
        elseif taken[entry.keys] then
            bad("commands." .. index, entry.keys .. " is already used by " .. taken[entry.keys] .. ".")
        else
            taken[entry.keys] = entry.name
            accepted[#accepted + 1] = entry
        end
    end
    clean.commands = accepted
    return clean, problems
end

local function quote(word)
    return "'" .. word:gsub("'", "'\\''") .. "'"
end

local function apply_input(clean)
    local input = {}
    local keyboard = clean.keyboard or {}
    input.repeat_rate = keyboard.repeat_rate
    input.repeat_delay = keyboard.repeat_delay
    input.numlock_by_default = keyboard.numlock
    if keyboard.caps_lock and keyboard.caps_lock ~= "caps" then
        -- The layout and its options come from Keyboard & region. Only the Caps Lock part is replaced.
        local current = hl.get_config("input.kb_options")
        local options = {}
        for option in (type(current) == "string" and current or ""):gmatch("[^,]+") do
            if not (option:match("^caps:") or option == "ctrl:nocaps" or option == "ctrl:swapcaps"
                    or option == "compose:caps") then
                options[#options + 1] = option
            end
        end
        options[#options + 1] = CAPS_LOCK[keyboard.caps_lock]
        input.kb_options = table.concat(options, ",")
    end
    local pointer = clean.pointer or {}
    input.sensitivity = pointer.speed
    if pointer.acceleration == false then
        input.accel_profile = "flat"
    end
    input.left_handed = pointer.left_handed
    input.natural_scroll = pointer.natural_scroll
    local pad = pointer.touchpad or {}
    input.touchpad = {
        tap_to_click = pad.tap_to_click,
        natural_scroll = pad.natural_scroll,
        scroll_factor = pad.scroll_speed,
    }
    hl.config({ input = input })
end

-- Displays. The rules are the same as in user_settings.same_text, display_entry, offered_mode and
-- usable_scale. Kazeni never hands Hyprland a mode that the monitor does not list: Hyprland would try
-- it as a custom mode, and that can leave the screen black.
local SMALLEST_WIDTH, SMALLEST_HEIGHT = 640, 360

local function same_text(value)
    if type(value) ~= "string" then
        return ""
    end
    return (value:gsub(",", ""):gsub("%s+", " "):gsub("^ ", ""):gsub(" $", ""))
end

-- The saved entry for a monitor: by description, or by connector when the monitor has none. An entry
-- whose description and connector both match comes first, so that one of two monitors alike never
-- takes the entry of the other. Two connected monitors alike are told apart by their connectors.
-- The last entry wins.
local function display_entry(displays, description, connector, twins)
    local found, exact
    for _, entry in ipairs(displays) do
        local saved = same_text(entry.description)
        if saved ~= "" then
            if saved == description and entry.connector == connector then
                exact = entry
            elseif saved == description and not (twins and (entry.connector or "") ~= "") then
                found = entry
            end
        elseif entry.connector == connector then
            found = entry
        end
    end
    return exact or found
end

-- The mode of the monitor's list that a saved mode names, or nil. A mode without a rate means 60 Hz,
-- as in Hyprland, and Hyprland takes a listed mode only within 1 Hz.
local function offered_mode(monitor, mode)
    local modes = monitor.available_modes or {}
    if mode == nil or mode == "preferred" then
        for _, offered in ipairs(modes) do
            if offered.preferred then
                return offered
            end
        end
        return modes[1]
    end
    local width, height, rate = mode:match("^(%d+)x(%d+)@?([%d.]*)$")
    width, height, rate = tonumber(width), tonumber(height), tonumber(rate) or 60
    for _, offered in ipairs(modes) do
        if offered.width == width and offered.height == height and math.abs(offered.refresh_rate - rate) < 1 then
            return offered
        end
    end
end

local function usable_scale(width, height, scale)
    return width / scale >= SMALLEST_WIDTH and height / scale >= SMALLEST_HEIGHT
end

local function display_rule(entry, monitor)
    local saved = entry and entry.mode or "preferred"
    local offered = saved ~= "preferred" and offered_mode(monitor, saved)
    local size = offered or offered_mode(monitor, "preferred") or { width = monitor.width, height = monitor.height }
    local scale = entry and entry.scale
    if scale and not usable_scale(size.width or 0, size.height or 0, scale) then
        scale = nil
    end
    -- A mode without a rate gets the rate of the listed mode. Hyprland would keep the old rate of the port.
    local mode = offered and saved or "preferred"
    if offered and not saved:find("@", 1, true) then
        mode = saved .. "@" .. ("%g"):format(offered.refresh_rate)
    end
    return {
        output = monitor.name,
        mode = mode,
        position = entry and entry.position or "auto",
        scale = scale and ("%g"):format(scale) or "auto",
    }
end

-- Rules by connector, for the monitors that are connected now, decided again whenever one comes or
-- goes. A port that loses its monitor gets a neutral rule, so that the next monitor there is never
-- handed the mode of the one before.
local given = {}

-- The rules of the user's own hyprland.lua, and those set while the desktop runs, for example by a lid
-- switch through hyprctl eval, have the last word. Kazeni sets no rule for a monitor that one of them
-- fits, so that the user's rule decides alone. A reload forgets them, as it forgets the rules.
local own = {}
local set_monitor

local function own_monitor(rule)
    if type(rule) == "table" and type(rule.output) == "string" and rule.output ~= "" then
        own[rule.output] = true
        -- A mode without a rate means 60 Hz in a new rule. After a rule of Kazeni for that port,
        -- Hyprland would keep Kazeni's rate.
        if type(rule.mode) == "string" and rule.mode:match("^%d+x%d+$") then
            local copy = {}
            for key, value in pairs(rule) do
                copy[key] = value
            end
            copy.mode = rule.mode .. "@60"
            rule = copy
        end
    end
    return set_monitor(rule)
end

-- Whether one of the user's rules fits a monitor: by connector, or by "desc:" and the start of its
-- description, as Hyprland matches them.
local function owned(monitor)
    if own[monitor.name] then
        return true
    end
    local description = type(monitor.description) == "string" and monitor.description or ""
    for output in pairs(own) do
        if output:sub(1, 5) == "desc:" and description:sub(1, #output - 5) == output:sub(6) then
            return true
        end
    end
    return false
end

local function arrange_displays(displays, gone)
    local monitors = {}
    for _, monitor in ipairs(hl.get_monitors and hl.get_monitors() or {}) do
        if monitor.name ~= gone.name then
            monitors[#monitors + 1] = monitor
        end
    end
    local counts = {}
    for _, monitor in ipairs(monitors) do
        local description = same_text(monitor.description)
        counts[description] = (counts[description] or 0) + 1
    end
    for _, monitor in ipairs(monitors) do
        local description = same_text(monitor.description)
        local entry = display_entry(displays, description, monitor.name, (counts[description] or 0) > 1)
        if (entry or given[monitor.name]) and not owned(monitor) then
            local rule = display_rule(entry, monitor)
            local key = table.concat({ rule.mode, rule.position, rule.scale }, "|")
            if given[monitor.name] ~= key then
                given[monitor.name] = key
                set_monitor(rule)
            end
        end
    end
    if gone.name and given[gone.name] then
        given[gone.name] = nil
        -- A monitor that the user turned off keeps the user's rule alone.
        if not owned(gone) then
            set_monitor({ output = gone.name, mode = "preferred", position = "auto", scale = "auto" })
        end
    end
end

local function apply_displays(clean)
    local displays = clean.displays or {}
    -- A reload clears Hyprland's rules, so every rule is new again. The global keeps Hyprland's own
    -- function, also if the Lua state outlives a reload.
    given, own = {}, {}
    set_monitor = kazeni_hyprland_monitor or hl.monitor
    kazeni_hyprland_monitor = set_monitor
    arrange_displays(displays, {})
    -- From here on, every rule of somebody else is the user's own: the file that follows, and hyprctl eval.
    hl.monitor = own_monitor
    -- System settings tries a monitor's settings with this, so that the rule does not count as the user's.
    kazeni_display = function(rule)
        for _, monitor in ipairs(hl.get_monitors and hl.get_monitors() or {}) do
            if monitor.name == rule.output and owned(monitor) then
                error("Your own hyprland.lua sets this monitor, and its rule wins. Change the monitor there.", 0)
            end
        end
        return set_monitor(rule)
    end
    hl.on("monitor.added", function()
        arrange_displays(displays, {})
    end)
    hl.on("monitor.removed", function(monitor)
        arrange_displays(displays, monitor or {})
    end)
end

local function apply_shortcuts(clean, bind, bound)
    -- Look up every default first: binding new keys below changes `bound`.
    local entries = {}
    for id, combination in pairs(ids) do
        entries[id] = bound[combination]
    end
    for _, id in ipairs(sorted_keys(clean.shortcuts)) do
        local entry, combination = entries[id], clean.shortcuts[id]
        if entry then
            entry.object:remove()
            if combination ~= "" then
                hl.unbind(combination)
                bind(combination, entry.description, entry.dispatcher, entry.options)
            end
        end
    end
    for _, entry in ipairs(clean.commands) do
        local line
        if entry.app then
            -- As the startup apps: also an app that runs in a terminal, such as htop.
            line = "kazeni-autostart --app " .. quote(entry.app)
        else
            local words = {}
            for index, word in ipairs(entry.command) do
                words[index] = quote(word)
            end
            line = table.concat(words, " ")
        end
        hl.unbind(entry.keys)
        bind(entry.keys, "Your shortcuts: " .. entry.name, hl.dsp.exec_cmd(line))
    end
end

-- System settings records new keys while Hyprland lets every key through to its window. An empty
-- submap does that. It always ends by itself, also when the window closes or crashes.
local generation = 0
function kazeni_record(on)
    generation = generation + 1
    local mine = generation
    hl.dispatch(hl.dsp.submap(on and RECORD or "reset"))
    if on then
        hl.timer(function()
            if generation == mine and hl.get_current_submap() == RECORD then
                hl.dispatch(hl.dsp.submap("reset"))
            end
        end, { timeout = 10000, type = "oneshot" })
    end
end

-- Every notice of this file starts with this, so that a reload can find the one it showed before.
local NOTICE = "Kazeni "

local function notice(text)
    print("kazeni: " .. text)
    -- Each change in System settings reloads Hyprland. Keep a notice that says the same, and take
    -- away an older one, so that notices do not pile up.
    local ok, shown = pcall(hl.notification.get)
    for _, old in ipairs(ok and type(shown) == "table" and shown or {}) do
        local read, current = pcall(function() return old:get_text() end)
        if read and current == text then
            return
        elseif read and type(current) == "string" and current:sub(1, #NOTICE) == NOTICE then
            pcall(function() old:dismiss() end)
        end
    end
    hl.notification.create({ text = text, timeout = 20000, icon = "warning" })
end

local function home_file()
    local home = os.getenv("HOME")
    local base = os.getenv("XDG_CONFIG_HOME")
    if not (base and base:sub(1, 1) == "/") then
        if not home then
            return nil
        end
        base = home .. "/.config"
    end
    return base .. "/kazeni/settings.json"
end

-- The settings in the text of the file, or nil and the reason, by the rules of user_settings.load.
-- An empty file, or one with only spaces and line ends, holds no settings.
local function load(text)
    if text:find("^[ \t\n\r]*$") then
        return {}
    end
    local data, problem = json.decode(text)
    if data == nil then
        return nil, problem
    end
    if not is_object(data) then
        return nil, "The file must contain one JSON object."
    end
    return data
end

local function apply(bind, bound)
    -- A submap needs a binding to exist. This one does nothing and is hard to press by mistake.
    hl.define_submap(RECORD, function()
        hl.bind("SUPER + CTRL + ALT + SHIFT + F24", hl.dsp.no_op())
    end)
    -- A reload during a recording ends it: the timer that would end it is gone.
    if hl.get_current_submap and hl.get_current_submap() == RECORD then
        pcall(hl.dispatch, hl.dsp.submap("reset"))
    end
    hl.on("hyprland.start", function()
        hl.exec_cmd("kazeni-autostart 2>&1 | systemd-cat -t kazeni-autostart")
    end)

    local path = home_file()
    local file = path and io.open(path)
    if not file then
        -- Without settings the user's own monitor rules still keep the last word over System settings.
        apply_displays({})
        return
    end
    local text = file:read("a")
    file:close()
    local data, problem = load(text or "")
    if data == nil then
        notice("Kazeni cannot read your settings file, so it uses its defaults. Open System settings to "
            .. "repair it.\n" .. tostring(problem))
        apply_displays({})
        return
    end
    local clean, problems = check(data)
    for _, part in ipairs({ { "input", apply_input }, { "displays", apply_displays } }) do
        local name, fine, failure = part[1], pcall(part[2], clean)
        if not fine then
            problems[#problems + 1] = name .. ": " .. tostring(failure)
        end
    end
    local fine, failure = pcall(apply_shortcuts, clean, bind, bound)
    if not fine then
        problems[#problems + 1] = "shortcuts: " .. tostring(failure)
    end
    if #problems > 0 then
        local shown = { table.unpack(problems, 1, 3) }
        if #problems > 3 then
            shown[#shown + 1] = ("and %d more."):format(#problems - 3)
        end
        notice("Kazeni skipped part of your settings. The rest works. Open System settings or check "
            .. path .. ".\n" .. table.concat(shown, "\n"))
    end
end

return {
    check = check,
    load = load,
    -- Kazeni's own settings must survive any mistake here.
    apply = function(bind, bound)
        local fine, failure = pcall(apply, bind, bound)
        if not fine then
            notice("Kazeni could not apply your settings: " .. tostring(failure))
        end
    end,
}
