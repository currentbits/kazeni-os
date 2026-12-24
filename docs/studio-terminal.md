# Studio guest terminal

[Studio](studio.md) · [Coding sessions](coding.md)

Open **Terminal** in Kazeni Studio. Choose **New session…** to review and start a manual coding VM, or select a manual session from the current project. Wait for **Guest ready**.

## Work beside the editor

Press **Ctrl+J** to open the terminal below the editor. Drag the divider to adjust its height. Choose **Full tab** to give the terminal more space. Both views use the same terminal widget, selected guest, command history and shell. Hiding the dock leaves the guest running under its original lease.

While typing in an interactive shell, **Ctrl+J** goes to Bash. Use **Ctrl+Tab** to return to the editor or choose **Hide** to close the panel.

Editor files live on the host. Commands run in the guest’s separate checkout of the selected commit. Saving an editor tab does not copy changes into a running guest.

## Use the interactive shell

Choose **Open interactive shell** to start Bash as the guest's `live` user in that guest's repository checkout. Type directly in the terminal. The shell keeps its current directory, variables and processes between commands. Programs such as `less` can use the keyboard and redraw the screen. Resizing Studio changes the guest terminal size.

Press **Ctrl+C** to interrupt the foreground program. Select text and use **Ctrl+Shift+C** to copy it. Use **Ctrl+Shift+V** to paste into the guest. The screen supports text, terminal colours and a separate screen for full-screen programs. Use the guest desktop for applications that require mouse reporting or more terminal features.

The shell stays open when you switch Studio tabs, select another guest, open **Command runner**, or close Studio. Open the interactive shell again in the same VM to reattach. Studio reads output only while the interactive view is visible. The guest keeps a bounded backlog while the view is away. Press **End shell** or enter `exit` at the Bash prompt to end the shell. The VM's existing lease still applies and stopping the VM ends the shell.

Studio blocks input and stops polling while the guest is paused in Kitsu, suspended or under remote control. If a guest connection drops, choose **Reconnect shell** when the guest is ready. Visible output and scrollback are kept in Studio memory while its window is open. Guest output renders as text and screen updates. Terminal escape strings cannot set the host clipboard, open links or change the host window.

## Run one command

Use **Command runner** to enter a command and press Enter or choose **Run in guest**. Studio displays combined standard output and standard error with the exit code when the command completes. You can switch to another guest while a command runs.

Each command starts a fresh Bash process as the guest's `live` user in that guest's repository checkout. To change directory for a command, include it in the same submission, for example `cd docs && ls`.

Up and Down recall up to 50 submitted commands from the selected session. The runner keeps drafts, history and recent output per session for the lifetime of the open Studio window. A stopped session remains selectable for reading its transcript. An already submitted command can finish after Studio closes.

The guest's existing lease, pause and remote control policies apply. Commands are limited to 16 KiB, run for up to 20 seconds, and return up to 32 KiB of combined output. The runner replaces control characters and keeps a bounded plain-text transcript. Files edited in the VM can be exported through the existing [patch review workflow](coding.md#review-and-cleanup).
