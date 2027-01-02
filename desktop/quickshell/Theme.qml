pragma Singleton

import QtQuick
import Quickshell
import "desktopProfile.js" as Profile

// Design tokens from docs/design.md and design/index.html.
// The shell chrome stays dark in every theme; the theme picks the
// wallpaper, the dark base tint and the accent (copper, lavender, pale blue).
Singleton {
    id: root

    readonly property var names: ["Wind", "Orbit", "Porcelain"]
    readonly property var palettes: ({
            "Wind": {
                base: "#131a1c",
                accent: "#ffb17a",
                mint: "#92d8bd",
                muted: "#acb8b8",
                text: "#f7f2e7",
                wallpaper: "wind.webp",
                note: "Morning light and evergreen ink"
            },
            "Orbit": {
                base: "#0e1020",
                accent: "#b4a2ff",
                mint: "#8edfff",
                muted: "#aaaec6",
                text: "#f3f5ff",
                wallpaper: "orbit.webp",
                note: "Midnight glass and soft violet"
            },
            "Porcelain": {
                base: "#191d26",
                accent: "#a7c7ff",
                mint: "#b6dfed",
                muted: "#bac3d1",
                text: "#f9fbff",
                wallpaper: "porcelain.webp",
                note: "Pale ceramic and cobalt"
            }
        })

    readonly property string savedName: names.includes(Settings.theme) ? Settings.theme : "Wind"
    readonly property var savedPalette: Host.ownerDesktop && savedName === Settings.theme
        && Profile.validPalette(Settings.palette, palettes[savedName]) ? Settings.palette : null

    readonly property var preview: Host.ownerDesktop ? (Settings.appearancePreview?.desired ?? null) : null
    readonly property string name: preview ? preview.theme : savedName
    readonly property var current: palettes[name]
    readonly property var customPalette: preview ? preview.palette : savedPalette
    readonly property string wallpaperChoice: preview ? preview.wallpaper : (Settings.wallpaper || "Theme")
    readonly property bool showKitsu: preview ? preview.showKitsu : (Settings.showKitsu ?? true)
    readonly property bool reduceMotion: preview ? preview.reduceMotion : Settings.reduceMotion
    readonly property var barItems: preview ? preview.bar : Host.ownerDesktop && Profile.validBar(Settings.bar)
        ? Settings.bar : Profile.defaultBar()

    readonly property color base: customPalette ? customPalette.base : current.base
    readonly property color surface: Qt.rgba(base.r, base.g, base.b, 0.97)
    readonly property color accent: customPalette ? customPalette.accent : current.accent
    readonly property color accentWash: Qt.rgba(accent.r, accent.g, accent.b, 0.14)
    readonly property color accentTint: Qt.rgba(accent.r, accent.g, accent.b, 0.09)
    readonly property color mint: current.mint
    readonly property color muted: current.muted
    readonly property color text: current.text
    readonly property string wallpaper: current.wallpaper

    readonly property color hair: "#1affffff"
    readonly property color edge: "#24ffffff"
    readonly property color divider: "#30ffffff"
    readonly property color lift: "#0bffffff"
    readonly property color hover: "#16ffffff"
    // Agent status tones, shared by every theme.
    readonly property color warn: "#f2cf7e"
    readonly property color danger: "#ff8e86"

    readonly property string font: "Manrope"
    readonly property string mono: "monospace"
    readonly property int barHeight: 34
    readonly property int radius: 8
    readonly property int panelRadius: 14
    readonly property int anim: reduceMotion ? 0 : 160

    function wallpaperOf(n) {
        return (palettes[n] || palettes["Wind"]).wallpaper;
    }
    function noteOf(n) {
        return (palettes[n] || palettes["Wind"]).note;
    }
}
