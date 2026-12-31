# Kitsu notifications

Kitsu's card in Mission Control shows completed CI builds and offline package requests for the open repository. **View CI** opens the reported run. **View session** opens the session with the existing approval controls. Pending approvals take precedence when several events arrive together.

Kitsu skips CI history when you open a repository. Active package requests are available immediately. **Dismiss** clears the current notice. A dismissed approval can appear again if the request clears and the session asks for that package again. Resolving a request clears its notice automatically.

**Mute** hides Kitsu notices and saves your preference for the next launch. Pending approvals become visible again when you unmute. Kitsu skips CI outcomes observed while muted. Session approval controls and CI history remain available from their usual views.

The card stays inside Mission Control and shows generic event text. Workflow names, logs, package names, repository paths and session titles are kept in their respective views.

## Desktop notification centre

Click the bell in the top bar or press **Super+N** to open recent desktop notifications. The centre groups entries by the app name reported by the sender. The newest groups and entries appear first. Opening the centre marks all entries read. Use **Tab** and **Shift+Tab** to reach notification actions and **Enter** or **Space** to activate them. **Dismiss** removes one entry and **Clear all** empties the centre. Press **Esc** or click outside to close it.

Banners normally show “New notification.” Programs can request a title and buttons with the `x-kazeni-banner` hint. Any app can supply this hint and an app name. Treat both as sender-provided information and use Mission Control to review and resolve agent approvals. Notification actions are available only for live notifications from the current shell generation. Closing or replacing a notification invalidates the old buttons. Expired and closed entries can remain in the centre as plain text. Transient entries disappear when they close.

Turn on **Do not disturb** to hide banners while the bell count and inbox continue to update. Open **Preferences** to mute banners for an individual app, including an app you muted earlier whose inbox entries have been cleared. Set a daily Do not disturb window in local 24-hour time, select **Save hours**, and enable **Daily Do not disturb**. An interval from 22:00 to 07:00 spans midnight. Presentation mode pauses banners while it is active and leaves both Do not disturb settings as they were. Banners suppressed by a setting are not replayed.

The shell keeps its inbox of up to 50 entries in memory. The owner session saves manual and scheduled Do not disturb, muted app names, and pending clock events in `$XDG_STATE_HOME/kazeni/notifications/note.txt`, with `~/.local/state` as the default. The folder and file are private to the account, and the shell does not save inbox contents or notification actions in that file. Guest preferences are session-only.

## Timers and reminders

Click the bar clock to open the calendar. On the owner desktop, choose a date, enter a reminder and its local time in **HH:mm** format, then choose **Add reminder**. Use **Tab** to reach the selected day and the arrow keys to move between dates. Days with a pending reminder are marked with a dot. Open **Clock** from the calendar to start a timer in minutes or cancel a pending timer or reminder. You can have up to 20 pending events.

When an event is due, it arrives under **Clock** in the notification centre. Event titles stay in the centre and pending events list. An overdue event is delivered when the owner desktop starts or wakes, provided it was saved before shutdown. The desktop has to be running to show a banner. Agent guests have the calendar but cannot create or restore clock events.

### Try it in the desktop

Run these commands in a Kazeni terminal.

```sh
notify-send "Download complete" "The file is ready."
notify-send "Plain text" "<b>This is literal markup</b>"
notify-send -t 0 -A inspect=Inspect "Action test" "Select Inspect in the centre."
```

Open the centre and select **Inspect**. The last command prints `inspect`. Enable **Do not disturb**, close the centre and send another notification. Check that the bell count updates silently and that the new entry appears when you reopen the centre. Verify **Dismiss** and **Clear all** remove the corresponding entries. Quickshell serves `org.freedesktop.Notifications` on the desktop session bus.


To exercise the clock, start a one-minute timer, add a reminder for a future date, and reopen the calendar. Verify the countdown and the reminder marker, then cancel the reminder from **Clock**. Restart the owner session with a pending event and check that it is restored. Repeat with scheduled Do not disturb enabled and verify the completed timer appears in the centre without a banner.
