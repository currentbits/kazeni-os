# Kitsu notifications

Kitsu's card in Mission Control shows completed CI builds and offline package requests for the open repository. **View CI** opens the reported run. **View session** opens the session with the existing approval controls. Pending approvals take precedence when several events arrive together.

Kitsu skips CI history when you open a repository. Active package requests are available immediately. **Dismiss** clears the current notice. A dismissed approval can appear again if the request clears and the session asks for that package again. Resolving a request clears its notice automatically.

**Mute** hides Kitsu notices and saves your preference for the next launch. Pending approvals become visible again when you unmute. Kitsu skips CI outcomes observed while muted. Session approval controls and CI history remain available from their usual views.

The card stays inside Mission Control and shows generic event text. Workflow names, logs, package names, repository paths and session titles are kept in their respective views.

## Desktop notification centre

Click the bell in the top bar or press **Super+N** to open recent desktop notifications. A brief banner signals new arrivals without their text. Kazeni's own messages, such as those about screenshots, show their title and buttons there. They ask for this with the hint `x-kazeni-banner`. Any other program can send the same hint, so a title in the banner is no proof that the message comes from Kazeni. The number beside the bell counts unread notifications. Opening the centre marks them read. Use **Dismiss** on an individual item or **Clear all** to empty the centre. Press **Esc** or click outside to close it.

**Do not disturb** hides banners. Notifications still arrive in the centre and update the unread count. The shell keeps up to 50 entries in memory and shows notification text as plain text. Apps can attach actions, which appear while the notification is active. Expired and closed notifications stay in history. Transient notifications disappear when they close. History and Do not disturb reset when you restart the shell.

### Try it in the desktop

Run these commands in a Kazeni terminal.

```sh
notify-send "Download complete" "The file is ready."
notify-send "Plain text" "<b>This is literal markup</b>"
notify-send -t 0 -A inspect=Inspect "Action test" "Select Inspect in the centre."
```

Open the centre and select **Inspect**. The last command prints `inspect`. Enable **Do not disturb**, close the centre and send another notification. Check that the bell count updates silently and that the new entry appears when you reopen the centre. Verify **Dismiss** and **Clear all** remove the corresponding entries. Quickshell serves `org.freedesktop.Notifications` on the desktop session bus.
