# Independent CI and Forgejo

[Specification index](../README.md) · [Runtime](architecture.md) · [Security](security.md)

The local CI API and job services inside worker VMs need no [Kazeni firewall exception](settings.md#firewall). For CI over a [registered peer](distributed.md), allow the worker's [peer listener](peers.md) if the firewall is on.

## Edit a workflow

Choose **Edit workflows** from the command palette or press **Ctrl+E** in the CI window. The [visual editor](editor.md) validates drafts and saves them in the project working tree. Review and commit the workflow before planning a run at that revision.

## Inspect a failed job

Choose **Review failure…** in the CI window or Studio Fleet to see the failing step, recognized messages and an excerpt of saved output. [Open a source location in Studio](ci-diagnostics.md) to investigate. The file comes from the current checkout.

Choose **Review agent task…** in the diagnostics window to [prepare a repair](ci-repair.md). The launch form identifies the original revision and lets you edit the draft. The agent runs in its own Linux guest under the same [project quotas](scheduling.md) as other local jobs.

## Run CI in 0.62.0

This development preview runs native YAML workflows on a local Linux x86-64 KVM host. It uses OVMF, Git and QEMU with the [Kazeni 0.62.0 live image](live.md) for Linux jobs. The [Windows adapter](windows.md) requires a licensed, provisioned x64 qcow2 image that you [register](windows.md#manage-images) or name in `KAZENI_WINDOWS_IMAGE`. It passed a live trial on Windows Server 2022. A missing, changed or expired Windows image blocks a local mixed workflow before any jobs start. With per-job dispatch, each worker checks the requirements for its assigned platform. No accounts or external scheduler are needed. Install PyYAML 6 for the system Python, or run `make mission-setup` and use `out/mission-venv/bin/python` in the commands below.

**From Mission Control**, open **Continuous integration**, select a committed workflow filename and Git ref, then choose **Plan workflow**. Review the resolved commit, dependencies, commands and declared exports. **Run workflow** launches a detached coordinator. You can close the window and reopen the same project to see results. Choose a job to follow live step logs or save a verified artifact to a new file.

**From the Kazeni source tree**, use this sequence. The default workflow is [verify.yml](../.kazeni/workflows/verify.yml). It checks Python and shell syntax, then runs the guest report tests in a second VM. This offline example is separate from the project's full test suite, `make test`.

```sh
python3 -m kazeni ci plan verify.yml --ref HEAD
python3 -m kazeni ci run verify.yml --ref HEAD
python3 -m kazeni ci list
python3 -m kazeni ci status RUN_ID
python3 -m kazeni ci logs RUN_ID --job guest --follow
python3 -m kazeni ci artifact RUN_ID guest guest-tests.txt --output /tmp/guest-tests.txt
python3 -m kazeni ci retry RUN_ID
python3 -m kazeni ci retry RUN_ID --failed
```

For another repository use `python3 -m kazeni --repo /path/to/checkout ci run`. The foreground command emits JSON updates with a run ID. It exits zero on success and nonzero on failure or cancellation. In another terminal, `ci wait RUN_ID` waits for the final outcome and `ci cancel RUN_ID` requests cancellation of active and pending jobs. Ctrl+C also cancels a foreground run. A retry creates a new run from the original source and workflow commits. It reruns every job locally and never republishes a Forgejo status.

### Retry only what failed

`ci retry RUN_ID --failed`, or **Retry failed** in the CI window, reuses the successful jobs of a finished run and runs its failed, skipped, cancelled and expired jobs again. The new run uses the same commit and workflow. The retry is refused if the workflow digest, the dependency pins or the digest of a runner or container image that will be used again has changed, or if no job failed.

Jobs that came after a failure run again too, even if they succeeded, for example a cleanup job with `if: always()`. A job that was skipped because of its condition is decided again. Reused jobs keep their [outputs](workflows.md#pass-values-between-jobs).

Reused jobs keep their logs and artifacts, and jobs that run again can use those artifacts as [inputs](workflows.md#pass-files-between-jobs). The new run records in `reused_from` which run executed each reused job. Kazeni verifies every artifact of a reused job first. If [retention](retention.md) has removed one, the retry says so and starts nothing. Retry the whole run instead. While the new run keeps its outputs, retention also keeps the outputs it reuses.

Try the [offline matrix](../.kazeni/workflows/matrix.yml) with `python3 -m kazeni ci run matrix.yml`. See [matrix syntax and GitHub Actions analysis](workflows.md) for multi-platform examples. Run `python3 -m kazeni ci import ci.yml` to translate a committed `.github/workflows/ci.yml` into a native workflow. The [compatibility report](actions-compatibility.md) lists what is supported. Run `python3 -m kazeni ci analyze ci.yml --ref HEAD` to inspect the file without translating it.

For automation, `python3 -m kazeni ci api` serves HTTP over an owner-only Unix socket. `python3 -m kazeni ci mcp` serves MCP over stdio. Both default to read-only. See [CI interfaces](ci-api.md) for commands, permissions and examples.

To run a workflow on another registered machine, use `python3 -m kazeni ci dispatch`. It is opt-in, and the worker must grant inbound CI explicitly. For per-job scheduling, add `--distributed --ref FULL_COMMIT_SHA` and grant that commit on each eligible worker. See [Dispatch CI to registered workers](distributed.md).

### Workflow format

Commit a file such as `.kazeni/workflows/verify.yml` to the project. This example uses only commands available in the offline guest.

```yaml
version: 1
name: Verify
triggers: [manual, push, pull_request]
jobs:
  check:
    runs_on: linux-x64
    timeout_minutes: 15
    steps:
      - name: Check committed documentation
        run: test -s README.md
      - run: sha256sum README.md > checksum.txt
    artifacts:
      - name: checksum
        path: checksum.txt
  review:
    needs: [check]
    runs_on: linux-x64
    steps:
      - run: git ls-files
```

- **Planning** reads the workflow from a regular Git blob. Keep files under 128 KiB. Quote YAML scalar strings such as `run: 'true'`. Unknown fields, duplicate keys, aliases, explicit tags, expressions outside [the supported places](workflows.md#use-expressions), cycles and unsupported platforms fail validation. Up to 32 expanded jobs, 32 steps and 32 named files per job are supported.
- **Execution** starts ready jobs concurrently subject to the [shared VM budget](mission.md#local-capacity). Each job runs in its own offline VM without host mounts, interactive control or injected secrets. It receives a Git archive of the exact source commit. Normal Git archive rules apply, including export exclusions. Linux creates a fresh guest Git history and runs Bash with `-eo pipefail`. Windows uses PowerShell in the extracted tree. Steps run in separate processes in the same checkout. A failed step fails the job and skips its dependent jobs, unless [their condition](workflows.md#run-jobs-under-a-condition) lets them run. Later steps run only if they [ask to run after a failure](workflows.md#control-individual-steps). Independent jobs continue. A dependency transfers files only through [declared inputs](workflows.md#pass-files-between-jobs) and values only through [declared outputs](workflows.md#pass-values-between-jobs).
- **Limits** include a 64 MiB source archive, 1 GiB of memory for the Git process that creates it, 12 KiB per command, and a combined output cap per step of 256 KiB on Linux or 32 KiB on Windows. The job deadline covers long-running steps, and a step can have a shorter limit of its own. Job deadlines start once all dependencies have ended and include queuing, boot and artifact collection. The default is 15 minutes, configurable from 1 to 60. A missing initial handshake can retry once within this deadline. Commands are never replayed automatically.
- **Evidence** includes both commit IDs, the resolved workflow and its SHA-256, the image digest for each platform and SHA-256 pins for approved inputs, job and step states, exit codes, declared job outputs, timestamps and artifact hashes. Only regular files under the guest checkout are eligible for export. Symlinks and directory exports are rejected. Limits are 32 MiB per file and 64 MiB per job. On Linux, files above 512 KiB travel over a temporary disk. A 32 MiB file took about a second in a trial. If the host has too little free space for that disk, or the ISO is older than this feature, they use the guest's control channel instead. Budget a few minutes of the job deadline for 64 MiB in that case. MCP downloads are limited to 1 MiB and transfers between workers to 4 MiB. A failed export fails the job. Download verifies the digest before writing and refuses existing paths. Treat all output as untrusted.
- **Retention** uses the owner's private Kazeni state directory, indexed by repository path. Open **Continuous integration → Retention** to preview disk savings and opt in to [CI retention](retention.md) for completed local logs and artifacts. The guest is destroyed. Reading an interrupted run requests cleanup for outstanding workers. Detached workers also enforce their own leases. Raw workflow commands are retained. The log filter masks common credential assignments and removes control characters, but cannot detect every sensitive value. Keep secrets out of the workflow and repository.

### Supply dependencies to offline jobs

A job can request `dependencies: [example.txt]` and read `.kazeni-deps/example.txt` in its checkout. Reserve that directory for Kazeni. The guest receives a disposable copy. It cannot update the host cache. A job can read and export any requested input, so keep secrets out of the policy and limit each policy to files all workflows using it may access.

Set `KAZENI_CI_POLICY` to an absolute path outside the repository. Use a private, owner-controlled directory and a regular JSON file with mode `0600`. For example, put the bytes from `printf 'example\n'` in `/srv/kazeni/inputs/example.txt` and use this policy.

```json
{
  "allow_downloads": false,
  "dependencies": {
    "example.txt": {
      "path": "/srv/kazeni/inputs/example.txt",
      "sha256": "13550350a8681c84c861aac2e5b440161c2b33a3e4f302ac680ca5b686de48de"
    }
  }
}
```

On a cache miss the host can read an absolute local file outside the repository. For a remote input, replace `path` with an exact owner-approved HTTPS `url`, pin the expected SHA-256 and explicitly enable `allow_downloads`. The client disables redirects and proxies. Choose trusted destinations and omit credentials. A digest alone requires a warm cache. Workflows cannot specify URLs, change pins or grant themselves network access.

The host resolves inputs before creating the run. The private `ci-cache` in the Kazeni state directory is keyed by digest. Kazeni verifies every hit and rechecks the bytes before VM launch. Delete a corrupt entry to repopulate it. Limits are 16 names per job, 8 MiB per file and 32 MiB across distinct input names in a workflow. A retry rejects changed dependency pins. Start a new run to use updated inputs.

### Manage caches

Jobs can [keep files between runs](workflows.md#keep-files-between-runs). The entries are private files in the project's state directory.

```sh
python3 -m kazeni ci caches list
python3 -m kazeni ci caches show ENTRY_ID
python3 -m kazeni ci caches remove ENTRY_ID
python3 -m kazeni ci caches clear
```

`list` prints every entry with its key, platform, paths, commit, size, last use and whether a queued or running job uses it, followed by the total and the limits. `show` and `remove` also accept the first 6 or more characters of an ID. Entries in use are kept: `remove` refuses them and `clear` counts them in `in_use`. A `clear` cannot be undone. The next runs start without a cache.

[HTTP and MCP clients](ci-api.md) can list entries but not remove them. [`storage status`](storage.md) counts them under `cache`, and the cleanup policy can remove those that were not used for its minimum age. These are not the [approved dependencies](#supply-dependencies-to-offline-jobs) or the [remote artifact cache](artifact-cache.md).

### Approve container images

[Service containers](workflows.md#run-service-containers) and [jobs in a container](workflows.md#run-the-steps-in-a-container) run only from images that you added for the project. Workflows, agents, HTTP and MCP cannot add, replace or remove one.

```sh
python3 -m kazeni ci containers pull postgres:17-alpine
python3 -m kazeni ci containers add my-service:1 ./my-service.tar
python3 -m kazeni ci containers list
python3 -m kazeni ci containers show postgres:17-alpine
python3 -m kazeni ci containers remove postgres:17-alpine
```

- `pull` downloads the Linux x86-64 version of a public image over HTTPS. It uses anonymous access, so a private image has to come from a file. It sends no account and contacts only the registry, the token service that it names and the storage hosts to which it redirects. Those other hosts must be on the public internet.
- `add` reads an uncompressed file from `docker save` or another archive with an OCI image layout. If the file contains several images, the reference has to match one of them.
- Kazeni checks the SHA-256 of the manifest, the configuration and every layer when it stores them and again before each job. An image can have 128 layers and 4 GiB. A project can have 64 images.
- Each run records the digest of every image it uses. A queued job starts only with that digest. Running `pull` again can move a tag such as `17-alpine` to a newer image. A retry of failed jobs is then refused.
- Images that an unfinished run uses are never removed. After `remove` or a replacement, layers that are still in use stay until the next change or a [storage cleanup](storage.md).

Approving an image lets its code run inside offline job guests. It does not run on the host.

### Disk space for Linux jobs

Each Linux job has a new 16 GiB disk for its checkout, its home directory `~` and its containers. The disk is sparse, so it uses host space only for what the job writes, and deleting files in the guest gives the space back. It is removed with the guest. The rest of the guest's file system, including `/tmp`, is in memory, so files there leave less memory for steps and services. Write large files to the checkout or `~`.

A Linux job waits until the host has 17 GiB free, plus the size of its container images, after subtracting what running Linux jobs may still write to their disks. What a running Windows job may still write is not reserved. Automatic [storage cleanup](storage.md), if you enabled it, makes room for a waiting job. If other programs then fill the host disk, Kazeni stops the job with an explanation when less than 256 MiB are left.

### Container start time

A [job in a container](workflows.md#run-the-steps-in-a-container) unpacks its image for every run, after its guest has started. On 24 December 2026 a live trial measured these times on one host with the 0.49.1 image, with up to two guests at a time:

| Image | Download | Unpacking | From the start of the guest to the first step |
| --- | --- | --- | --- |
| `alpine:3.22` | 4 MB | 1 to 2 seconds | 34 to 39 seconds |
| `node:22-bookworm` | 409 MB | 23 to 32 seconds | 56 to 64 seconds |

About 30 seconds of the last column are the start of the guest. A job without a container reached its first step after 29 seconds. Creating the container then takes about 1 second. A busy host needs longer. A smaller image, such as a `-slim` or `-alpine` variant, starts sooner.

Unpacked, `node:22-bookworm` takes 1.2 GB of the job's 16 GiB disk. The disk file on the host grew to 1.8 GB while the guest unpacked it. The guest had 1.9 GB of free memory before the first step, about 20 MB less than a job without a container. The largest image that Kazeni accepts, 4 GiB, has not been tried.

### Connect a Forgejo relay

First [configure a webhook](forgejo.md). Use a trusted relay to save the exact request body and headers outside the repository. Maintain a local mirror using your own trusted sync process. Make the exact event commit available before dispatch. The relay supplies `KAZENI_FORGEJO_SECRET` and, for opt-in reporting, `KAZENI_FORGEJO_TOKEN` through its protected environment.

```sh
python3 -m kazeni --repo /srv/mirrors/demo.git ci forgejo verify.yml \
  --repository team/demo --workflow-ref refs/heads/main \
  --headers /run/relay/headers.json --body /run/relay/body \
  --report-url https://forge.example.org
```

Choose the trusted workflow ref and repository allowlist outside the event. A protected branch or pinned policy commit controls the checks even when the pull request changes its own workflow. Kazeni verifies the signature and repository, resolves the event SHA locally and deduplicates both the delivery ID and the raw payload. The CLI ignores authentic non-triggering events. It uses no payload-supplied URLs. Omit `--report-url` for offline operation. Reporting publishes a pending and then final commit status. A delivery claim is persistent even when reporting or execution fails. Check the CLI exit code and run history before requesting a fresh delivery. The connector does not merge or deploy.

### Validation and remaining work

Use `make ci-live-test` to test two real guests, a step longer than 20 seconds, live output, a dirty host checkout, a binary artifact and cleanup. Use `make ci-matrix-live-test` for concurrent Linux jobs, cached inputs, HTTP submission and MCP artifact download. Use `make ci-workflow-live-test` for environment variables, step options, 32 MiB job inputs, cancellation and a retry of failed jobs. It adds Windows jobs when `KAZENI_WINDOWS_IMAGE` is set. Use `make ci-values-live-test` for outputs, variables, conditions and an imported GitHub workflow on Linux and, with the same variable, Windows. It passed on both on 24 December 2026. Use `make ci-cache-live-test` for shared caches on Linux and, with the same variable, Windows. It needs 12 GiB of free disk space. Use `make ci-container-live-test` for jobs in containers: Node.js, an image without Bash, a service, time limits, a cache and artifacts. It downloads four images from Docker Hub, about 530 MB. Use `make ci-services-live-test` for PostgreSQL and Redis services, a full job disk, failing services and a patch check. It downloads both images from Docker Hub. `make forgejo-live-test FORGEJO=/absolute/path/to/forgejo` starts a temporary loopback-only instance and relay, creates a pull request, verifies its head in a VM, checks both statuses and replays the delivery. This test was exercised with Forgejo 15.0.14. These commands need KVM, the ISO and the environment from `make mission-setup`.

On Linux with PowerShell 7 available as `pwsh`, run `python3 scripts/check-powershell.py` to check the script parser, step wrapper, artifact protocol and input placement. This check uses a temporary Linux directory and leaves the Windows boot, guest service, archive extraction and command redirection for a provisioned VM.

macOS runners, action execution and debugging snapshots remain planned. The rest of this document describes the target platform.

## Product contract

Run a committed Git revision on one machine or a fleet without GitHub credentials, a hosted scheduler or a required Forgejo instance. Keep the revision, resolved workflow, toolchain, image digest, runner platform and output hashes with the run. The same run ID works in the GUI, CLI, HTTP API and MCP tools.

Forgejo supplies self-hosted Git, issues, pull requests, code review and releases. An optional connector verifies signed webhooks, deduplicates deliveries, fetches the exact commit and posts checks against that commit. Reject a stale merge decision if the head changes. Use separate credentials for reporting, merging and deployment.

[Forgejo Actions](https://forgejo.org/docs/latest/admin/actions/) can coexist as a migration option. Its [documented differences from GitHub Actions](https://forgejo.org/docs/latest/user/actions/github-actions/) make compatibility an explicit engineering workstream. Designate one engine per trigger to prevent double runs.

## Proposed native workflow

Store workflows in `.kazeni/workflows/`. This illustrative document assumes the project defines pinned Linux and Windows images with Git and Node tooling. Each job receives its own checkout of the same commit.

```yaml
version: 1
name: verify
triggers: [manual, push, pull_request]
jobs:
  test:
    matrix:
      os: [linux-x64, windows-x64]
    runs_on: "${{ matrix.os }}"
    timeout_minutes: 20
    steps:
      - run: npm ci
      - run: npm test
      - run: npm run build
    artifacts:
      - path: dist/
        name: "build-${{ matrix.os }}"
  report:
    needs: [test]
    runs_on: linux-x64
    steps:
      - run: node scripts/report.mjs
```

The report job waits for both test jobs to pass. Artifacts move only through explicit inputs. The example uses shell commands and assumes dependencies can be fetched or are available in a local cache.

1. Parse the workflow without running repository code. Validate types, graph cycles, limits and requested permissions. Resolve the matrix and immutable dependencies. Show the execution plan before a manual run.
2. Schedule jobs on clean environments with platform-specific shells. Steps in one job share the working directory. Jobs get isolated networks and storage. Services follow job lifetime.
3. Stream redacted output and structured test results. Enforce timeouts, cancellation, retry policy and concurrency limits. Record skipped and cancelled checks separately from passes.
4. Save artifacts, test reports, screenshots, coverage and provenance according to retention settings. Release environments even when an upload fails. Report the export failure and retry from protected storage.
5. Offer `kazeni ci run --ref HEAD`, `kazeni ci logs RUN`, `kazeni ci retry RUN --failed` and `kazeni ci debug RUN --job JOB`. Include equivalent status, wait, cancel, download and inspect operations in the service API.

## Platform targets

| Target | Execution | Required proof |
| --- | --- | --- |
| Arch, Ubuntu, Debian, Fedora and Alpine | Isolated Linux guest, with optional containers inside | Validate libc, architecture, toolchains and requested services |
| Windows desktop and Server | User-provided licensed VM image or authorised native Windows worker | Run PowerShell and native installers. Verify interactive desktop capability separately |
| macOS | Authorised Mac worker or suitable hosted Mac capacity | Check OS, architecture, developer tools and signing policy |
| ARM64, GPU and Android | Later native, accelerated or explicitly labelled emulated workers | Record real capabilities, driver versions and device availability |

Publish an image catalogue with exact versions and support windows. Resolve moving labels to a digest at planning time. Never substitute a different OS when a worker is unavailable. Queue with an explanation or fail on a configured deadline.

## GitHub Actions compatibility programme

The [compatibility report](actions-compatibility.md) lists what `ci import` translates today. The rest of this section describes the target.

Full workflow coverage is the long-term goal. Track it against [workflow syntax](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax) and a versioned test corpus. For each feature publish one status among native, translated, requires integration and unsupported. All entries start unverified.

| Area | Acceptance fixture |
| --- | --- |
| Events and scheduling | Push, PR, tag, branch and path filters, cron, manual inputs, concurrency and cancellation |
| Workflow semantics | Expressions, contexts, environment precedence, outputs, conditionals, services, matrix include/exclude, fail-fast and dependencies |
| Reuse | Local and remote actions, composite steps, JavaScript and container actions, reusable workflows and pinned mirrors |
| Data | Caches, test reports, artifacts, output files, summaries, annotations, retention and restore keys |
| Security and deployment | Scoped permissions, environments, manual gates, secret masking, federated identity and protected releases |
| Provider-specific behaviour | Identify actions requiring GitHub APIs, event payloads, hosted images or service tokens. Document substitutes and remaining gaps |

Import existing workflow files without changing them. Generate a compatibility report with file, location, impact and suggested remedy. Fail planning for unsupported required behaviour. Provide a report-only mode for migrations. For offline execution, resolve actions and toolchains against a local mirror and list missing downloads. Do not silently contact GitHub.

## A failed job becomes a debugging session

Default to rebuilding the failed job from its manifest in a clean guest. If a project explicitly requests exact-state debugging, capture an encrypted, short-lived failure snapshot only for eligible jobs. Exclude protected deployments and jobs containing secrets. Stop and destroy the original guest. Restore the snapshot into a separate restricted session with new credentials, a visible expiry and no publishing rights.

A developer can attach a terminal or desktop, delegate diagnosis, inspect the patch and request another clean run. Record who viewed or controlled the session. A debugging session cannot produce the passing release check.

## Trust boundaries

Follow the [Forgejo runner security guidance](https://forgejo.org/docs/latest/admin/actions/security/) when operating that integration. Isolate untrusted contributions from protected workers, credentials, writable trusted caches and release networks. Pin external actions, verify their sources and keep approving policy outside pull-request control. Mark externally supplied artifacts as untrusted. Signing and deployment consume verified artifacts by digest under independent policy.
