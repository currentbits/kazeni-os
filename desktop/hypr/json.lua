-- A strict JSON reader for the user's settings file. Hyprland's Lua has no JSON of its own.
--
-- decode(text) returns the value, or nil and a message with the line and column. It follows RFC 8259
-- and refuses what the Python side refuses too: a name that appears twice, more than 20 levels,
-- numbers too large for a double and files over 256 KiB. JSON null becomes json.null, so that a
-- missing value and null stay apart. Lists carry json.array as their metatable, so that an empty
-- list and an empty object stay apart.
local json = { null = setmetatable({}, { __tostring = function() return "null" end }), array = {} }

local LIMIT, DEPTH = 256 * 1024, 20
local escapes = { ['"'] = '"', ["\\"] = "\\", ["/"] = "/", b = "\b", f = "\f", n = "\n", r = "\r", t = "\t" }

function json.decode(text)
    if type(text) ~= "string" then
        return nil, "The settings are not text."
    end
    if #text > LIMIT then
        return nil, "The file is larger than 256 KiB."
    end
    if not utf8.len(text) then
        return nil, "The file is not UTF-8 text."
    end
    local position = 1

    local function fail(message)
        local before = text:sub(1, position - 1)
        local _, lines = before:gsub("\n", "")
        local column = position - (before:match(".*\n()") or 1) + 1
        error({ message = ("Line %d, column %d: %s."):format(lines + 1, column, message) }, 0)
    end

    local function space()
        position = text:find("[^ \t\r\n]", position) or #text + 1
    end

    local function codepoint()
        local hex = text:match("^%x%x%x%x", position)
        if not hex then
            fail("\\u needs four hexadecimal digits")
        end
        position = position + 4
        return tonumber(hex, 16)
    end

    local function str()
        position = position + 1 -- the opening quote
        local parts = {}
        while true do
            -- JSON allows DEL (127) in a text, only 0 to 31 are control characters.
            local stop = text:find('["\\%z\1-\31]', position)
            if not stop then
                fail("A text has no closing quote")
            end
            parts[#parts + 1] = text:sub(position, stop - 1)
            local char = text:sub(stop, stop)
            position = stop + 1
            if char == '"' then
                return table.concat(parts)
            elseif char ~= "\\" then
                position = stop
                fail("A text may not contain a control character")
            end
            local kind = text:sub(position, position)
            position = position + 1
            if escapes[kind] then
                parts[#parts + 1] = escapes[kind]
            elseif kind == "u" then
                local code = codepoint()
                if code >= 0xD800 and code <= 0xDBFF then
                    if text:sub(position, position + 1) ~= "\\u" then
                        fail("A surrogate pair is incomplete")
                    end
                    position = position + 2
                    local low = codepoint()
                    if low < 0xDC00 or low > 0xDFFF then
                        fail("A surrogate pair is incomplete")
                    end
                    code = 0x10000 + (code - 0xD800) * 0x400 + (low - 0xDC00)
                elseif code >= 0xDC00 and code <= 0xDFFF then
                    fail("A surrogate pair is incomplete")
                end
                parts[#parts + 1] = utf8.char(code)
            else
                position = position - 1
                fail("Unknown escape \\" .. kind)
            end
        end
    end

    local value

    local function container(depth, closing)
        if depth > DEPTH then
            fail("The settings are nested too deeply")
        end
        local result, count = closing == "]" and setmetatable({}, json.array) or {}, 0
        position = position + 1
        space()
        if text:sub(position, position) == closing then
            position = position + 1
            return result
        end
        while true do
            if closing == "}" then
                if text:sub(position, position) ~= '"' then
                    fail("A name in quotes was expected")
                end
                local name = str()
                if result[name] ~= nil then
                    fail(("The name %q appears twice"):format(name))
                end
                space()
                if text:sub(position, position) ~= ":" then
                    fail("A colon was expected")
                end
                position = position + 1
                result[name] = value(depth + 1)
            else
                count = count + 1
                result[count] = value(depth + 1)
            end
            space()
            local char = text:sub(position, position)
            position = position + 1
            if char == closing then
                return result
            elseif char ~= "," then
                position = position - 1
                fail(("A comma or %s was expected"):format(closing))
            end
            space()
        end
    end

    value = function(depth)
        space()
        local char = text:sub(position, position)
        if char == "{" then
            return container(depth, "}")
        elseif char == "[" then
            return container(depth, "]")
        elseif char == '"' then
            return str()
        end
        for word, result in pairs({ ["true"] = true, ["false"] = false, null = json.null }) do
            if text:sub(position, position + #word - 1) == word then
                position = position + #word
                return result
            end
        end
        local number = text:match("^-?%d+%.?%d*[eE]?[-+]?%d*", position)
        if number and (number:match("^-?0%d") or not number:match("^-?%d+$")
                and not number:match("^-?%d+%.%d+$") and not number:match("^-?%d+%.%d+[eE][-+]?%d+$")
                and not number:match("^-?%d+[eE][-+]?%d+$")) then
            fail("A number is not written correctly")
        end
        if number then
            position = position + #number
            local result = math.tointeger(tonumber(number)) and not number:find("[.eE]") and tonumber(number)
                or tonumber(number) + 0.0
            if result == math.huge or result == -math.huge then
                fail("A number is too large")
            end
            return result
        end
        fail(char == "" and "The file ends too early" or "A value was expected")
    end

    local ok, result = pcall(function()
        local root = value(1)
        space()
        if position <= #text then
            fail("Text follows after the settings")
        end
        return root
    end)
    if ok then
        return result
    end
    if type(result) == "table" then
        return nil, result.message
    end
    return nil, "The file cannot be read: " .. tostring(result)
end

return json
