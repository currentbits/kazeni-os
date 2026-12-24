# Share a model with a registered peer

Kazeni can send individual model requests to a worker you have registered with a pinned certificate. The worker owner chooses the model and its loopback endpoint and grants access to specific inbound peers. A coding agent can use that model while its VM and project checkout stay on the controller. An OpenAI-compatible chat completions endpoint with function calling is required for coding agents.

## Grant access on the worker

1. Follow [Register peers](peers.md) to register the controller's public certificate as an inbound peer on the worker and the worker's certificate and tailnet address on the controller. The commands below use `laptop` and `builder` for those registrations. Use the same project and state directory you used to register peers on each machine.
2. Start an OpenAI-compatible model server on a loopback address on the worker. Use an endpoint that accepts unauthenticated requests from the worker owner.
3. Open **Mission Control → Workers → Shared models → Share from this computer** and select the inbound controller. Enter the loopback URL and exact model ID. Use **Check local server** to list the models the endpoint reports.
4. Choose the concurrency limit, then select **Review grant**. Check the controller's fingerprint and the model settings before saving. To update the grant, edit the settings and review them again.
5. Start the regular Kazeni peer listener on the worker with `python3 -m kazeni peers serve`.

You can also grant access and start the listener from the worker's terminal.

```sh
python3 -m kazeni shared-model grant laptop --model qwen-coder \
  --endpoint http://127.0.0.1:11434/v1 --max-requests 1
python3 -m kazeni peers serve
```

Use `shared-model list` on the worker to see its grants. Each grant accepts one concurrent request by default and can allow up to four. Across projects, peer listeners that use the same Kazeni state directory accept at most four concurrent requests in total. A busy worker returns a refusal promptly. Each request carries at most 256 KiB and each reply at most 128 KiB. The worker waits up to 60 seconds for the loopback model to respond.

## Send a prompt or launch a local coding agent

1. On the controller, open **Mission Control → Workers → Shared models → Use a worker model** and select the registered worker. Review its peer address and pinned certificate fingerprint.
2. Choose **Check worker grant**. The worker reports the model ID and maximum concurrent requests it grants to this controller. The check sends no prompt and leaves the worker's model server untouched. A confirmed grant shows that the peer listener is reachable and has authorized the controller. Check the model server itself from **Share from this computer** on the worker.
3. Choose **Set up coding agent** to open the normal local launch form with that model and worker selected. Review the project, task and limits before launching. The worker can see prompts, project excerpts and tool output. When your project has a spending limit, set input and output token prices for the shared model in **Usage** first.

You can also open **New session → Run a coding agent**, choose **Shared model**, and enter the model ID directly. Shared inference is available for a single local agent.

On the controller, use the registered worker name and the exact model name the worker owner shared. Read a one-off prompt from a file or from standard input with `--prompt-file -`. The command prints a JSON response with the assistant text and any reported token counts.

```sh
python3 -m kazeni shared-model ask builder --model qwen-coder --prompt-file prompt.txt
python3 -m kazeni shared-model launch builder --model qwen-coder \
  --prompt-file task.txt --title "Review my patch" --lease 900 --limit 16
```

The CLI `launch` command returns the local coding session as JSON. Open the session in Mission Control to follow its progress, respond to questions and review the exported patch. You can also use the existing local `status`, `wait` and `cancel` commands with its session ID.

## Compare workers for a model

1. Open **Workers → Shared models → Compare workers**. Check the registered workers you want to compare and enter the exact model ID. Choose **Prefer available GPU** to rank workers reporting a free GPU first, or **Require available GPU** to exclude workers without one. A minimum VRAM requirement applies to a single available GPU.
2. Select **Compare selected workers**. The controller checks only those pinned workers and requests grant and capacity metadata. The table shows how many inference slots are free, the round-trip time for the metadata check, and why each worker is available or excluded. A free slot accounts for both the controller's grant limit and the worker's shared inference limit. The recommendation considers GPU preference first when enabled, then more free requests, shorter response times and worker name. Workers with stale checks, unreachable listeners, missing grants, different model IDs or no free inference slots are excluded.
3. Select an available worker and choose **Review worker**. Confirm its address and certificate fingerprint to open the local coding agent form. The controller checks the chosen worker again when you launch. The agent stays with that worker. If it becomes ineligible before launch, compare workers again to choose a destination.

The comparison reports listener availability, the current grant and a point-in-time view of capacity. It leaves the model server untouched and sends only a metadata request. GPU information describes the worker's reported free devices. Availability does not reserve an inference slot or a GPU, and it does not measure model generation latency. Checks expire after 30 seconds for review.

From a terminal, save the comparison to a file and read it before choosing the worker by name. Use the reviewed file within 30 seconds. The launch rechecks only the named worker before starting a local VM.

```sh
python3 -m kazeni shared-model route --worker builder --worker tower \
  --model qwen-coder --gpu prefer > route.json
cat route.json
python3 -m kazeni shared-model launch builder --model qwen-coder \
  --route-file route.json --prompt-file task.txt
```

For a hard GPU requirement, use `--gpu require` with an optional `--min-vram-mib`. Workers need a listener that supports routing metadata to appear as available. Check a worker individually through **Use a worker model** for the original grant-only flow.

## Revoke access

On the worker, select the controller under **Share from this computer**, then choose **Revoke grant** and confirm. To revoke access from the terminal, run the following command on the worker.

```sh
python3 -m kazeni shared-model revoke laptop
```

Revoking the grant blocks future requests. A request already delivered to the model server may continue there, and Kazeni discards the reply if it observes the grant changed during generation. Revoking the peer registration also removes the grant. An agent stays bound to its registered worker for the session, including after suspension, and stops if the registration is replaced.

The worker receives the prompt, conversation history and tool definitions. Coding agents can include excerpts from the checkout or command output in model turns. Kazeni keeps these requests and replies out of the worker's peer records. The worker and the model server can read them and may keep their own logs. Share only information you are willing to disclose to the worker owner. The inference protocol sends no provider credentials and the worker's model server receives no peer TLS keys. Desktop access, CI and remote coding dispatch use their existing permissions.
