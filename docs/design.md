# Desktop and design system

[Documentation](README.md) · [Security](security.md) · [Installer and recovery](distribution.md)

[View the logo, companion, desktop and installer studies](../design/README.md). These are interactive browser mock-ups with sample data.

## A recognisable Kazeni desktop

Use Hyprland with an original [Quickshell](https://quickshell.org/about/) interface in QML. Aim for a quiet workspace where a person can tell what their agents are doing at a glance. A small activity indicator opens an overview when attention is needed. A folder, window or project remains usable while a task runs.

The proposed mark is a K assembled from two sweeping strokes. Keep it legible in a 16 px tray icon, in one colour and on a boot screen. Reserve the fox for the assistant so the user can distinguish an assistant suggestion from a system message.

## Selectable themes

Give each direction its own wallpaper, surface treatment and accent. Preserve the same layout, shortcuts, meaning of state colours and focus behaviour across themes.

| Theme | Visual direction | Canvas | Surface | Text | Accent |
| --- | --- | --- | --- | --- | --- |
| Wind | Layered mountains, ink textures, soft morning light | `#F5F2EA` | `#FFFDF8` | `#202926` | `#126554` |
| Orbit | Midnight glass, restrained violet light and thin orbital lines | `#10131E` | `#1C2334` | `#F4F6FF` | `#99DFFF` |
| Porcelain | Pale stone, crisp typography and opaque panels | `#F2F4F7` | `#FFFFFF` | `#182030` | `#244AAB` |

Treat these as initial tokens. Define light, dark and high-contrast variants. Generate configurations for the shell, lock screen, notifications, terminal, editor and supported GTK and Qt applications. Preserve user overrides and restore the last working theme on error. Use declarative data for themes. Code-bearing widgets go through extension review.

Use a 4 px spacing grid, 8 px controls radius, 14 px panel radius, 16 px default body text and a monospaced face for commands. Target 44 px touch controls in remote views. Use [WCAG 2.2](https://www.w3.org/TR/WCAG22/) as the reference. Check normal text at 4.5:1 contrast and large text and controls at 3:1. Provide keyboard traversal, visible focus, accessible labels, reduced motion, opaque surfaces and scaling from 100% to 200%. Never communicate a failure by colour alone.

Transitions should normally finish within 120–200 ms. An optional living wallpaper can add lights for active tasks. Stop animation on battery saver, reduced motion, screen lock and fullscreen activity. Hide project names, counts and previews on the lock screen by default.

## Shell direction

Use a slim dark bar across the top. Keep the launcher mark, numbered workspaces and focused application on the left, the clock in the centre and agent activity and system controls on the right. Indicate the active workspace with an underline and a theme accent. The accent also marks the focused window. Use copper for Wind, lavender for Orbit and pale blue for Porcelain.

Leave the bottom edge free. Open the keyboard launcher from the K or a shortcut, filter immediately, select with arrow keys and launch with Enter. Escape dismisses it. Keep the same dark surface and fine borders for the terminal, quick settings and agent overview. Hide Kitsu when windows tile over the desktop. Its controls remain available through the launcher.

## Native desktop in 0.14

Use the [desktop overview](overview.md) to switch windows, [agent commands](commands.md) to open project workflows and [Kitsu](kitsu.md) to inspect a guest agent. The keyboard routes are Super+Tab, Super+A and Super+K respectively. The interaction map below describes future bindings.

## Native desktop in 0.13

The installer and Settings share [native controls](../desktop/kazeni.qss). Their Wind palette uses cream text on charcoal, apricot focus indicators and mint secondary labels. Store and Mission Control use the same palette for their application-specific controls. The shell can switch accents independently. Third-party applications keep their own themes.

Press **Super+N** or select the bell for the [notification centre](notifications.md#desktop-notification-centre). Banners hide message content, except for programs that [ask to show it](notifications.md#desktop-notification-centre), such as the screenshot tool. View live desktops in [Mission Control](mission.md#watch-live-desktops).

The [offline study](../design/README.md) uses browser-friendly shortcuts. The following bindings are proposed for the native shell.

## Interaction map

| Entry | Behaviour |
| --- | --- |
| Top bar | Workspaces, active application, task count, approvals, clock and hardware controls |
| Super + Space | Search apps, files, settings and commands. Switch explicitly to Ask mode before sending text to a model |
| Super + A | Agent overview with task tree, budgets, candidate changes, logs, pending decisions and stop controls |
| Super + D | Temporary computers, live thumbnails on demand, operator handoff and expiry countdown |
| Super + C | CI queue, matrix view, artifacts and inspectable failures |
| Super + P | Project switcher with pinned repositories and restore options |
| Super + S | Control centre for hardware, appearance, privacy, networks and recovery |

Provide menu equivalents and editable bindings. Keep the host frame around remote windows with persistent machine, project and control-owner labels. Mark pending remote actions and require a server acknowledgement before showing success.

## Kitsu

Kitsu is the assistant. Its optional fox companion has a cream muzzle, copper coat and a tail echoing the strokes of the K. Write short, specific prompts that describe the outcome and the affected machine.

| State | Fox behaviour | Text equivalent |
| --- | --- | --- |
| Idle | Curled up, still | Ready |
| Working | Tail moves once, then rests | Testing on Linux, 2 of 4 jobs |
| Approval | Ears lift beside the trusted decision panel | Install Blender on workstation? |
| Blocked | Seated, head tilted | Waiting for a Windows worker |
| Finished | Small stretch | Patch ready for review |

Users can hide the fox, silence notifications or use a static icon without losing any functionality. The fox never covers a dialog, captures focus, enters a guest stream or grants consent. Keep approvals in a separate trusted panel with scope, costs, expiry and consequences. Dismissal leaves the action unapproved.

## Key journeys

**Install.** Choose locale, keyboard and accessibility. Review detected hardware, profile, disk plan, encryption and account. Preview all three visual directions. Review a final summary identifying data loss. After boot, offer a local model, remote pairing, Forgejo and a sample project. All online steps are optional.

**Work.** Ask the assistant to fix an issue. See exactly which project and files will be shared, the selected model, budget and planned workers. Watch a desktop, take input, return control, inspect a diff and retry a failed job. Preserve review history after the guest is gone.

**Manage.** Settings exposes identities, vault, memory inspection, automation history, machines, update channels and recovery. The store separates guest installs from host installs. Show the selected target beside the install button and again when persistence changes.

**On a phone.** Open a notification into the matching task after sign-in. Read the approval or diff before acting. Show a deliberate takeover control and a visible way to release input. Provide emergency stop even when streaming is unavailable.

Test each journey with keyboard only, reduced motion, screen reader and a narrow remote viewport. Review at both laptop and ultrawide resolutions. Include empty, pending, offline, denied and recovery states in every surface.
