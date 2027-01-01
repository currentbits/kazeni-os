# Connect a coding client

[T3 Code](https://github.com/pingdotgg/t3code) and [Solenta](https://solenta.app/) are separate desktop applications for working with coding agents. Kazeni OS does not include them and does not need them. Solenta is made by the same developer as Kazeni OS.

For a saved Studio connection to a project, a single local session or a registered worker, use [Kazeni Connect profiles](connect-profiles.md). The instructions below cover guest coding sessions.

Run the client on the same Linux host as Kazeni. Start an [MCP coding session](coding.md#start-a-session) or select an existing one in [Mission Control](mission.md). The export is bound to that repository and task ID, and the task keeps its existing VM lease. The client runs the model and Kazeni runs commands sent through its guest tools inside the VM.

## Manage clients in Mission Control

Start from the [Agents panel](mission.md#agents-panel) and choose a client. The numbered steps take you through finding the application, choosing a VM and exporting the configuration. Install the application from its publisher and sign in inside the client. A successful local MCP check confirms the server, tools and session. Run the starter prompt inside the client to check that it actually uses that connection.

Open **Clients** and select **T3 Code**, **Solenta**, **Codex** or **Claude Code**. Use **Launch** to start a detected client, **Open executable…** for a trusted portable copy, or **Download page** to visit the publisher. Kazeni remembers a selected portable executable until Mission Control closes. Use **Refresh detection** after installing a client. Kazeni checks the XDG application directories, known executable names on the host's PATH and `~/solenta/solenta`.

1. Select an open manual coding session and choose **Configure MCP**, or use **New coding session…** to review the VM name and time limit before launching it for the selected client.
2. Review the configuration. Guest keyboard and mouse tools and project-wide read-only CI are both opt-in. Choose **Test local MCP** to start the exported commands directly, perform a local MCP handshake and verify that the coding server lists only the selected session. The check verifies the exported tool permissions and includes the read-only CI server when selected. The check uses no model credentials or guest commands.
3. Use **Copy configuration** or **Save JSON…** (**Save TOML…** for Codex) to prepare the settings for manual entry in the client. Launch the client from the dialog if it is closed. **Copy starter prompt** copies a verification prompt for the selected task. Paste it into the client after setting up MCP.

The local check reports the VM state at the time of the test. Wait until it is running before invoking guest tools. Verify the client itself by running the starter prompt in a new agent session or thread.

Use **Manage session** to review work and finish with a patch. **Cancel VM…** ends guest access and discards unexported changes after confirmation. To disconnect one client and keep the VM running, disable or remove its MCP entries in that client. The optional CI server has a separate lifetime and must also be removed in the client.

## Export from the CLI

From the Kazeni checkout, replace the repository path and `TASK_ID` in the following commands. Use the same `--state-dir` as Mission Control if you chose a custom state directory.

```sh
python3 -m kazeni --repo /path/to/project clients t3 TASK_ID
python3 -m kazeni --repo /path/to/project clients solenta TASK_ID
python3 -m kazeni --repo /path/to/project clients codex TASK_ID
python3 -m kazeni --repo /path/to/project clients claude TASK_ID
```

Add `--allow-input` to expose Kazeni keyboard and mouse tools. Add `--with-ci` to include a separate read-only `kazeni-ci` server for workflow planning, run status, logs and artifacts in this repository. Leave CI disconnected if the client should only see the task. The export prints settings without installing a client, editing its configuration, or starting a model session.

## T3 Code

In **Settings → Tools**, select the intended project and add a local command server named `kazeni`. Use the exported `command` and `args` values. If you edit the T3 Code settings file, merge the exported entries into the project's `mcpServers` under `projectSettingsOverrides` for its project ID. The top-level `mcpServers` setting applies to the whole environment. Start a new agent session using an MCP-capable provider such as Claude or Codex. [T3 Code tool settings](https://github.com/pingdotgg/t3code/blob/main/docs/user/tools.md)

The separate [compute pool connection](compute-pool.md#use-a-project-scoped-mcp-client) offers placement previews. Enable task tools explicitly to submit work, check progress, request cancellation and fetch a verified patch.

## Solenta

Open **Settings → Skills & MCP**, find **MCP servers**, and add a local command server for each entry in the export. Enter its name and command and paste `args` as a JSON array, including the brackets. Review and trust the local command in Solenta, then start a local thread with an MCP-capable provider such as Claude or Codex. [Solenta MCP settings](https://solenta.app/docs/skills)

## Codex CLI

Install [Codex](https://developers.openai.com/codex/cli/) on the host. **Launch** opens the CLI in a terminal in your home directory. Sign in there. Review [Codex MCP settings](https://developers.openai.com/codex/mcp/) and merge just the exported TOML tables into your private config. The default is ~/.codex/config.toml. Replace any previous Kazeni entries without duplicating them. These user settings affect other projects too. Restart Codex and check /mcp. Remove the tables after the session.

## Claude Code

Install [Claude Code](https://code.claude.com/docs/en/setup) on the host. **Launch** opens the CLI for sign-in. Save the JSON in a private location outside the project. Start a new session from a trusted directory with the [MCP configuration](https://code.claude.com/docs/en/mcp).

    claude --strict-mcp-config --mcp-config /absolute/path/kazeni-mcp.json

Check /mcp before sending the prompt. The strict option limits the MCP servers for this invocation. The client's built-in tools still have their own permissions. Close the session and delete the exported file when finished.

## Verify and disconnect

Ask the client to call `list_tasks` and confirm it returns the intended ID. Once the guest is running, ask it to call `guest_exec` with `git status --short` before assigning work. If CI was enabled, `ci_list` lists the repository's recorded runs.

Have the client use Kazeni's tools for project files, tests and patch export. Disable unrelated host shell and file tools in the client wherever supported. Only use clients trusted with the repository contents, screenshots and command output, and approve host actions separately if the client offers them. The MCP connection scopes Kazeni tools. Each client's own local tooling and worktree behavior remain under that client's controls.

Finish or cancel the task in Mission Control, then remove or disable the temporary MCP entries in the client. A later coding VM needs a fresh export with its own task ID.
