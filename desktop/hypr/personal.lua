-- Loads the user's own Hyprland file after the Kazeni configuration.
--
-- A Lua error stops only the personal file. A file can also end the session or switch off
-- every screen, so a record with a copy of the text is written before it runs. Only the
-- check after ten seconds removes the record. A session that ends earlier, for any reason,
-- counts as short. After two short sessions in a row the same text is skipped, until the
-- user changes it or selects "Try again".
--
-- Without a screen the file is switched off for a moment. If a screen comes back, the file
-- was the cause and stays off. If not, no monitor is connected: that does not count, and the
-- file is loaded again when one appears.
local home = os.getenv("HOME")
if not home then
    return
end
local function directory(variable, default)
    local value = os.getenv(variable)
    return (value and value:sub(1, 1) == "/" and value or home .. default) .. "/kazeni/"
end
local personal = directory("XDG_CONFIG_HOME", "/.config") .. "hyprland.lua"
local trial = directory("XDG_STATE_HOME", "/.local/state") .. "hyprland-trial"
local session = os.getenv("HYPRLAND_INSTANCE_SIGNATURE") or ""

local function read(path)
    local file = io.open(path)
    local text = file and file:read("a")
    if file then
        file:close()
    end
    return text
end

local source = read(personal)
if not source then
    return
end

-- The record is "COUNT STATE SESSION", then the text of the file. COUNT includes the session
-- that runs now. STATE is "trying", "paused" (off, to see if a screen comes back) or "bad".
local function recall()
    local count, state, owner, text = (read(trial) or ""):match("^(%d) (%a+) ([^\n]*)\n(.*)$")
    if text == source then
        return tonumber(count), state, owner
    end
    return 0, "new", ""
end

-- Returns whether the record is on the disk. A failed write keeps the old record.
local function remember(count, state, owner)
    local file = io.open(trial .. ".new", "w")
    if not file then
        return false
    end
    local written = file:write(count, " ", state, " ", owner, "\n", source)
    return file:close() and written and os.rename(trial .. ".new", trial) or false
end

local function reload()
    hl.dispatch(hl.dsp.reload_config())
end

local function screen()
    for _, monitor in ipairs(hl.get_monitors()) do
        if monitor.name ~= "FALLBACK" then
            return true
        end
    end
    return false
end

function kazeni_try_own_file()
    os.remove(trial)
    reload()
end

-- Kazeni's shell shows the notice. It may still be starting. `reason` is fixed text from this file.
local function skipped(reason)
    hl.timer(function()
        hl.exec_cmd([[
            tries=0
            until answer=$(notify-send --app-name=Kazeni --hint=boolean:x-kazeni-banner:true --expire-time=0 \
                    --action=again="Try again" "Your own Hyprland file is off" "]] .. reason .. [["); do
                tries=$((tries + 1))
                [ "$tries" -lt 30 ] || exit 0
                sleep 1
            done
            [ "$answer" != again ] || hyprctl eval "kazeni_try_own_file()"
        ]])
    end, { timeout = 2000, type = "oneshot" })
end

local count, state, owner = recall()

if state == "paused" and owner == session then
    local waiting = false
    local timer
    timer = hl.timer(function()
        if not screen() then
            if not waiting then
                remember(count - 1, "trying", "")
                waiting = true
            end
        elseif waiting then
            timer:set_enabled(false)
            reload()
        else
            timer:set_enabled(false)
            remember(count, "bad", "")
            skipped("No screen was left ten seconds after loading it. Check ~/.config/kazeni/hyprland.lua, then try again.")
        end
    end, { timeout = 3000, type = "repeat" })
    return
end

if state == "bad" then
    skipped("No screen was left when it was loaded. Check ~/.config/kazeni/hyprland.lua, then try again.")
    return
end
if owner ~= session then
    if count >= 2 then
        skipped("Two sessions in a row ended within ten seconds of loading it. Check ~/.config/kazeni/hyprland.lua, then try again.")
        return
    end
    count = count + 1
end
if not remember(count, "trying", session) then
    skipped("Kazeni could not write its safety record in ~/.local/state/kazeni. Check that folder and the free disk space, then try again.")
    return
end

local chunk, problem = load(source, "@" .. personal, "t")
if chunk then
    local fine
    fine, problem = pcall(chunk)
    problem = not fine and problem
end
if problem then
    print("kazeni: " .. tostring(problem))
    hl.notification.create({
        text = "There is a mistake in your own Hyprland file. The settings of Kazeni still work.\n" .. tostring(problem),
        timeout = 20000,
        icon = "warning",
    })
end

hl.timer(function()
    if screen() then
        os.remove(trial)
    elseif remember(count, "paused", session) then
        reload()
    end
end, { timeout = 10000, type = "oneshot" })
