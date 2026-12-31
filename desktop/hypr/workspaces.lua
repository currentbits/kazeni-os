-- Kazeni workspace preferences on Hyprland 0.57. Numbered IDs are stable
-- across renames. Only managed floating windows carry the restoration tag.
local M = {}
local here = debug.getinfo(1, "S").source:match("^@(.*/)") or "/usr/share/kazeni/hypr/"
local json = require(here .. "json")
local layouts = { dwindle = true, scrolling = true, floating = true }
local float_tag = "kazeni-workspace-floated"

local function valid_id(id)
    return type(id) == "number" and id % 1 == 0 and id >= 1 and id <= 10000
end

local function read_details()
    local base = os.getenv("XDG_STATE_HOME") or ""
    if base:sub(1, 1) ~= "/" then
        local home = os.getenv("HOME")
        if not home or home == "" then return {} end
        base = home .. "/.local/state"
    end
    local file = io.open(base .. "/kazeni/workspaces.json", "r")
    if not file then return {} end
    local value = json.decode(file:read(256 * 1024 + 1))
    file:close()
    return type(value) == "table" and type(value.details) == "table" and value.details or {}
end

local function name_of(value)
    if type(value) == "string" and #value <= 192 and utf8.len(value)
        and not value:find("[%z\1-\31\127]") then
        return value
    end
end

local function set_name(workspace, name)
    if workspace and name and workspace.name ~= name then
        hl.dispatch(hl.dsp.workspace.rename({ workspace = workspace, name = name }))
    end
end

local function set_layout(id, layout)
    hl.workspace_rule({ workspace = tostring(id), layout = layout == "floating" and "dwindle" or layout })
end

local function recover_offscreen(window)
    local monitor = window.monitor
    if not monitor or window.fullscreen ~= 0 then return end
    -- A scrolling column can have a position entirely outside its display.
    -- The float dispatcher normally preserves its centre.
    local at, size, mode, origin = window.at, window.size, monitor.mode, monitor.position
    if at.x + size.x <= origin.x or at.x >= origin.x + mode.width
        or at.y + size.y <= origin.y or at.y >= origin.y + mode.height then
        hl.dispatch(hl.dsp.window.center({ window = window }))
    end
end

local function find_window(address)
    if type(address) ~= "string" or #address > 16 or not address:match("^%x+$") then return end
    local window = hl.get_window("address:0x" .. address)
    if window and window.mapped and not window.hidden and window.workspace and valid_id(window.workspace.id) then
        return window
    end
end

function M.install(guest)
    function kazeni_overview_close(address)
        return function()
            local window = find_window(address)
            if window then
                return hl.dispatch(hl.dsp.window.close({ window = window }))
            end
        end
    end

    function kazeni_overview_swap(address, target)
        return function()
            local a, b = find_window(address), find_window(target)
            if a and b and a.address ~= b.address and a.workspace.id == b.workspace.id
                and a.floating == b.floating and a.fullscreen == 0 and b.fullscreen == 0
                and not a.pinned and not b.pinned then
                return hl.dispatch(hl.dsp.window.swap({ window = a, target = b }))
            end
        end
    end

    if guest then return end

    local details = read_details()
    for key, entry in pairs(details) do
        local id = tonumber(key)
        if valid_id(id) and tostring(id) == key and type(entry) == "table" and layouts[entry.layout] then
            set_layout(id, entry.layout)
        end
    end

    local function preference(id)
        local entry = details[tostring(id)]
        return type(entry) == "table" and entry or {}
    end

    local function reconcile(window)
        if not window.mapped or window.hidden or not window.workspace then return end
        local id = window.workspace.id
        local float = valid_id(id) and preference(id).layout == "floating"
        local tagged = false
        for _, tag in ipairs(window.tags) do
            if tag == float_tag then tagged = true; break end
        end
        if float and not window.floating then
            hl.dispatch(hl.dsp.window.float({ window = window, action = "enable" }))
            if window.floating then
                if not tagged then
                    hl.dispatch(hl.dsp.window.tag({ window = window, tag = "+" .. float_tag }))
                end
                recover_offscreen(window)
            end
        elseif not float and tagged then
            if window.floating and not window.pinned then
                hl.dispatch(hl.dsp.window.float({ window = window, action = "disable" }))
            end
            hl.dispatch(hl.dsp.window.tag({ window = window, tag = "-" .. float_tag }))
        end
    end

    -- The move event comes before Hyprland has transferred the layout target.
    -- Read current workspace and floating state after the native operation finishes.
    local queued = {}
    local function schedule(window)
        local address = window and window.address
        if not address or queued[address] then return end
        queued[address] = true
        hl.timer(function()
            queued[address] = nil
            if window.address then reconcile(window) end
        end, { timeout = 1, type = "oneshot" })
    end

    hl.on("workspace.created", function(workspace)
        if valid_id(workspace.id) then
            set_name(workspace, name_of(preference(workspace.id).name))
        end
    end)
    hl.on("config.reloaded", function()
        for _, workspace in ipairs(hl.get_workspaces()) do
            if valid_id(workspace.id) then
                set_name(workspace, name_of(preference(workspace.id).name))
            end
        end
        for _, window in ipairs(hl.get_windows()) do schedule(window) end
    end)
    hl.on("window.open", schedule)
    hl.on("window.active", schedule)
    hl.on("window.move_to_workspace", schedule)
    hl.on("window.update_state", function(window, change)
        if change.float == false and window and window.workspace and preference(window.workspace.id).layout == "floating" then
            schedule(window)
        end
    end)

    function kazeni_workspace_preferences(id)
        return function()
            if not valid_id(id) then return end
            local old = preference(id)
            details[tostring(id)] = read_details()[tostring(id)]
            local entry = preference(id)
            local workspace = hl.get_workspace(id)
            if old.name ~= entry.name then
                set_name(workspace, name_of(entry.name) or tostring(id))
            end
            if old.layout ~= entry.layout and layouts[entry.layout] then
                set_layout(id, entry.layout)
                if workspace then
                    for _, window in ipairs(hl.get_workspace_windows(workspace)) do schedule(window) end
                end
            end
        end
    end
end

function M.toggle_split()
    local window = hl.get_active_window()
    local monitor = hl.get_active_monitor()
    local workspace = monitor and (monitor.active_special_workspace or monitor.active_workspace)
    if workspace and workspace.tiled_layout == "dwindle" and window and not window.floating then
        return hl.dispatch(hl.dsp.layout("togglesplit"))
    end
end

return M
