# Quickshell performance

The shell checks agent status once per second and watches for file changes. The periodic fallback still finds a session that starts after the shell and catches missed atomic replacements. The pause flag has the same one-second fallback during a running or paused session. The shell also reads it when a session becomes active and after a pause or resume request.

On an idle desktop with no live agent, this reduces the periodic agent file reloads from two to one per second. The agent command palette also skips both normal-launcher capability probes and the installed-application catalogue and icon lookups. The normal launcher still discovers installed applications and checks which setup and settings actions are available when it opens.

## Check on a running desktop

1. Close all panels and find the shell PID with `qs list`. On a development desktop with `strace` installed and permission to trace the shell, count reads for 15 seconds. Use `-f` to include Quickshell's file-loading threads.

   ```sh
   timeout 15s strace -f -qq -e trace=openat -p PID 2>&1 |
       awk '/kazeni-agent[.]json/ { status++ } /kazeni-pause/ { pause++ }
            END { print "Status:", status+0, "Pause:", pause+0 }'
   ```

   On a shell without a live agent, expect roughly 15 attempts to open the status file and zero periodic pause-file opens. Repeat on the previous build with the same setup to compare, where both paths were read each second. Exclude shell startup, which preloads both files.
2. In a disposable task desktop, start an agent after the shell is running. Check that the bar and Kitsu update with the panels closed. Pause and resume from Kitsu or the agent palette, then let the agent finish. Check that the bar and panel reflect the final state.
3. On the owner desktop, compare `strace -f -qq -e trace=execve -p PID` while opening **Super+A** and **Super+Space** individually. The agent palette should read the command catalogue without launching the two probes for `kazeni-setup` and `kazeni-settings`. The app launcher should still show the installed applications and the applicable system actions.
4. Close the panels and run `notify-send "Quickshell smoke test"`. Verify that the banner and unread count appear and that the notification is available in the notification centre.

## Mission Control

Mission Control stops requesting guest screenshots while a different session tab or modal window is open. The supervisor lets its short-lived capture demand expire. Reopening the desktop tab renews demand on refresh.

The history view reuses closed status records while their file identity, size and timestamps match. It still checks active supervisors on each refresh and drops removed records. In a local development test of 500 synthetic closed task records, the median of eight status-list passes was 115 ms without the cache and 67 ms with a warm cache. This measures the status reader only. Actual desktop latency also depends on storage, guest load and rendering.
