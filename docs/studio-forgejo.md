# Studio Forgejo: from issue or pull request to an agent

Studio's **Forgejo** tab reads issues and pull requests from one repository you configure. It prepares a task brief for the selected item and, when you choose **Prepare agent…**, hands that brief to Mission Control's normal agent launcher. You can edit it there, and nothing starts until you authorize it. You can [create a pull request](#create-a-pull-request) on the same repository after reviewing the exact revisions, from an existing branch, from local commits or from a [completed agent export](#draft-a-pull-request-from-an-agent-export). For setup, storage and transport rules, see [Studio → Forgejo issues and pull requests](studio.md#forgejo-issues-and-pull-requests).

The 0.23 preview has offscreen tests for the panel, pagination, local filter, launch review and cancellation. The read-only client also passed a loopback test against Forgejo 17.0.4. Screen reader testing remains open.

## Workflow

1. Open **Studio → Forgejo** (**Ctrl+3**). Enter the address and `owner/name`, optionally add a read-only token, then choose **Load**. Studio makes no request before you choose **Load**.
2. Choose **Issues** or **Pull requests** and a state. Each change fetches the first page of 50 items.
3. If the summary says more items are available, choose **Load 50 more** below the list. New items are appended and duplicates are skipped. Your selection stays where it was. Studio stops after 20 pages (1,000 items). **Reload list** starts again from the first page.
4. Type in **Filter loaded items** to narrow the list by number, title, author, state or label. The filter only searches items Studio has already loaded and does not contact Forgejo.
5. Select an item. Choose **Load discussion** if the brief should include comments.
6. Open the **Task brief** tab and read the brief. Then choose one of the following actions.
   - choose **Copy task brief** to paste it yourself, or
   - choose **Prepare agent…** to open the agent launcher with the brief, a suggested title and the item's link filled in.
7. In the launcher, edit the title or prompt as needed, choose the model and workspace, then give final authorization. Mission Control attaches the item's reference and link to the session so they remain visible later.

**Prepare agent…** is disabled while a request is running, when no item is selected and in any window that does not handle agent requests. In such a window, use **Copy task brief** instead.

For issues, check that the selected checkout corresponds to the Forgejo repository. Studio does not infer a project from a remote URL. For pull requests, first check out the exact reviewed head commit in the local project. Studio refuses a missing or different head and never fetches a branch. It checks the local commit again at launch. Reload the item to check for newer changes on the server.

## Safeguards

- **Explicit action only.** Loading items or comments reads from Forgejo. Selecting, filtering and copying items never contacts the model. **Prepare agent…** opens a local review form. Only **Launch agent** authorizes the task.
- **Check the brief before review.** The launcher starts with the text shown in the Task brief tab. Before opening the launcher, Studio rebuilds the brief from the loaded item and compares it with the displayed text. If they differ, or the settings or item changed or a request is still running, Studio refuses, refreshes the view and asks you to review it again.
- **Stale replies cannot reach the brief.** Editing the address, repository or token clears the list. Replies to earlier requests are discarded.
- **Trusted links only.** The `url` is built from the address and repository you entered and the item's number. Studio never uses a link supplied by the server.
- **No token.** The token is never part of the request. If the brief contains the token, for example because someone pasted it into an issue, Studio refuses to send it.
- **Untrusted text stays quoted.** Titles, descriptions and comments are cleaned of control, bidirectional and zero-width characters and quoted in fenced blocks marked untrusted. The brief tells the agent to treat them as data. It also tells the agent not to change anything on Forgejo and not to fetch links from them. These rules reduce the risk of prompt injection but do not remove it. Review the brief before you authorize it.

## Create a pull request

Pull request publishing is the only Studio feature that writes to Forgejo. It is separate from the read-only flows above and needs its own write token for each action.

The 0.25 preview tested publishing from existing branches and local commits against Forgejo 17.0.4. Run `make studio-publish-live-test FORGEJO=/absolute/path/to/forgejo` to exercise publishing in a temporary local repository.

1. Choose **Load** in **Studio → Forgejo**. Then choose **New pull request…**. Opening the dialog sends nothing.
2. Choose the source:
   - **Existing branch on Forgejo** opens a pull request from a branch that already exists on the configured repository. Branches from forks (`user:branch`) are not offered.
   - **Local commits from this checkout** publishes local commits to a *new* branch on the configured repository and then opens the pull request.
3. Choose **Load branches**. Studio reads up to 500 branches using the optional read token from the Forgejo tab, plus the 40 most recent commits on the checkout's `HEAD`. Branch names outside the ordinary form (letters, digits, `.`, `_`, `/`, `-`) are hidden and counted.
4. Choose the base branch and either the head branch or the newest local commit and a new branch name. Then enter a title and an optional description.
5. Choose **Review…**. Studio reads the current branch heads and shows the review text: the address, repository, base branch and its commit, head branch and its commit or the local commits, every file change, the writes it will perform, and the exact title and description. For an existing branch, the review also lists up to 50 commits from Forgejo's comparison if the server provides one.
6. Enter a token with repository write access and choose **Create pull request** or **Publish and create pull request**. The token field is cleared when the action starts.
7. Studio shows the result with a link built from the configured address and the new number. **Open pull request** and **Copy link** use that link. The Forgejo tab also shows a confirmation. Choose **Reload list** to see the new pull request there.

### Draft a pull request from an agent export

1. Load your destination repository in **Studio → Forgejo**. In **Agents**, select a successfully completed managed session, open **Agent patch** and choose **Draft pull request…**.
2. Choose **Load branches**. Select a base branch on Forgejo that points to the exact commit the agent started from. Edit the new branch name, title and description. The initial title comes from the task name and the description includes the agent's final summary as reported, with any test claims attributed to the agent.
3. Choose **Review…**. The review shows the export, its SHA-256 digest, the destination, the branch to create, the prepared commit and the text to publish. Review the changes and edit the pull request text as needed, then review again.
4. Enter a one-use write token and choose **Publish and create pull request**. Studio checks the export and the remote branches again, publishes one commit on the new branch and creates the pull request.

Studio builds the commit in a temporary Git repository using the exported changes and the recorded session commit. It uses a Kazeni Studio commit identity and the approved pull request title as the commit message. Your current branch, index and working files are preserved, so you can publish an agent export while editing other changes. The export must be a nonempty UTF-8 text patch and its resulting files must satisfy the Forgejo file API limits below. A base branch that has advanced since the agent started requires a fresh export at the new base or the separate local-commit flow.

### How local commits are published

Studio never runs `git push` and never passes a credential to Git. Each local commit is replayed through Forgejo's file API (`POST /api/v1/repos/{owner}/{repo}/contents`). Studio reads the file contents from the local object store. The first request creates the new branch from the base branch. Each request carries the commit message and the author and committer names, addresses and dates. For updated and deleted files, the request also includes the expected previous blob ID, so Forgejo refuses a file that differs from what you reviewed.

After each commit, Studio requires Forgejo's tree ID to equal the local commit's tree ID and its parent to be the expected commit. The first parent must be the reviewed base head. Forgejo may assign new commit IDs, but the tree is identical byte for byte. If a tree or parent differs, Studio stops before creating the pull request. It then shows the commits Forgejo wrote so you can inspect or delete the branch.

Local publishing accepts only a series that Forgejo's file API can reproduce exactly:

- a linear run of at most 10 commits whose oldest parent is the current head of the remote base branch, which must be present in the checkout (Studio does not fetch);
- new, modified or deleted ordinary non-executable files (mode `100644`) with UTF-8 paths. Symbolic links, submodules, executable files and mode or type changes are refused. Push those with Git;
- at most 200 changed files and 4 MiB of file contents per commit, and UTF-8 commit messages of up to 16 KiB;
- no merge commits and no empty commits.

The local checkout, its index and its refs are never changed. Studio reads them with the same hardened Git runner as the [Git tab](studio-git.md): protocols are disabled, hooks are off and the owner's global configuration is ignored.

### Publishing safeguards

- **Review first, then authorize.** **Review…** sends only read requests. Any edit to the source, branches, title or description discards the review and clears the write token. Studio rebuilds the review text from the stored plan before writing and refuses if it differs from the text on screen.
- **Separate, single-use write token.** The write token has its own field and is never stored, put in the review, logged or reused by the read-only flows. It is cleared when an action starts, when the inputs change and when the dialog closes. It is sent only in the `Authorization` header to the configured host. The read token never authorizes a write.
- **One repository.** Base and head must be branches of the configured repository. Studio refuses requests to any other host, does not follow redirects and ignores environment proxies.
- **Fresh state before writing.** Just before the first write, Studio uses the write token to read the branch heads again. It refuses if the base or existing head moved, or if the new branch now exists. Review again in that case.
- **Token checks.** Studio refuses a title, description or commit message that contains the read or write token. The agent-export flow also checks the patch and the resulting changed files for these tokens.
- **Honest partial results.** Some failures leave the outcome unknown, such as a dropped connection, a server error or an unreadable successful response. In those cases, Studio says Forgejo may or may not have made the change and asks you to check before retrying. It never reports such a case as nothing done. If the branch was published but the pull request was not created, Studio says so. You can then create the pull request from that branch as an existing branch.
- **Head check.** Forgejo cannot make pull request creation conditional on a head commit. Studio checks the head right before the request and compares it with the head in Forgejo's answer. A mismatch is reported as a warning on the result.
- **Closing.** The dialog cannot be closed while a write is running, so the result is not lost.

## Interface

`kazeni.studio_forgejo_panel.ForgejoPanel` has the Qt signal `agent_requested = Signal(object)`. The signal carries a new plain `dict` built by `kazeni.studio_forgejo.agent_request`. All values are `str`, `int` or `bool`, so the dict can be stored as JSON as it is.

| Key | Type | Meaning |
|-----|------|---------|
| `version` | int | `1` |
| `source` | str | `"studio-forgejo"` |
| `kind` | str | `"issue"` or `"pull_request"` |
| `repository` | str | `owner/name` as you entered it |
| `number` | int | Issue or pull request number |
| `reference` | str | `owner/name#12` for an issue, `owner/name!4` for a pull request |
| `title` | str | Suggested task title, one line of at most 120 characters, such as `Fix owner/name#12: Crash on save` or `Review owner/name!4: Add retry` |
| `prompt` | str | The exact brief shown in the Task brief tab |
| `prompt_sha256` | str | Hex SHA-256 of `prompt` |
| `url` | str | Web link built from the trusted configuration |
| `base_url` | str | The normalized Forgejo address |
| `state` | str | `open`, `closed`, `merged`, `draft` or `unknown` at load time |
| `item_title` | str | The item's cleaned title (untrusted text) |
| `updated` | str | `YYYY-MM-DD` last update reported by Forgejo, or empty |
| `head_sha` | str | Pull request head commit, or empty |
| `discussion_included` | bool | Whether the brief includes the loaded discussion |

`kazeni.studio_forgejo.check_agent_request(request)` revalidates a request and returns a copy. Receivers should call it before using a request. It rejects missing or extra keys and wrong types, including a `bool` in place of an `int`. It also rejects a link not rebuilt from `base_url`, `repository`, `kind` and `number`, a title of more than one line or above the length limit, and a prompt that does not match its digest. After the owner edits the prompt in the launcher, the digest describes the original brief only. The session stores the approved prompt and a local source reference with the kind, link, item reference and pull request commit. The original request object is transient.

`ForgejoPanel.prepare_agent()` performs the click action. It returns the emitted dict, or `None` if nothing was emitted. `ForgejoPanel.agent_available()` reports whether something is connected to the signal.

`ForgejoPanel.pull_request_created = Signal(object)` carries the record from `kazeni.studio_forgejo_publish.result_record` after Forgejo reports a new pull request. `ForgejoPanel.publish_dialog()` returns a new `PublishDialog` for the loaded repository without showing it, or `None` before **Load**. `new_pull_request()` shows it modally. For a selected agent, `ForgejoPanel.agent_publish_dialog(mission, task_id)` builds the dialog and `new_agent_pull_request(mission, task_id)` shows it modally.

| Key | Type | Meaning |
|-----|------|---------|
| `version` | int | `1` |
| `source` | str | `"studio-forgejo-publish"` |
| `kind` | str | `"remote"` (existing branch), `"local"` (published local commits) or `"agent"` (completed managed export) |
| `base_url`, `repository` | str | The configured address and `owner/name` |
| `number` | int | The new pull request number |
| `url` | str | Link built from the configuration and `number` |
| `base`, `base_sha` | str | Base branch and the head commit that was reviewed |
| `head`, `head_sha` | str | Head branch and the head commit Forgejo reported |
| `local_commits`, `forgejo_commits` | list of str | For `local` and `agent`, the prepared commit IDs and the IDs Forgejo assigned, in order. The prepared agent commit exists only during review or publishing. |
| `warnings` | list of str | For example a head mismatch, or that Forgejo assigned new commit IDs |

`kazeni.studio_forgejo_publish` has no Qt dependency. `prepare_remote(client, base, head, title, body)` and `prepare_local(client, LocalReader(repo), base, new_branch, tip, title, body)` return a frozen `Plan` and send only GET requests. `review_text(plan)` is the text the owner reviews. `publish(plan, WriteClient(config, token), reader)` performs the writes. It raises `PublishError` when nothing was written and `PartialPublish`, with a `result`, when a write happened or may have happened. Forgejo API calls used: `GET branches`, `GET branches/{name}`, `GET compare/{base}...{head}`, `POST contents` and `POST pulls`. The token needs the `write:repository` scope.

`kazeni.studio_forgejo_agent` provides `open_draft(mission, task_id)`, `prepare_agent(client, mission, draft, base, branch, title, body)`, `review_text(plan, draft)` and `publish_agent(plan, WriteClient(config, token), mission)` for the agent export flow.

`studio_forgejo.ForgejoError` now has a `status` attribute with the HTTP status, or `None` if the server did not answer.

The client gained `Client.list_page(kind, state, page)`, which returns a `Page` with `items`, `more` and `total` (from `X-Total-Count`, if present). `Client.list()` still returns only the first page.

## Limitations

- The filter searches only loaded items. Studio does not search on the server.
- Up to 50 comments are loaded per item. Comment pagination, pull request diffs, reviews and CI statuses are not shown.
- `state`, `updated` and `head_sha` describe the item when it was loaded. Choose **Reload list** before preparing an agent for an item that may have changed.
- When an item moves between pages during **Load more**, Studio skips duplicates. An item that moved to an earlier page can be missed until you reload.
- The panel cannot comment on, label, close or merge items, or update an existing pull request.
- Pull request publishing does not support fork heads, drafts, reviewers, labels or milestones. Local publishing cannot reproduce executable files, symbolic links or submodules, and Forgejo assigns its own commit IDs (the trees match). Commit signatures are not carried over.

## Tests

```sh
QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python -m unittest tests.test_studio_forgejo tests.test_studio_forgejo_publish tests.test_studio_forgejo_agent tests.test_studio_agents -v
make studio-agent-live-test FORGEJO=/path/to/forgejo
```

The live test starts a temporary Forgejo instance, loads an issue and discussion with a read-only token, and approves an edited task through the offscreen Studio launcher. A scripted loopback model asks a question, receives the answer through Studio, requests one edit in a real KVM guest and finishes. The test checks the issue reference, token exclusion, guest cleanup and the unchanged checkout after declining the patch. It then approves the patch and exercises staging and committing inside the disposable checkout. It requires the built ISO and the Mission Control environment.
