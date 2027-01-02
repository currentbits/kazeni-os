# Mission Control

Mission Control is a native Qt application for the Linux host. It manages the same repository-scoped sessions as the [command line and MCP server](coding.md). The guest still boots the [0.62.0 Arch image](live.md). The window runs outside the guest so the owner can make package decisions even when the agent controls the desktop.

New here? [Set up the host](#set-up-the-host) first, then follow the [first agent guide](first-agent.md). The sections before that are a tour of the window for people who already use it.

## Agents panel

Open **Agents** in the sidebar or choose **Super+A → Agents** on the owner desktop. From a source checkout, run `scripts/kazeni-mission --open agents` and choose a Git project. The installed desktop also has an Agents button in the bar on screens at least 700 logical pixels wide.

**Project activity** shows active and queued sessions and counts individual approval requests. Open a session to see its desktop or choose **Review approvals** to inspect a request. **Open conversations** opens the [Agent Command Centre](agent-command-centre.md). An unavailable activity list means Kazeni could not read the project state and will retry.

Choose how to start work.

- **Built-in coding agent** opens the [setup guide](first-agent.md). Review where the model runs and what it receives before launching the VM.
- **T3 Code**, **Solenta**, **Codex** and **Claude Code** open [Clients](clients.md) with the selected client. Sign in there, choose or create a VM and configure MCP. The client runs on the host. Its own shell and file tools retain their host access.
- **Another MCP client** opens a manual coding session form. Use the [stdio command and arguments](coding.md#start-a-session) with your client.

Below the setup choices, open [local models](local-models.md), shared models, [usage](usage.md), quotas, device permissions and workers. Opening the panel itself starts no model or VM.

The [desktop indicators and console](agent-console.md) follow the most recently selected project. Press **Super+Shift+A** to toggle its conversation window.

In **Fleet → Compute pool**, [review and track an assignment](compute-pool.md) across the controller and approved workers. Placement is experimental and requires explicit project approval.

Choose **Set up pool** to review destinations. The [coding form](compute-pool.md#start-from-a-coding-form) offers **Review pool placement** for approved commits. You still decide when to submit.

## Agent Studio

Launch standalone **Agent Studio** with **Super+A** or use the embedded workspace in Studio to [follow local agents and teams](agent-studio.md). Use **Ctrl+Alt+A** to return from the editor or terminal. The desktop panel starts with streaming off and asks before taking control.

## Kazeni Connect

Choose **Workers → Kazeni Connect** or press **Ctrl+K** and search for **Connect**. [Manage project devices](connect.md), review Studio permissions, follow live activity or save T3 Code and Solenta connection profiles. The installed shortcut is `kazeni-mission --open connect`.

## Connect a trusted client

Choose the smallest [Studio operation set](studio-api.md#limit-a-client) the client needs. For a registered worker, follow the [grant instructions](studio-peer.md) on that worker. [Desktop input and package decisions](studio-controls.md) are local owner actions. [Activity events](studio-events.md) can be requested locally or explicitly granted to another controller.

## Follow an agent in Studio

Open **Agent orchestration** from Agent commands, or press **Ctrl+9** in Studio. Select a local coding session for its [conversation, live preview and Git review](studio.md#orchestrate-sessions). Owners can also [plan a launch and follow the same session through HTTP, MCP or the CLI](studio-api.md).

## Manage work across machines

Open **Workers → Fleet dashboard → Control** for [sessions, current workflow stages, capacity and CI](fleet-dashboard.md). Choose **Open run** to review a specific workflow. In **Remote workflows → Runs**, allow [coordinator recovery](remote-workflow.md#automatic-recovery) for the project and opt individual runs in. Keep Mission Control open on this project for periodic recovery checks.

Use **Workspaces → Sync workspaces…** to [share or compare a saved workspace](workspace-sync.md). [Pin agent memories](agent-memory.md) separately in Studio for the current checkout. The launch form always asks before sending the selected notes.

## Check project activity

Open **Agent operations** in the sidebar or search for it with **Ctrl+K**. The [dashboard](operations.md) includes open requests, live sessions, recent CI failures and the current project’s resource use. Choose **Quotas** to [limit local reservations](scheduling.md) or inspect the reason a job is waiting. The same commands are available through **Super+A** on the Kazeni desktop.

## Send work to a registered machine

Choose **Workers → Kazeni Connect → Add device…** for [guided registration](worker-setup.md). Open **Ctrl+K → Remote workflows** to [pass a cumulative patch through named stages](remote-workflow.md). Track dispatches, handoffs and CI in **Fleet dashboard → Timeline**. To compare inference workers before creating a local agent, open [Shared models → Compare workers](shared-model.md#compare-workers-for-a-model).

Start in **Workers → Discover…** to [find a tagged worker](discovery.md). Use **Workers → Shared models** to inspect inference grants. Open **Fleet dashboard → Topology** to follow a session across workers.

When sending a task or fleet, [choose a GPU policy](gpu-scheduling.md). After a remote agent finishes, open **Dispatched → Hand off…** to [review the patch and select another worker](remote-handoff.md).

Use **Ctrl+K → New remote fleet** to [schedule multiple assignments](remote-fleet.md). Open **Workers → Fleet dashboard** to [check worker health](fleet-dashboard.md) and open an existing session. From a dispatched task, choose **Conversation** to [answer an agent](remote-chat.md) when its grant allows chat.

To run the VM here and send only model requests to a worker, choose **New coding agent → Shared model** and [review what the worker receives](shared-model.md).

Choose **Workers → Dispatch agent** for a [reviewed remote assignment](agent-dispatch.md). Check capacity, select one or more eligible workers and review the exact task. Open **Dispatched** to refresh a task or review its patch. Open **This worker** on the receiving machine to pause or resume incoming agent work for this project.

For a local CI failure, **Review failure → Review agent task** offers [automatic verification](repair-verification.md) for supported Linux and Windows jobs. Open the repair session to see the separate result.

## Set up the host

Run `make doctor` in the source checkout. It says whether this computer can run agents and Mission Control, and what to install. You need a graphical session and the [built 0.62.0 ISO](live.md). The desktop itself can browse local history without KVM. For Qt, use the system PySide6 package (6.8 or later) or run the following from the Kazeni source checkout.

```sh
make mission-setup
make install-mission
```

Setup installs PySide6 Essentials in a virtual environment under `out/`. Qt also needs the platform libraries for your display. On a minimal Debian X11 host these can include `libxcb-cursor0`, `libxcb-image0` and `libxcb-keysyms1`. Installation adds Mission Control, Agent Command Centre, Connect and Studio launchers to the current user's applications directory. They all point to this checkout. Repeat installation if you move it.

Open **Kazeni Mission Control** from the applications menu or run `scripts/kazeni-mission /path/to/project`. The default project is this checkout. Use the repository button in the sidebar to browse to a different trusted Git worktree or choose **Remember current project**. Open **Kazeni Studio** to choose a project and go straight to the editor. Only the committed HEAD snapshot goes to the guest. Keep secrets out of the committed tree.

## Devices and notifications

Use [Kitsu notifications](notifications.md) to jump to a requested approval or a completed CI run. In **Connect agent**, choose [a coding client](clients.md) and review which optional tools you want the client to see. Copy the configuration into your trusted client. [Private Mission Control](remote.md) and [worker registration](peers.md) are separate, explicitly enabled services.

In [Workers](workers.md), choose **Refresh workers** to see registered workers and their recent sessions. Select a worker to launch a VM at its displayed commit, cancel a session or [open a running coding desktop](remote.md#open-a-worker-desktop-in-mission-control). In [Studio](studio.md#forgejo-issues-and-pull-requests), press **Ctrl+3** to review Forgejo issues and pull requests.

## Agent Command Centre

Choose **Command Centre** in the sidebar or search for **Agent Command Centre** with **Ctrl+K**. The [window guide](agent-command-centre.md) covers local and remote conversations, desktop previews, approvals and CI. The installed shortcut is `kazeni-mission --open command`. The previous **Agent operations** list remains available from **Ctrl+K**.

## Start in Project overview

Open [Project overview](command-centre.md) to ask Kitsu about this project, review approvals and select a session. The [first-agent guide](first-agent.md) opens on the first normal visit with no session history. Reopen it with **Ctrl+K → Set up an agent**. Choose **Schedules** for [authorized one-time or recurring workflows](schedules.md). Scheduling runs while the project is open. Enable background scheduling for this project to continue when the window closes. Open [Usage](usage.md) from **Ctrl+K** to review host capacity, VM time, token counts and estimated costs.

## Organize a project

Open [Workspaces](workspaces.md) to group sessions by feature or area. Choose **New workspace**, give it a name and write down any project conventions you want to reuse. Save the notes before launching. **Include memory** starts unchecked. Selecting it asks you to review the saved notes before sharing them with every model in this launch. Follow-ups inherit the workspace ID. Their prompts contain the reviewed proposal without automatically appending the notes.

For reusable findings across workspaces, open [Agent memory](agent-memory.md) in Studio. In Launch, use **Choose memories…** to pick entries. You can review the combined text before sharing it with an agent or every member of a fleet. Each new launch starts with an empty selection.

## Run a coding agent

1. Choose **New session → Run a coding agent**. Type the task and how to verify it. For example, "Add a duration formatter that omits zero units, include tests for zero and 3661 seconds, then run the test suite."
2. Choose a provider and model. Set a turn limit and a time limit. By default the agent gets 16 model requests and the desktop gets 15 minutes, including queueing and boot.
3. Choose **Launch agent**. Watch **Agent** for commands, results, approvals, turn usage and the final summary. Use **Desktop** to see the guest. The agent can run Bash in the temporary checkout, request a bundled package, propose a follow-up and finish. The host dispatches at most one tool call per model request. The direct agent receives text results, with long output shortened. It has no screenshot or keyboard tools.
4. Approve or deny any package requests in the banner. Only `tree` and `ripgrep` are available. When the agent finishes, the VM exports the changes and shuts down. Review **Changes** against the commit under **Details**. Completion means the patch was exported. Check the actual command output and tests before trusting the result.

For a standalone coding agent or a reviewed patch handoff, you can enable [one automatic VM restart](recovery-agents.md) before the first action. The replacement uses the same revision, deadline and model budget. After a command or other action could have changed the guest, review the last snapshot manually.

### Approve a follow-up

A standalone coding agent can call `request_delegation` once before its final turn. It proposes up to 4 KiB of plain text and waits for you. The current VM remains open and the deadline continues to run. The proposal does not start another agent.

1. Open **Approvals** or follow the Kitsu notification. Treat the proposed task as untrusted text. Choose **Deny** to let the original agent continue alone.
2. Choose **Approve…** to review the exact request, model provider, deadline and additional turn budget. Check that the selected provider may receive the task, code and guest output. Closing the form leaves the request pending.
3. Choose **Approve follow-up**. The successor needs one of the four task admissions. If all are occupied, retry after a task closes. The original model is told to finish its work. Open **Fleet overview → Task graph** to follow both sessions.
4. After the source exports its patch and shuts down, the new VM boots at the same commit, applies the patch inside the VM and runs the approved task. Review the cumulative result in **Changes**. Source failure, cancellation or expiry prevents the handoff.

Approval adds a separate budget of 1–40 model turns. It never extends the original deadline. The successor has its own model connection and receives no source conversation, provider key, installed packages or running processes. Review inherited code before running it. If the original agent stops without exporting, finish the source session manually or cancel it. A successor can be cancelled separately. Fleet agents, successors and scoped MCP clients cannot request another delegation.

### Model choices

For hosted providers the key field takes precedence over the corresponding environment variable. If both are empty, Mission Control looks up that provider in the optional [age vault](vault.md). A damaged entry stops the launch. The same selection applies to fleets.

| Provider | Setup | Where data goes |
| --- | --- | --- |
| On device | Run `make model-setup` once, then reopen **New session**. No API key required. | The host starts a model on demand over a private Unix socket, then shuts it down when the agent exits. |
| Local API | Start a tool-capable OpenAI-compatible chat completions server on loopback. Enter a base URL and use **Find models**, or enter the model ID. The default is `http://127.0.0.1:11434/v1`. Override it with `KAZENI_MODEL_URL`. | The local server receives the prompt and guest output. Only use a server you trust, as it may itself forward requests. |
| OpenAI or Anthropic | Pick a suggested model or enter the exact API model ID. Use the masked key field or set `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` for the application. | The selected provider receives your prompt and guest command results, which can include code and committed secrets. API usage can incur charges. |

The optional on-device setup downloads about 1.9 GB for [Qwen3-1.7B Q8](https://huggingface.co/Qwen/Qwen3-1.7B-GGUF) and the [llama.cpp Linux x86-64 CPU build](https://github.com/ggml-org/llama.cpp/releases/tag/b13547) into `out/local-inference/`. It verifies both downloads against pinned SHA-256 digests. Allow extra RAM for inference alongside the VM. This small model is intended for simple tasks. Large projects or long outputs can exceed its context window. No model is included in the live ISO.

The host passes the selected key to a detached agent process through a pipe. Kazeni does not write that key to the task record or pass it to the guest. Keep credentials out of prompts and files. The prompt, activity, command excerpts and summary are saved in the host's private, unencrypted task directory. Treat repository contents, model output and patches as untrusted. Use this preview with trusted projects and providers.

### Taking over

The agent can [retry a rejected model request](recovery-agents.md) up to twice while budget and time remain. Each attempt counts toward the limit. The timeline shows the wait and recovery. You can stop the agent during a wait.

**Stop agent** prevents subsequent actions and keeps the VM available. An in-flight command or model request can take time to return. You can then use **Guest shell**, connect a client, **Finish** to export or **Cancel** to discard changes. The same manual controls become available after a provider failure or turn limit. The original lease continues. Closing Mission Control leaves the agent running under that lease. Reopen the same project to inspect it. Use **Cancel** to stop the whole VM.

## Run project checks

Choose **Continuous integration** to review a committed workflow, start a run, inspect job logs, cancel work or save an artifact. The review lists each matrix variant, platform and requested input. Running jobs show live step output. [The CI guide](ci.md) covers runner images, host dependency policy and the optional Forgejo relay. Set the owner environment before opening Mission Control.

## Quick navigation

Press **Ctrl+K** for [agent commands](commands.md) in the current project. Filter by session name, ID, state or pending approval. Choose **Connect T3 Code**, **Connect Solenta**, **Connect Codex** or **Connect Claude Code** to open the corresponding client tab and check a scoped connection.

## Watch live desktops

Open **Fleet overview** to see active independent sessions and fleet members for the
selected repository. Cards show the guest desktop, session status and any pending approval.
Choose [Compare desktops](compare.md) to watch two guests together, or a card to open its session controls. Click **Fleet overview** to return.

Mission Control reads recent VM captures in the background while this page is open.
Queued and booting tasks show their status until a capture is available. If captures
stop during a long guest command, the thumbnail clears after eight seconds and returns
when a recent capture is available. Finished sessions remain available in **Recent**.

## Run a fleet

For a reusable plan, press **Ctrl+K → Agent workflows** or **Workspaces → New workflow**. The [workflow editor](agent-workflows.md) can join two independent assignments into a third. The lead waits for all assignments and receives only the final patch from each chain. **Review launch** opens the model, capacity and notes controls. You can adjust prompts for that run without changing the saved plan.

Open **Fleet overview → New fleet**. Enter two to six assignments, using **Add task** for additional fields. Tell the lead how to check the combined result. You can also start from a goal in [Studio’s task planner](task-planner.md). For example, give one child the formatter implementation and another its tests. Ask the lead to run the suite, fix integration problems and export the final patch.

Choose **Parallel** for independent changes, preferably to separate files. Choose **In sequence** when each assignment builds on the previous one. For example, the first agent can implement a formatter, the second can add tests against that implementation, and the third can document the tested behavior. The dialog shows the turn split and warns when available capacity is below the requested concurrency. Capacity can change between planning and launch.

In sequence, the next child waits for the previous one to finish and shut down before requesting a VM slot. Kazeni applies the preceding cumulative patch inside a fresh checkout before the model sees the task. This transfers tracked changes and exported new files. Running processes, installed packages and the previous model’s conversation stay behind. Review inherited code before running it. Each agent can change or remove inherited edits.

- **Plan.** You choose the tasks, provider and model. Children inherit the lead’s connection unless you [override their models](fleet-models.md). The default 24 model turns are divided equally with any remainder going to the lead. The 30-minute default deadline applies to the whole fleet, including waiting, startup and integration. You can set up to 40 total turns and 60 minutes. These limits do not cap provider charges.
- **Execution.** Each child starts from the same committed revision in a separate disposable VM. Parallel assignments can run concurrently if resources permit. A child can request a bundled package. Open its card to approve or deny the request. Click **Fleet overview** to return. You can close Mission Control and reopen the same project to reconnect.
- **Integration.** The lead waits without occupying a VM slot. After every child has successfully exported and shut down, the lead boots from the original commit. Kazeni applies parallel patches in assignment order or the last cumulative patch of a sequence inside that VM before calling the lead model. Inspect the lead's **Agent** tab for verification results and its **Changes** tab for the combined patch. Child patches remain available individually.
- **Failures.** A cancelled or failed child prevents integration. Independent children can finish their own work. Later stages in a sequence are skipped. If patches conflict, the lead fails before running its model. Review the separate patches. Each export, including the combined result, is limited to 512 KiB. Check the actual diff and tests, since successful export does not guarantee a correct solution.
- **Control.** **Stop agent** leaves that VM available for manual work under the original lease. A child that runs out of turns or loses its provider also needs manual completion or cancellation. **Cancel fleet** stops the lead and unfinished children, including queued jobs. Cancelling an individual child leaves independent assignments running. Completed exports remain available.

The worker waits five minutes for a coding desktop to signal readiness. Recent serial output allows one extra five-minute window. If the handshake still times out, the worker retries startup once with the same snapshot and deadline. This happens only before the guest receives its first command. A timeout during integration or an agent action never triggers a restart.

For a planned fleet, the owner defines one level of children before launch. Models cannot spawn further agents, change the budget, grant package approvals or browse sibling sessions. The lead can read child edits, including potentially malicious code. Treat the combined checkout as untrusted. Cloud providers may receive code from all children when the lead inspects it.

### Local capacity

A state directory has four ordinary task slots shared across repositories. A fleet of five to seven agents reserves all four ordinary slots first, then up to three extra slots for that fleet. These reservations let work queue without raising the four-VM concurrency ceiling. A lead with two children needs three admissions even if only one VM can run at a time. If there are too few admissions to reserve the entire tree, the launch is refused before any VM starts. The overview lists tasks for the current project. Its resource counters include reservations in other projects using the same state directory.

Each Linux VM reserves 3 GiB and each Windows VM reserves 4 GiB. Both reserve two CPU threads. The scheduler retains 1 GiB of shared headroom and accounts for QEMU anonymous memory already reflected in Linux's available memory. **On device** reserves another 3 GiB and three threads per VM for inference. These are admission estimates. They do not enforce host-wide resource limits, account for other users' reservations or guarantee performance under load.

Choose a [scheduling profile](workers.md) in Workers to prioritize the desktop or a dedicated host. Set `KAZENI_MAX_VMS` to an integer from 1 to 4 before launching Mission Control to lower the concurrency ceiling. The default is 4. Lower limits from active reservations are respected until those slots are released. When resources are scarce, tasks queue and show why. A machine with fewer than five available CPU threads should use a local API server or a cloud provider.

## Manual sessions and reports

1. Select **New session**. Enter an optional name and set the time limit. The default is 15 minutes including time spent waiting for resources and booting the guest.
2. Select **Git report** for an automatic report or **Manual coding session** for a guest you can drive from an MCP client or the **Guest shell** tab. The session name is a local label. The coding model and its instructions stay in your client.
3. For an agent, use **Connect agent**. Copy the configuration into a trusted MCP client, adapting the outer wrapper if needed. The server is bound to this task. Mouse and keyboard tools require a separate opt-in. Changing the checkbox changes the configuration to copy. It cannot revoke access from a running client. Disconnect that client or cancel the task. Limit any other host tools available to the model.
4. Watch **Desktop** for periodic captures. During long commands the last image can be stale. **Control desktop** enables clicks, shortcuts and typing up to 256 US keyboard characters. This does not pause the agent. To pause subsequent commands, open Kitsu and select **Pause agent**. Use **Cancel** to stop the VM and discard unexported work.
5. Approve or deny a pending package in the banner above the tabs. Only the bundled guest packages `tree` and `ripgrep` are supported. Resolve the request before finishing.
6. Select **Finish** or let the agent call `finish_coding`. After successful cleanup, open **Changes** to inspect the diff and save a patch. Review it against the commit in **Details** before applying it yourself. Manual exports remain available for your own Git client.

Closing the window leaves tasks under their original leases. Select the same repository to reconnect. The task record, local title, last screenshot and successful patch remain in the [private host state directory](tasks.md#lifetime-and-trust-boundaries). Command output in the Guest shell tab is local to this window and cleared when switching projects. Guest commands and their output may also appear in screenshots. Every command uses a fresh shell in the guest checkout.

The viewer handles unified Git patches up to the controller's 512 KiB limit. It truncates long display lines and caps a view at 40,000 rows. Binary content, combined diffs and some quoted paths need external review. **Save patch** preserves the original bytes. Clipboard text can replace invalid UTF-8.

## Work on the local project

Choose [Studio](studio.md) in the sidebar for the project file tree, editor and Git changes. A save updates the local working tree. Choose **New agent** to review the current commit and model. Use **Agents** to reply to questions, follow activity, stop a run or [apply a reviewed patch](studio-patches.md). Open **Terminal** for manual guest commands, **Git** for staging and commits, or **Fleet** for project activity.

## Suspend a coding desktop

Choose **Desktop → Suspend VM** to save RAM and release the VM slot. Choose **Resume VM** on the same host before expiry. A managed agent saves its place between turns. Wait for **Suspended** before shutting down. Resuming can use your current provider credentials and incur charges. Review [memory storage and session limits](suspend.md) before suspending.

## Recover files after interruption

After an unexpected stop or lease expiry, choose **Review snapshot** on the session. [Checkout recovery](session-snapshots.md) opens the saved files in a clean VM with the original commit. Deliberate cancellation deletes the snapshot.

## Verify

`make mission-test` runs the full unit suite with Qt offscreen after setup. `make mission-live-test` also needs the ISO and KVM. It creates a temporary repository with a dirty checkout, launches a VM from the window and connects through its generated MCP configuration. It checks both package decisions, guest input and commands, cleanup and patch applicability against the original index. It saves desktop and review captures in `out/<task-id>/`. The test uses a scripted MCP client and needs no model credentials.

After both setup targets, run `make agent-live-test` to exercise on-device inference with a real VM. This launches through the native dialog in an empty repository and checks the exported greeting patch, host files and VM cleanup. Model behaviour can vary. For a separate local API server use `QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python scripts/agent-test.py --model MODEL_ID --endpoint http://127.0.0.1:11434/v1`. These checks are opt-in. The regular CI suite uses fixtures and mocked providers.

Run `make fleet-live-test` on a KVM host with capacity for two concurrent VMs (at least four available CPU threads and about 7 GiB available memory before boot). The test uses a scripted loopback model, opens the fleet dialog, waits for two simultaneous package requests, checks guest isolation and combined patch applicability, then cancels a second fleet during boot. It needs no model download or cloud credentials. Captures and the combined patch are written to `out/<lead-id>/`.

Run `make fleet-sequence-test` to verify both handoffs on a single VM slot, including the second assignment reading the first file, a clean host checkout, package denials and cancellation.

Run `make fleet-workflow-test` to launch a saved workflow from a workspace. The scripted local provider checks that each agent receives the approved notes once and returns a single HTTP 503. The test checks the retry budget, the inherited files, combined patch, package decisions and cleanup in real Linux guests.

Run `make delegation-live-test` to test an owner-approved handoff with one VM slot. The test uses a scripted loopback provider, a real source VM and a fresh review VM. It checks the graph edge, package denial, inherited files, patch applicability and teardown.
