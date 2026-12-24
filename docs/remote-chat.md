# Talk to a remote coding agent

[Agent dispatch](agent-dispatch.md) · [Peer registration](peers.md)

The worker owner can allow the dispatching controller to talk to its coding agents. Each conversation uses the agent's original model, turn budget and VM lease. The worker's pinned peer channel authenticates both machines, and the claim binds each conversation to the certificate that submitted it.

## Enable live chat on a worker

When granting a controller permission to dispatch agents, add `--allow-chat`. Supply the model and full reviewed commit as usual.

```sh
python3 -m kazeni --repo /path/to/worker/project peers grant-agents controller \
  --provider local --model qwen2.5-coder --endpoint http://127.0.0.1:11434/v1 \
  --commit "$REVIEWED_COMMIT" --allow-chat
```

Kazeni automatically enables chat on new dispatches to workers that offer it. Set the same grant again without `--allow-chat` to remove access immediately. Agents already running on the worker continue under their original limits. The worker owner can reply locally in Studio if an agent is waiting for input.

## Open a conversation

In Mission Control, open **Workers → Dispatch agent → Dispatched**, select the task and choose **Conversation**. The conversation updates while its window is open. It includes agent questions and messages, owner replies and the agent's final summary. The status shows the current phase and model turn.

- If the agent asks a question, type a reply and select **Send** or press **Ctrl+Enter**.
- While the agent is thinking, you can send a message to redirect that turn. The runner skips the superseded action if it receives your message first.
- The worker queues one reply for the current turn. If that turn advances before your reply arrives, review the latest conversation before resending.

The worker and its configured model receive your reply. Conversation text stays with the worker's local agent history. Package approvals, exported patches and cancellation use the existing controls.

## Use the peer CLI

```sh
python3 -m kazeni peers agent-chat "$DISPATCH_ID"
python3 -m kazeni peers agent-reply "$DISPATCH_ID" --turn "$TURN_ID" --message-file reply.txt
```

The first command returns JSON with the latest messages, current question and turn progress. Copy `turn` into `TURN_ID` before sending. A null turn means the agent is currently unable to take a reply. The reply file takes up to 4 KiB of UTF-8 text. After a connection failure, check the conversation for the queued or delivered reply before retrying.
