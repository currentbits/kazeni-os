# Agent status and the drop-down console

Open a Git project in Mission Control. The Kazeni owner desktop follows the most recently opened project in that desktop session. You can close Mission Control and still see the counts while its work continues. To switch projects, use the project picker in Mission Control.

The bar shows five counts on displays with room for them.

| Indicator | What it shows | Where it opens |
| --- | --- | --- |
| Play | Running local project sessions | Command Centre filtered to running sessions |
| Clock | Queued local project sessions | Command Centre filtered to queued sessions |
| Bell | Local package requests, follow-up requests and agent questions | Command Centre approvals |
| Warning | Local sessions with a failed task or agent outcome | Command Centre filtered to failed work |
| Fleet | The number of additional standard Linux VMs the local scheduler estimates can start now | Mission Control worker and capacity view |

The bar shows counts without project names, session titles, prompts or approval details. A dash in the Agents button indicates unavailable status where there is room for text. The counts disappear when a status read fails or stops updating. Clicking an old count after a project switch asks you to open the view again. On narrow displays, use the Agents button to open the project activity view.

Choose a session to read its conversation or select **Watch** to view the read-only capture. **Pause** and **Resume** beside **Watch** control the capture. To manage the VM itself, choose **Open controls** and use the session's existing suspend, resume or cancel controls. Review approvals and failed work in their respective views. Opening a view never confirms an approval, sends a reply or enables guest input.

## Drop-down agent console

Press **Super+Shift+A** on the owner desktop to open the console. It occupies a Hyprland special workspace, like the drop-down terminal. Press the shortcut again to hide it while the agent continues. You can change the shortcut in System Settings.

With the console open, focus another display and press **Super+Shift+A** to bring the same console there. If the console is too large for the new display, Kazeni resizes it. [Presentation mode](daily-use.md#presentation-mode) hides the agent counts on the bars. Close the console before presenting if you want to hide the conversation.

Select a local agent on the left. The conversation follows new messages when you are at the bottom. Scroll up to read earlier messages and return to the bottom to follow new ones. When the conversation accepts a reply, write it and use **Send**. **Open desktop** opens that session in Mission Control, where the normal desktop and review controls are available.

The console remembers the selected agent for each project. When you change projects, the old console closes. Press the shortcut to open the newly selected project's console. The owner desktop indicators and console are unavailable inside disposable agent desktops.
