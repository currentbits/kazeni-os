# Live objective publication trials

The trial script calls the objective publication adapter used by Kazeni. The write modes build a one-file commit in a temporary checkout, prepare a review fingerprint, authorize that fingerprint for the disposable trial, publish a branch and pull request, then query the provider to verify the result.

## Forgejo

Use a trusted local Forgejo binary with Git, OpenSSL and Python 3 installed.

```sh
python3 scripts/publication-test.py forgejo --binary /path/to/forgejo
```

The script initializes a temporary SQLite-backed Forgejo, listens on an ephemeral loopback HTTPS port, trusts only a trial certificate for its requests and creates a short-lived trial user and repository token. It checks the branch, reviewed tree, single parent, original base position and open pull request. The script stops the server and deletes its data on exit.

Forgejo 17.0.4 passed the trial using the objective adapter. It created pull request #1 with the expected branch, tree and parent.

## GitHub

Read public repository metadata and verify the configured base branch and its commit through the GitHub objective adapter. Omit `--base` to use the repository's default branch. The read-only trial uses anonymous GitHub API requests.

```sh
python3 scripts/publication-test.py github OWNER/REPO --base main
```

On 22 December 2026 the read-only trial verified `octocat/Hello-World` on GitHub, including the default branch and its commit `7fd1a60b01f91b314f59955a4e4d4e80d8edf11d`. That run did not write to GitHub.

On the same day a write trial used a new private repository created for this purpose. The adapter opened pull request #1 from a generated `kazeni/objective-` branch. The script then read the branch back from GitHub and confirmed the reviewed tree, the single parent and the open pull request. It authorized the fixed trial fingerprint itself. The browser approval screens use the same adapter and were not part of this run.

For a write trial, use a dedicated disposable repository and a local checkout that contains its current base commit. The following command prompts for a token with repository contents and pull request write permissions. The script adds a trial file on a generated objective branch and opens a pull request. The branch and pull request remain in the disposable repository after the run.

```sh
python3 scripts/publication-test.py github OWNER/DISPOSABLE-REPO --base main \
  --write-pr --checkout /path/to/disposable-checkout
```
