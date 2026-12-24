# Agent Studio guest desktop

[Documentation](README.md) · [Studio desktop and CI operations](studio-controls.md) · [Studio operations](studio-api.md)

Open **Agent Studio** and select **Desktop** to follow a local session.

The guest desktop panel shows the selected local coding session and lets the owner take short-lived exclusive input. It uses only the existing local owner’s [Studio operations](studio-controls.md), including `preview`, `desktop_status`, `desktop_take`, `desktop_click`, `desktop_key`, `desktop_type` and `desktop_release`. It adds no operations and leaves the registry and worker grants unchanged.

## Use the panel

1. Select a running local coding session. The state badge shows **Running**, **In use**, **Paused**, **Suspended** or **Unavailable** from `desktop_status`, which the panel reads every 5 seconds while it is visible.
2. Choose **Watch** to request frames. Frames are opt-in for each session and stop when the panel is hidden, minimised or switched to another session. **Stop** clears the frame.
3. Choose **Take control**. The panel reads a fresh status and shows the target session and control limits. Nothing is sent yet. The review expires after 30 seconds.
4. Choose **Confirm takeover** to send `desktop_take` with the reviewed token. If the desktop changed since the review, take control again.
5. Click the frame, or focus it and type. You can also type up to 256 US keyboard characters in **Text to type**, send a chord such as `ctrl+alt+t` or `super+ret` with **Send key**, or use the **Esc**, **Enter**, **Tab** and **Backspace** buttons. A peach border shows when the frame receives input.
6. Choose **Release** when you are finished.

Clicks map through the frame as drawn, at its own aspect ratio. Clicks in the letterbox area are ignored. Keys use the guest vocabulary from `kazeni.inputs`. Keys outside that vocabulary are dropped and never approximated.

## Safety rules

- Input is sent only while this panel holds control and a fresh frame of the same session is shown in a visible panel. A frame older than 10 seconds pauses input without releasing control.
- Control is released after **Release**, **Stop**, a session change, clearing the session, hiding or minimising the panel, and shutdown. The panel also releases control after 55 seconds without input, before the supervisor's 60-second expiry.
- A `desktop_take` result that arrives after any of these is released at once. If the panel was already destroyed, the worker thread releases it.
- Each kind of background call has at most one request in flight and a watchdog. A result that arrives after the session, generation or request changed is ignored. Input is queued in order, up to 32 actions, and consecutive typed characters are combined.
- A lost lease, for example after the supervisor's idle expiry, removes local control and asks you to take control again.
- Read-only connections show the frame but keep **Take control** disabled. Desktop input needs a local owner service with private and write access.

## Integrate the panel

```python
from kazeni import studio_api
from kazeni.agent_studio_desktop import DesktopPanel

service = studio_api.Service(mission, allow_private=True, allow_write=True)
panel = DesktopPanel(parent, service)
panel.set_session(session_id)   # 24 hexadecimal characters, or None to clear
panel.refresh()                 # read status and a frame again
panel.shutdown()                # release and stop, for example when Studio closes
```

Calling `set_session` again with the same ID changes nothing. The panel fits a column about 490 × 500 pixels and needs at most 355 × 380. It has no title of its own. `control_changed(bool)` is emitted when local control starts or ends.

## Run the tests

```sh
python3 -m unittest tests.test_agent_studio_desktop            # skips without PySide6
QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python -m unittest tests.test_agent_studio_desktop
```

The offscreen tests cover opt-in frames, the two-step takeover, aspect-correct clicks, chords and text, stale frames, read-only connections, idle expiry, a lost lease, and release after hiding, minimising, a session change, shutdown and a late take.

## KVM trial

Run `make studio-ops-live-test` on a KVM host with the development image. It watches a running guest, confirms exclusive control, sends Escape and switches to Teams to check that the lease is released. The trial uses the following widgets.

| Object name | Attribute | Purpose |
| --- | --- | --- |
| `desktopWatch` | `watch_button` | Checkable Watch or Stop |
| `desktopTake` | `take_button` | Start the review |
| `desktopConfirmTake` | `confirm_button` | Send `desktop_take` |
| `desktopCancelTake` | `cancel_button` | Close the review |
| `desktopRelease` | `release_button` | Send `desktop_release` |
| `desktopScreen` | `screen` | Frame, clicks and captured keys |
| `desktopTypeEntry`, `desktopTypeSend` | `type_entry`, `type_button` | Text input |
| `desktopKeyEntry`, `desktopKeySend` | `key_entry`, `key_button` | Chord input |
| `desktopQuick` (property `chord`) | `quick_buttons[chord]` | `esc`, `ret`, `tab`, `backspace` |
| `desktopState`, `desktopControl`, `desktopNote` | `state_label`, `control_label`, `note` | Status text |

The panel's dynamic properties `controlled`, `live` and `reviewing` are booleans. `panel.seen()` and `panel.input_ready()` report the input conditions.
