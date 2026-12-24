# Use Agent Studio from a Mac

Remote Studio lets you open a Kazeni conversation from a browser while its agent and guest keep running on the Linux host. The host owns the Git checkout, session history and VM. Closing the tab leaves the session running until it finishes or its lease ends. This works with Kazeni sessions. It does not import T3 Code conversations.

## Pair a browser

1. On the host, follow the [private gateway setup](remote.md#start-a-gateway). Both machines need access to the same tailnet. Use a dedicated Serve port, limit access to the intended user and devices, and keep Funnel off. Remote access starts disabled.
2. Run the gateway from the Kazeni source directory on the host. Replace the sample path with a trusted Git root. Use the same user, base repository and state directory as the desktop app.

   ```sh
   python3 -m kazeni --repo /path/to/project remote serve --port 8443 --publish
   ```

3. Open the **Agent Studio** HTTPS address printed by that command on the Mac. It ends in `/studio`. In another terminal on the host, create an invitation for the exact Tailscale login. For one conversation, replace `TASK_ID` with its full 24-character session ID.

   ```sh
   python3 -m kazeni --repo /path/to/project remote invite alice@example.com \
     --scope studio --scope reply --task TASK_ID --minutes 30
   ```

4. Enter the single-use code in the browser within two minutes. Keep it private and out of links and logs. A code entered on the wrong Kazeni page remains usable on the correct one. The usual access period is 1–480 minutes from invitation creation. [Remembering a browser](#reconnect) requires both the owner's permission and your consent.
5. Choose **Sign out** to revoke this browser's access. Stop the foreground gateway when finished. To revoke access from the host, use the invitation's device ID.

   ```sh
   python3 -m kazeni --repo /path/to/project remote list
   python3 -m kazeni --repo /path/to/project remote revoke DEVICE_ID
   ```

### Share several checkouts

Omit `--task` for project-wide access. Each additional `--project` adds a trusted local Git root to this invitation. Up to eight distinct roots can be shared, counting the base project. All selected projects receive the same permissions. Keep Kazeni state outside these checkouts.

```sh
python3 -m kazeni --repo /path/to/project remote invite alice@example.com \
  --scope studio --scope reply --scope view --scope control \
  --project /path/to/another-project --minutes 30
```

Use the project button or **⌘K** on a Mac (**Ctrl+K** elsewhere). The browser can select only the project IDs issued for this invitation. It receives checkout names and opaque IDs. A replaced checkout or Git metadata directory requires a new invitation. Remote workers registered with the host are outside this grant.

Choose **Overview** to find sessions that need a reply, active work and finished sessions. Filter by project, select a session to open its conversation or select a project to see its workspace. If a checkout becomes unavailable, other projects still load. The same task and project restrictions apply here as in the sidebar.

## Work from a browser

Upgrade the Linux worker and its guest image to 0.48. Follow the pairing instructions above. For example, to launch agents and review their work, specify the name of a local model that supports tool calls and streaming. Choose an OpenAI-compatible loopback server on the worker.

```sh
python3 -m kazeni --repo /path/to/project remote invite alice@example.com \
  --scope studio --scope agent --scope reply --scope review \
  --model YOUR_LOCAL_MODEL --endpoint http://127.0.0.1:11434/v1
```

1. Choose **New agent**, describe the task, and set a limit of 1–40 model turns and 1–60 minutes. The task can contain up to 8 KiB of UTF-8. Review the model and full commit. **Launch agent** starts a conversation in a fresh guest from that Git commit. Local uncommitted changes stay on the host. A launch review lasts five minutes and can be used once.
2. Follow the conversation. Answer questions if the invitation permits replies. When a coding task finishes successfully, open **Changes** to inspect the exported diff.
3. With `--scope apply` in addition to `--scope review`, check the patch against the checkout, read the current diff and confirm **Apply patch**. Each review applies once and expires in five minutes. The host checks the commit, index, working tree and export again. A dirty checkout, including unrelated untracked files, blocks application. Leave unrelated edits intact and return to the host to resolve them.
4. To edit the host checkout directly, add `--scope files --scope edit`. In **Files**, search by path and choose a tracked file. Save with **⌘S** or **Ctrl+S**. Only existing UTF-8 text files up to 128 KiB can be saved. If the file changed on disk, copy your draft before reloading. The editor and patch actions leave changes unstaged. Commit before launching an agent that needs those changes.

![The Changes tab of a finished session with one changed file, the exact patch and the Apply patch button](images/browser-patch-review.webp)

For a shell, choose a running **manual** coding desktop and open **Terminal**. To grant access to just that guest, use the following command.

```sh
python3 -m kazeni --repo /path/to/project remote invite alice@example.com \
  --scope studio --scope terminal --task TASK_ID
```

The 80×24 shell runs inside the guest. It has a separate process and input stream from the native Studio terminal. Both share the guest filesystem. A guest supports one additional shell at a time. Leave the tab to close the shell. If the browser loses contact, the guest expires it after 60 seconds without requests. A paused or controlled guest, fleet member or model-driven agent cannot accept terminal input.

### Use a hosted model

On the worker, [initialize the vault](vault.md#use-it) and store a key for `openai` or `anthropic` under the account and state directory used by the gateway. Choose a model available to that account. For example, replace `MODEL_ID` in the following command.

```sh
python3 -m kazeni --repo /path/to/project remote invite alice@example.com \
  --scope studio --scope agent --scope reply --provider anthropic --model MODEL_ID
```

The owner fixes the provider and model for this invitation. Only local models accept an endpoint. Reviewing the task does not access the vault or contact the provider. Launching sends the task and subsequent agent context, which may include project files and command output, to the provider at the owner's expense. The turn and time limits apply per launch. They do not cap total spending. A missing key blocks launch. The browser never supplies a key.

### Review Git changes

```sh
python3 -m kazeni --repo /path/to/project remote invite alice@example.com \
  --scope studio --scope git --scope index --scope commit
```

1. Open **Git**. Select a changed tracked file to see its patch. **Stage file** adds that change to the worker's index. Select a staged change to **Unstage file**.
2. Enter a commit message and choose **Review commit**. Check the branch, parent, author, message and **entire staged patch**, including changes staged by someone else.
3. Choose **Commit** to create the local commit. The repository needs a local branch and Git identity. Publish from the host when ready. The Git view has no fetch, pull or push command. Objectives has a separate publication grant.

Browser reviews are single-use and expire after five minutes. If a change or branch moved, refresh and check the new diff. Add untracked files on the host. A staged private path or special file can block a commit even if the file is absent from the list. Use the host to resolve conflicts or follow a required signing or commit-hook workflow.

### Manage a team

Add `--scope objectives` to an invitation with `studio`, `agent` and `review`. In **Objectives**, approve a goal, team assignments and an optional Linux or Windows workflow. The coordinator continues after you close the tab or sign out. Cancel the objective explicitly to stop work. See the [complete walkthrough](objectives.md).

## Choose permissions

| Scope | What the browser can do |
| --- | --- |
| `studio` | Read project status, recent CI summaries, up to 40 recent coding and report sessions, and local agent conversations including prompts and streamed text. A task restriction hides CI and other sessions. |
| `reply` | Send a message up to 4 KiB to the current turn. This can direct the agent's work. |
| `view` | Choose **Watch desktop** for a running standalone coding guest. |
| `control` | With `view`, confirm **Take control** to click, use shortcuts and type up to 256 US keyboard characters at a time in the guest. |
| `objectives` | With `agent` and `review`, launch or queue teams, request local CI and one repair, review exports and cancel work. |
| `backlog` | Requires `objectives`. Inspect, pause, resume and reprioritize approved work. |
| `recover` | Requires `objectives`. Review and confirm recovery of a known checkpoint. |
| `budget` | Requires `objectives`. Read project spending, reservations and per-agent limits. Only the local owner can change them. |
| `resources` | See [host memory, disk, VM slots and Kazeni storage totals](storage.md#browser). Read-only, without paths or project names. |
| `branch` | Requires `objectives`. Allow automatic local branch creation after successful checks. |
| `publish` | Requires `branch`. Review and confirm publication to the [owner-configured repository](objectives.md#publish-a-pull-request). |
| `agent` | Launch agents using the fixed provider and model. Hosted launches can incur charges. |
| `git` | Read recent history, tracked changes and file patches. |
| `index` | With `git`, stage or unstage a reviewed change. |
| `commit` | With `git`, commit the reviewed index locally. |
| `files` | Search and read tracked working-tree files across the project. |
| `edit` | With `files`, save a checked revision of a text file. |
| `review` | Read a successful coding session’s exported patch. |
| `apply` | With `review`, check and apply a reviewed patch to the host checkout. |
| `terminal` | Use a separate shell in a running manual coding guest. |
| `manage` | Review the full Git commit before launching a 15-minute manual coding desktop or Git report. Cancel running standalone sessions. A task restriction blocks launches. |

Only give project-wide permissions to people trusted with the checkout. The editor excludes symlinks, untracked files and common private names such as `.env` and key files. Filename checks cannot find secrets embedded in ordinary files. An agent, terminal or exported diff can also expose committed content. Editing code or applying a patch can change what runs the next time someone builds the project. Review changes before executing them.

The `git`, `index`, `commit`, `objectives`, `backlog`, `recover`, `budget`, `branch`, `publish`, `agent`, `files`, `edit`, `apply` and `resources` permissions require a project-wide invitation. Studio access must be granted explicitly. Existing [Mission Control](remote.md#pair-a-browser) invitations retain their original permissions. The browser has no host shell, package approval or access to saved local drafts. Treat prompts, replies and desktop contents as sensitive. Only grant access to people you trust with them.

Taking control pauses new agent actions. Existing guest processes can continue. The host requires a recent frame for this device, project, session and VM before takeover or input. Release control when finished. Changing sessions or hiding the tab stops viewing and attempts to release control. If disconnected, the lease expires after 60 seconds without input.

## Reconnect

After a network interruption, keep the tab open. Reads retry automatically, and **Reconnect** requests a fresh view. Check the latest turn or session list before repeating an interrupted action. The app never intentionally resends a write. Unsent drafts live in this tab, separately for each project and conversation. Sign-out, expiry or reloading clears them and the in-memory token. A new code cannot restart an expired guest.

For a trusted personal device, add `--remember-days 7` to a Studio invitation and check **Remember this browser** when entering the code. Without both choices you need a new code after a reload. Remembered access replaces the minute-based expiry with a fixed deadline 1–30 days from invitation creation. All granted permissions last that long. The two-minute pairing deadline still applies.

The gateway sets a Secure, HttpOnly, SameSite=Strict cookie. Use a dedicated, trusted HTTPS hostname since cookies span ports. Reopening `/studio` on the same origin with the same Tailscale login rotates the cookie and session token without extending the deadline. The server stores hashes of both credentials. **Use one tab per pairing.** Opening another tab invalidates the first tab and can discard unsaved edits there. Save your changes first.

Choose **Sign out** to revoke access and clear the cookie. If disconnected, revoke the device on the host. Before reinstalling a Mac, save your work and sign out. After reinstalling, join the tailnet and pair again with a fresh code. Kazeni conversations remain on the host while the host's session history is retained.

## Automate invitations

The owner can use the [Studio CLI, HTTP API and MCP](studio-api.md) to issue a single-project invitation, list active grants and revoke a device. All three require private admin access. Creation and revocation also require write access. Only use these interfaces with trusted owner clients since an invitation returns the code directly. Use the host's `remote invite` command for additional project paths.

```sh
python3 -m kazeni --repo /path/to/project studio --allow-private --allow-admin --allow-write \
  call connect_browser_invite --json '{"login":"alice@example.com","minutes":30,"reply":true}'
python3 -m kazeni --repo /path/to/project studio --allow-private --allow-admin call connect_browser_grants
python3 -m kazeni --repo /path/to/project studio --allow-private --allow-admin --allow-write \
  call connect_browser_revoke --json '{"device":"DEVICE_ID"}'
```

Use `POST /v1/studio/operations/connect_browser_invite` on the owner socket or the `studio_connect_browser_invite` MCP tool with the same JSON. Optional fields are `session`, `minutes`, `reply`, `view`, `control`, `manage`, `agent`, `model`, `endpoint`, `files`, `edit`, `terminal`, `review`, `apply`, `remember_days`, `provider`, `objectives`, `git`, `index` and `commit`. The browser's separate `/api` accepts only its grant-specific operations. The browser has no admin tools.

## Test without publishing

Run `python3 -m unittest tests.test_remote tests.test_remote_projects tests.test_remote_studio tests.test_remote_hub tests.test_remote_models tests.test_remote_git` for the gateway tests. The optional Chromium trial uses a temporary repository and routes requests to the real Unix socket with a simulated Tailscale identity. It checks pairing, reconnection, project switching, a narrow viewport, a remembered reload, Overview, hosted launch review without provider contact, a local Git commit and sign-out. It creates no Serve endpoint.

```sh
npm install --prefix out/browser --ignore-scripts --no-audit --no-fund playwright-core@1.65.2
export NODE_PATH="$PWD/out/browser/node_modules"
export CHROMIUM=/usr/bin/chromium
python3 scripts/studio_browser_trial.py
```

With a built ISO, KVM and `make mission-setup`, run `KAZENI_TEST_BROWSER=1 make studio-ops-live-test` in the same shell to add a live guest takeover, keypress and release. Screenshots are written under `out/`. The socket trial does not exercise Safari, tailnet access rules or Serve forwarding.

Run `make backlog-live-test` with that browser setup to exercise pausing, moving an item first, viewing the budget, recovering a finished export and signing out on a phone-sized viewport. It uses a real gateway and synthetic team records. It needs no VM or provider key.

With those same environment variables, `make studio-workbench-live-test` creates a temporary repository, launches an agent against a scripted loopback model from Chromium, applies a reviewed patch and saves a second file. `KAZENI_TEST_BROWSER=1 make remote-live-test` runs the browser and native terminals side by side. Both tests require KVM and a 0.48 image.
