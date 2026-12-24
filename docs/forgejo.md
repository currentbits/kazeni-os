# Forgejo connector

[Documentation](README.md) · [CI and Forgejo](ci.md) · [Security](security.md)

**Kazeni CI 0.8.0 · Development preview.** `kazeni/forgejo.py` is the optional connector between a self-hosted [Forgejo](https://forgejo.org/docs/latest/user/webhooks/) instance and Kazeni CI. It authenticates saved webhook deliveries, records each delivery once and, if the owner opts in, posts commit statuses. It uses only the Python standard library. Command-line use is described in [CI and Forgejo](ci.md).

## What it does and does not do

- **No listener.** Kazeni never opens a port for webhooks. A trusted relay saves the request headers as a JSON object and the request body as a separate file, byte for byte. The CI command reads those files.
- **No network calls by default.** Importing the module, verifying a delivery and claiming it are all offline. The only network call is `post_status`, and it runs only when the owner configures a Forgejo URL and token. Unit tests use a loopback fake. An opt-in integration test runs a real local Forgejo instance.
- **No fetches based on the payload.** The connector returns a repository name, a delivery ID and a full commit hash. The CI engine resolves that exact commit in a trusted local mirror and ignores URLs in the payload.

## Supported triggers

| Forgejo event | Runs when | Commit used | `ref` returned |
| --- | --- | --- | --- |
| `push` | A branch is created or updated (`refs/heads/…`) | `after` | The pushed branch ref |
| `pull_request` | Action is `opened`, `reopened` or `synchronized` | `pull_request.head.sha` | `refs/pull/<number>/head` |

Commit hashes must be full SHA-1 (40 hex) or SHA-256 (64 hex) object names in lowercase. Abbreviated or all-zero hashes are rejected.

Authentic deliveries that do not request a run raise `forgejo.Ignored`, a subclass of `ValueError`. These include ping, tag pushes, branch deletions, and closed, edited, labelled or review events on pull requests. Callers can acknowledge them without running anything. Every other `ValueError` means the delivery was rejected.

For pull requests, `fork` is `True` when the head repository differs from the allowlisted repository, or when the head repository no longer exists. Run untrusted fork heads on isolated workers with no protected credentials, as described in [Trust boundaries](ci.md#trust-boundaries).

## Configure the webhook in Forgejo

1. In the repository, open **Settings → Webhooks → Add webhook → Forgejo**.
2. Set **POST content type** to `application/json`. Form-encoded deliveries are rejected.
3. Generate a random secret of at least 16 bytes (32 or more recommended) and enter it as the webhook **Secret**. Pass the same value to the relay through its protected environment.
4. Choose **Custom events** and enable **Push** and **Pull request** (the pull request events for opening, reopening and synchronising).
5. Point the webhook at the owner's relay.

Choose one engine per trigger. If Forgejo Actions also runs for the repository, disable the matching Actions workflow triggers to avoid double runs.

## Interface

```python
from kazeni import forgejo

body, headers = forgejo.read_delivery(headers_file, body_file)    # size-limited
event = forgejo.verify(body, headers, secret, "owner/repo")       # ValueError / Ignored
if forgejo.claim(private_dir, event):                             # True only the first time
    ...  # CI engine resolves event["commit"] in the trusted mirror and runs it
    forgejo.post_status(base_url, token, event, "success", "3 jobs passed")  # opt-in
```

**`verify(body: bytes, headers: dict, secret: bytes, repository: str) -> dict`**

Returns `{"event", "commit", "delivery", "repository", "ref", "fork"}`. `event` is `push` or `pull_request`, `delivery` is the lowercase delivery UUID and `repository` is the configured `owner/name`.

1. The body is limited to 10 MiB, and the secret must be at least 16 bytes.
2. Header names are matched case-insensitively. A header that appears twice with different values is rejected.
3. The signature is checked first. `X-Forgejo-Signature` and `X-Gitea-Signature` must contain the lowercase hex HMAC-SHA256 of the exact body bytes, computed with `hmac` and `hashlib` and compared with `hmac.compare_digest`. Every signature header present must match, and GitHub-style `X-Hub-Signature-256` is not accepted on its own.
4. The `Event` and `Delivery` headers from the Forgejo and Gitea variants must agree.
5. The body is parsed as strict UTF-8 JSON. Duplicate keys and `NaN` or `Infinity` are rejected.
6. `repository.full_name` must match the allowlisted repository, compared case-insensitively as Forgejo does. For pull requests, the base repository must match too.

**`claim(directory: Path, event: dict) -> bool`**

Returns `True` when the delivery is new and `False` when it was already recorded. If the directory is missing it is created with mode `0700`, but its parent must exist. Symbolic links, directories owned by another user and directories with group or other permissions are refused with `OSError`.

Each record is written in full and `fsync`ed to a temporary file, then published as `<delivery>.json` (mode `0600`) by an atomic hard link. A crash therefore leaves either no record or a complete one, and when claims race only one can win. Each record stores the event, commit, delivery, repository and claim time.

**`post_status(base_url: str, token: str, event: dict, state: str, description: str, *, context="kazeni-ci", target_url=None) -> int`**

Sends `POST <base_url>/api/v1/repos/<owner>/<repo>/statuses/<commit>` with `Authorization: token <token>` and returns the HTTP status.

- `state` must be `pending`, `success`, `failure` or `error`.
- `base_url` is the owner-configured instance root and may include a subpath. It must use HTTPS with certificate verification. Plain HTTP is allowed only for a literal loopback IP such as `127.0.0.1` or `[::1]`; hostnames like `localhost` are refused. Credentials, query strings and fragments are rejected.
- Redirects are never followed, and proxy settings from the environment are ignored. The request times out after 15 seconds.
- Control characters are removed from the description, which is capped at 140 characters. A description containing the token is refused.
- On failure it raises `OSError` with only the HTTP status code or the error class name. The server's response body, the request URL details and the token are never included, and exception chaining is suppressed.

Use a Forgejo token for reporting only, with the narrowest scope that allows writing commit statuses (`write:repository`) on this repository, ideally from a dedicated bot account. Use separate credentials for merging and deployment.

## Security notes

- A valid signature authenticates the payload from a holder of the shared secret. Treat the pull request as untrusted.
- The connector claims each delivery ID once. The CLI also records a digest of the signed body, since the ID comes from a header. A new delivery with different payload bytes can still trigger another run for the same commit.
- Error messages never echo the secret, signatures, token, payload contents or server responses.
- Keep the delivery directory, secret and token outside repository checkouts and guest-visible storage.

## Limitations

- The connector recognises only the `push` and `pull_request` triggers listed above. Tags, scheduled events, comments and review events are ignored.
- The connector does not check the commit against Forgejo's current pull request head. Before reporting a merge decision, the engine must re-check the head as described in [CI and Forgejo](ci.md#product-contract).
- Statuses are reported with the commit status API. Forgejo Actions check runs are not used.
- Claim records are never pruned automatically. Removing old records lets an old delivery be accepted again.
- A local integration test verified a same-repository pull request, status reporting and duplicate suppression on Forgejo 15.0.14. Fork events and other server versions need further live testing.
