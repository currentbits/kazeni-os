# Command Centre session detail

[Roadmap](roadmap.md) · [Studio interfaces](studio-api.md) · [Remote grants](studio-peer.md)

Open **Agents** in [Agent Command Centre](agent-command-centre.md). Select a session to see its desktop and conversation. The header shows the selected session, its state and the computer it runs on.

## What it shows

- **Live desktop.** This is off by default. Choose **Watch** to request read-only frames with the Studio `preview` operation, about once a second. Frames stop while the panel is hidden, its window is minimized or you choose **Pause**. Choosing **Stop** clears the frame. Watching applies only to the selected session. A newly selected session starts with the desktop off unless you watched it earlier in the same window. **LIVE** means the last frame is recent. **WAITING** means no frame has arrived yet. **STALE** dims the frame when it is more than 10 seconds old. If the desktop isn't running, the panel checks again every 5 seconds.
- **Conversation.** This shows the task, agent messages, your replies, questions and the final summary, read with the `conversation` operation. The state chip and **Turn N of M** come from the same result. The panel checks every 2.5 seconds while the conversation is active and visible. It stops when the conversation ends. **Refresh** reads both views again.
- **Reply.** The composer names the turn it answers, for example *Answer the agent's question · turn 1a2b3c4d*. **Send** or **Ctrl+Enter** calls `reply` with that exact turn. If the agent moves to a new turn while you're typing, the panel keeps your draft and asks you to review it. After a reply is queued, sending again to the same turn is disabled.

The panel stacks the desktop above the conversation when it is narrower than 760 pixels or when the desktop is off. At 800 × 545 the watched desktop and the conversation sit side by side. At 630 × 460 they stack, and the page scrolls when the desktop is on.

## Safety

- The panel makes calls only through the Studio service the Command Centre gives it. That service is already initialized and pinned to this computer or one registered worker. The panel opens no connections of its own.
- It writes only when you press **Send**. Selecting, refreshing or watching only reads.
- Conversation results from this computer and from workers pass the same allowlist as [remote chat](remote-chat.md). Text is bounded and shown as plain text. Markup and links are never interpreted. A frame must be a PNG of up to 5 MiB and 8192 pixels per side.
- Each request is tagged with the current selection. Results that arrive after you change the session, worker or service are discarded. Frames and the conversation clear when the selection changes.
- Drafts are kept in memory per connection and session. Reopening a remote connection starts with a fresh draft and desktop watching off. Reselecting the same session restores its draft. Drafts never appear in another session and are not saved to disk.

## Limited access

The panel checks the service's operations for the selected session before calling them.

| Situation | What you see |
| --- | --- |
| No `reply` operation, or a read-only service | The conversation without a composer, marked read-only |
| No `preview` operation | **Watch** is unavailable |
| A worker grant limited to a different session | Neither view loads, and the panel makes no calls |
| A manual desktop or an agent started without chat | A note that no conversation is available. The desktop can still be watched |
| A worker that cannot be reached | The last conversation stays visible with an error. The panel retries every 8 seconds |

Host controls such as taking desktop input, suspending or approving packages are not part of this panel.
