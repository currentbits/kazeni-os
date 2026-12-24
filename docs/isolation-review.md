# Isolation review · December 2026

Two AI reviewers examined commit `e1167d4` separately, in their own checkouts and without seeing each other's results. Neither wrote the 0.47 changes. GPT-6.2 Sol covered the virtual machine boundary. Claude Opus 5.6 covered browsers, workers, controllers, repositories and publication. Both worked from the source and small local proofs. This is an internal review. It does not replace an audit by an outside security specialist, which Kazeni has not had. That commit belongs to the development history before the first public release.

The reviewers assumed a hostile guest with root access, a hostile client limited to one task, an invited browser user seeking more access, a hostile worker or controller, a hostile web page and a hostile repository.

## Findings

| Severity | Finding | Result in 0.47 |
| --- | --- | --- |
| High | QEMU ran with all of the owner's file and process access, so a QEMU flaw would expose the account | Contained. See [below](#guest-process-confinement) |
| Medium | A hostile CI guest reports its own step results, and a passing result can create a local branch | Labelled in the review and pull request draft. The limit remains. See [below](#what-a-passing-check-means) |
| Medium | Guest-driven writes to the host had no hard limit | QEMU has a per-file limit of 16 MiB on Linux desktops, and of 16 GiB for the disk of a Linux CI job, which is reserved before the job starts. A Windows overlay stops 1 GiB before the disk is full |
| Medium | A task client could read the token that controls its live desktop | Scoped status reports only whether someone has control |
| Medium | A published patch could add Forgejo or Gitea workflows that run before the pull request is reviewed | Verification refuses workflow and action directories for GitHub, Forgejo and Gitea |
| Low | A session client with write access could approve package installs | `package_decide` must be named with `--only` |
| Low | A CI worker could send terminal control codes or endless logs | Logs are cleaned, and their pages and total size are bounded |
| Low | A malformed CI worker reply could stop a distributed run | The reply is refused and only that job blocks |
| Low | A controller could create unlimited abandoned claims | At most 500 per controller, each expiring after a day |
| Low | Slow requests could hold every browser gateway slot | One deadline covers the headers and body |
| Note | The remote editor could open `.envrc`, `kubeconfig` and Terraform state | These names are private |

## Guest process confinement

A headless guest's QEMU process runs under [bubblewrap](https://github.com/containers/bubblewrap) in new user, mount, process, network and IPC namespaces with no capabilities. It can write to its own VM directory. It can read system libraries, the guest image and the firmware. The owner's home directory, other tasks, host processes, network and service sockets such as Docker are absent. QEMU's own system call filter also blocks starting programs and gaining privileges.

A rehearsal inside the Kazeni image found that the first version of this sandbox hid QEMU's firmware on Arch, so no guest could start there. The 0.47.0 image contains the fix.

The task status field `confinement` records what applied to each VM.

| Value | Meaning |
| --- | --- |
| `namespaces` | Bubblewrap, the system call filter and the file limit |
| `filter` | The system call filter and the file limit only |

Kazeni falls back to `filter` when bubblewrap is missing, when the kernel refuses unprivileged user namespaces, and for a guest opened in a window, which needs the owner's display. Install `bubblewrap` on a source checkout host. The Kazeni image includes it.

## Containers and the job disk

These were added after the review and have not been reviewed independently.

- **Approval.** Only the owner's command line can add a container image. `pull` accepts HTTPS only, ignores proxies, and sends its anonymous token to no host but the registry. Archives and registry answers count as untrusted. Kazeni limits their sizes, refuses links and unexpected layer types, stores content under its SHA-256 and never unpacks a layer on the host.
- **In the guest.** Podman runs the containers as the unprivileged `live` user. There is no container service with root rights, and no access to the host's Docker or Podman. The guest still has no network interface, so its containers have no outside network either.
- **No separation from the job.** A container is a convenience here. The boundary is the virtual machine. Steps can inspect, change and stop the services, and a hostile image can affect the result of its own job.
- **Jobs in a container.** The steps run through the same Podman with its default system call filter and reduced capabilities. The container sees the checkout, a home directory, an empty directory for step files and the program that keeps it alive. It has no access to the guest user's own files, to Podman or to the connection to the host. This limits steps more than a normal job does, but the boundary is still the virtual machine.
- **Disks.** The images reach the guest on a read-only disk. The writable disk is new for every job. A root service in the guest formats it only if its serial matches and it is empty. Coding desktops do not get this disk and keep all files in memory.

## What a passing check means

CI steps run inside a guest that also contains the code under test. Code written to deceive the check can report success. A passing result shows that the guest reported success. It does not prove hostile code is safe. Read the diff before you apply or publish it. Publishing always needs a separate approval of the exact changes.

## Shared CI caches

[Caches](workflows.md#keep-files-between-runs) were added after this review. A cache can carry code from one run to a later one, so two rules limit who can write one and who can read it.

**Only trusted runs save.** A run saves entries only if the owner started it, or a verified push event did. These runs may restore entries but never save them:

- runs for pull requests
- objective, patch and repair checks
- workflows and jobs dispatched from another machine
- retries of any of these, even when the owner starts the retry

The host makes this decision when the run starts and records it. Nothing the guest writes or reports changes it. A client of the CI API with `--allow-run` counts as the owner.

**An entry is visible only to its own commit and that commit's descendants.** An owner can still run an unreviewed branch by hand, and anyone who can push a branch can cause a push run. Such a run can fill a cache with anything. The entry stays out of reach of every other branch until that branch contains the commit, which is also when it contains the commit's code. A cache name chosen to match another branch's key makes no difference.

**The host treats an entry as opaque bytes.** The guest writes an archive to a disk of its own and reports a size and SHA-256. The host checks the size, copies that range, compares the digest and stores the copy with mode `0600`. It never mounts, extracts or parses the archive. Before each use it compares the digest again and attaches the file as a read-only disk. Extraction happens in the next guest, in an empty directory, with links created last. A guest's report that an entry is bad never removes the entry.

**What this does not cover.** A trusted job that runs hostile code, for example a compromised package, can save a poisoned entry that later runs of the same branch restore. Remove such entries with `ci caches clear`. A run that may only restore can still read the contents of the entries it can see and include them in its logs or artifacts, so do not cache credentials. A Windows job with caches also gets emulated NVMe disks, which adds a QEMU device that other jobs do not have. The guest's disk drivers now also read data that an earlier guest wrote. Kazeni places its own block at the start, so that an archive cannot pose as a partition table.

## Remaining limits

- QEMU still runs under the owner's user ID and has access to `/dev/kvm`. A flaw in the host kernel or KVM is outside this containment.
- No cgroup limit applies to each VM. The [scheduler](scheduling.md) checks memory and disk before starting one.
- A program with shell access as the owner already has the owner's permissions.
- The reviewers did not run a live guest escape test, a real Tailscale Serve connection, a real Forgejo server or a Windows guest. They read some modules in part, and did not assess QEMU, OpenSSL, age, Git or Qt.
- [Windows patch checks](windows.md#check-a-patch) and [image descriptions](windows.md#describe-an-image) were added after this review. The host's Git now parses an agent's patch for a Windows job, in a private directory with no hooks or filters. Image descriptions contain answers from the guest, which Kazeni bounds but cannot confirm.
