# Studio conversation library

Studio keeps a local conversation library for each project checkout. It includes saved
agent sessions with conversation enabled, including closed sessions. You can rename
a conversation, pin it to the top of the list, archive it, and save an unsent reply.
Archive hides a conversation from the default list. You can still open and restore
it from the archived view.

Search matches titles, session IDs, model names and states. Pinned conversations
appear first, with the newest conversations first within each group. An empty
custom title restores the original task title.

Thread metadata is stored in the checkout's private Kazeni state directory, outside
the repository. Studio limits titles to 120 characters and drafts to 4 KiB of UTF-8.
The store screens for common credential formats, and drafts are plain text on the
local machine. The transcript remains in the original agent session record.
Archiving a conversation leaves the session and its transcript available.

Local clients can use `list_threads`, `get_thread`, and `update_thread` from
`kazeni.studio_threads`. List results contain a draft indicator. Reading one thread
also returns its draft text. Updates require the last stamp the client read. If
another client saves first, reopen the thread to get the current metadata before
trying again.
