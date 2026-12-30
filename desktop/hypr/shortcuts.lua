-- Kazeni's shortcuts that the user may change, by a name that stays when a description changes.
-- The name is what settings.json uses, and the keys are the defaults in hyprland.lua. System
-- settings reads this file too, one entry per line. Media keys, mouse buttons, the number row and the
-- arrow keys are not in the list: they come in families or are printed on the keys.
return {
    ["shortcuts"] = "SUPER + F1",
    ["launcher"] = "SUPER + Space",
    ["overview"] = "SUPER + Tab",
    ["terminal"] = "SUPER + Return",
    ["drop-down-terminal"] = "SUPER + T",
    ["files"] = "SUPER + E",
    ["control-centre"] = "SUPER + S",
    ["notifications"] = "SUPER + N",
    ["clipboard"] = "SUPER + SHIFT + V",
    ["scratchpad"] = "SUPER + SHIFT + N",
    ["agents"] = "SUPER + A",
    ["agent-console"] = "SUPER + SHIFT + A",
    ["kitsu"] = "SUPER + K",
    ["lock"] = "SUPER + L",
    ["screenshot-area"] = "Print",
    ["screenshot-area-keys"] = "SUPER + SHIFT + S",
    ["screenshot-window"] = "SUPER + Print",
    ["screenshot-window-alt"] = "ALT + Print",
    ["screenshot-screen"] = "SHIFT + Print",
    ["next-window"] = "ALT + Tab",
    ["previous-window"] = "ALT + SHIFT + Tab",
    ["close"] = "SUPER + Q",
    ["close-alt"] = "ALT + F4",
    ["maximise"] = "SUPER + F",
    ["fullscreen"] = "SUPER + SHIFT + F",
    ["float"] = "SUPER + V",
    ["split"] = "SUPER + J",
}
