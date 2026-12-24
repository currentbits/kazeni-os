# Live agent replies

When a Studio conversation uses a **local HTTP model server**, Kazeni asks the server to stream its reply. Clients can show the text while the model is still writing. This applies to `chat` sessions and team members whose provider is `local`. It needs no setup.

On-device models, shared models, OpenAI, Anthropic and agents without a conversation keep their existing complete-response requests.

## What can run

Streamed text is for display only. Kazeni collects tool calls privately and acts after the whole reply has arrived and passed the same checks as an ordinary response. A dropped connection, an invalid chunk or a reply cut off by its token limit fails the turn without running any part of it. If you redirect or stop the agent during a reply, its proposed action is discarded.

Kazeni sends each request once. The existing retry rules still apply to HTTP 429, HTTP 503 and refused connections. A stream that breaks after it starts is never sent again.

## Server compatibility

Kazeni sends `stream: true` and `stream_options: {"include_usage": true}` to `/chat/completions`.

- A server that ignores streaming can answer with its usual JSON. The complete reply is used and there is no live text.
- A streamed reply must use `Content-Type: text/event-stream` and include a `finish_reason`. The closing `[DONE]` event is optional.
- Each streamed tool call needs its own `index`, starting at zero. Kazeni rejects a reply that mixes two calls under one index.
- A server that rejects the streaming fields with an error such as HTTP 400 fails the turn. Kazeni does not try again without them. Clear **Stream replies from compatible local models** in the Studio agent form, or send `stream: false` to both `plan_launch` and `launch` for an individual local task. The choice is saved with the session and survives a resume.
- Project budgets need token usage. If a server omits usage from streamed replies, the budget blocks further requests, as it does for any reply with unknown usage.

## Limits

| Limit | Value |
| --- | --- |
| Decoded text and tool calls | 1 MiB |
| Data received for one stream | 8 MiB |
| Tool calls in one reply | 32 |
| Total time for one reply | 120 seconds, or the remaining session time if shorter |
| Live text kept for display | First 8,192 characters, as in the transcript |
| Live text refresh | At most every 0.15 seconds |

## Read the text from a client

Call [`live_conversation`](studio-api.md) with a local session ID. It returns the conversation plus the current `partial` text. Replace the previous preview on each poll and remove it when empty. The standalone client polls every 250 ms while the agent is thinking. The completed transcript remains authoritative. Local Python code can also read a task directly.

```python
from kazeni import agent, agent_stream

text = agent_stream.read(task_dir, agent.snapshot(task_dir))
```

`read` returns an empty string when there is no current text. That includes finished, failed and stale turns, and runs that do not stream. Use `agent.snapshot` so that an interrupted agent is recognised. Treat the result as untrusted plain text.

The text lives in `partial.json` in the private task directory, readable only by its owner. It is tied to one model turn and removed when the request ends. The final text then appears in the transcript, so a client may briefly see neither. If the agent process is killed, the file can remain on disk until the next turn starts or the session is removed. `read` ignores it.

`agent.json` does not change while text arrives. Clients that cache by its timestamp must call `read` separately.
