# Windows x64 CI runner

[Documentation](README.md) · [CI](ci.md) · [Security](security.md) · [Licensing](licensing.md)

**Opt-in preview.** On 22 December 2026 the runner passed its [live checks](#validate-on-your-machine) on Windows Server 2022 Standard Evaluation (Server Core). A workflow also compiled and ran a C# program on Windows, exported it and then ran a Linux job. Other Windows editions are untested. Run the checks on your own image before relying on it.

Kazeni never downloads, bundles or licenses Windows. You supply a licensed, pre-provisioned installation. Kazeni boots a disposable copy of it for each job. It never falls back to Linux or another platform. If the image is missing, invalid or does not report Windows on x86-64, the job fails.

## Build an image with the guided setup

This is the simplest way to a first image. It works from a source checkout and from an installed Kazeni, in any folder:

```sh
kazeni ci images setup
```

In a source checkout, use `python3 -m kazeni` instead of `kazeni`. The ISO includes this command since 0.49.0. The command:

1. Explains that Kazeni does not include or license Windows, and shows where to download the two files you need.
2. Checks that the computer has the programs, memory and disk space for a build.
3. Asks for the paths of your Windows Server ISO and your virtio-win ISO, and checks that both are complete and the right kind.
4. Asks which [build tools](#add-build-tools) to add.
5. Asks you to type `I accept` for Microsoft's Windows terms, which it [links to but does not show](licensing.md#windows-evaluation), and again for Visual Studio Build Tools if you chose `cpp` or `all`.
6. Builds the image and [registers](#manage-images) it. The first image becomes the default.

On 23 December 2026 it built and registered an image without extra tools in 13 minutes, from a source checkout. It has not been tried on an installed Kazeni.

It never downloads Windows. Nothing is built or saved before you accept. The checks cannot tell which edition the media holds or whether it is genuine, so download it from Microsoft.

| Option | Effect |
| --- | --- |
| `--windows-iso ISO`, `--virtio-iso ISO` | Use these files and skip the question |
| `--output IMAGE.qcow2` | Where to keep the image. The default is `~/.local/share/kazeni/windows/` |
| `--name NAME` | Name to register. The default is `windows-server-2022` |
| `--tools LIST` | `none`, `all`, or names separated by commas |
| `--accept-microsoft-terms` | You have read and accept the Windows terms |
| `--accept-visual-studio-terms` | You have read and accept the Visual Studio Build Tools terms |

A script or pipe cannot answer the questions about the terms. Without a terminal, the command needs the options for both files and for the terms. The image contains Windows, so [do not share it](licensing.md#what-your-windows-image-contains).

## Build an image from installation media

The guided setup runs `scripts/windows-image.py`. Use the script directly for another edition, or to add tools to an existing image. It installs Windows Server unattended and prepares it for the runner. Download the media yourself and read Microsoft's licence terms. The [Windows Server 2022 evaluation](https://www.microsoft.com/en-us/evalcenter/download-windows-server-2022) runs for 180 days and is meant for evaluation. You also need the [virtio-win ISO](https://github.com/virtio-win/virtio-win-pkg-scripts).

```sh
python3 scripts/windows-image.py server2022.iso virtio-win.iso /srv/images/windows-ci.qcow2 --accept-eula
```

The host needs KVM, QEMU, OVMF, xorriso, 5 GiB of free memory and about 20 GiB of disk space for the build. The first image took about nine minutes and used 5.4 GiB. The build VM has network access so that an evaluation can activate. Without activation Windows shuts itself down after ten days. CI jobs never have a network. When the evaluation expires, build a new image. The finished image is started once more, offline, to [describe it](#manage-images).

The script selects edition 1, which is Standard Server Core on the evaluation media. Use `--index` for another edition and `--driver` for another Windows version. Only the default has been tested. It installs no Windows updates. The guest agent installer on the virtio-win ISO is not signed, so get that ISO from its official site over HTTPS.

### Add build tools

Jobs have no network access, so a tool must be in the image. Add `--tools all --accept-visual-studio-terms` to install everything below, or `--tools` with a comma-separated list of names:

| Name | Contents |
| --- | --- |
| `git` | Git for Windows 2.56.1.2 |
| `node` | Node.js 26.15.1 LTS with npm, pnpm 12.30.1, Yarn 1.22.22, TypeScript 7.1.2, ESLint 10.17.0, Prettier 3.10.3, node-gyp 13.2.0 and the Node.js headers for native addons |
| `python` | Python 3.14.11 with pip |
| `dotnet` | .NET SDK 10.0.405 LTS |
| `cpp` | Visual Studio Build Tools 2026 18.13.2: the Microsoft C++ compiler, Windows SDK, CMake, Ninja and MSBuild |
| `gcc` | GCC 16.2.0 from w64devkit 2.12.1, in `C:\w64devkit\bin` and not on `PATH` |
| `go` | Go 1.27.5 |
| `rust` | Rust 1.100.1 for the Microsoft toolchain, with Cargo, Clippy and rustfmt |

Some tools need others. Rust and native Node.js addons need `cpp`, and addons also need `python`. Go needs `gcc` for cgo and `go test -race`, because it cannot use the Microsoft compiler. The image sets Go to use this GCC.

**Visual Studio Build Tools need a Visual Studio licence for many uses.** Read [Microsoft's terms](https://visualstudio.microsoft.com/license-terms/) before you pass `--accept-visual-studio-terms`. Each other tool has its own licence.

The script downloads each installer from its official site into a `tools` folder beside the image and checks its pinned SHA-256 or SHA-512. Windows then checks the publisher's signature. The Rust and w64devkit installers are exempt from the signature check, so the checksum alone protects them. [windows-tools.json](../scripts/windows-tools.json) holds the versions and checksums. A [lock file](../scripts/windows-js/package-lock.json) pins the JavaScript packages. Two parts are downloaded inside the build VM: Microsoft's installer fetches the C++ components, and node-gyp fetches the Node.js headers.

CMake and MSBuild find the Microsoft compiler on their own. To call `cl` directly or use Ninja, open a developer shell in the same step:

```powershell
& "$(vswhere -products * -property installationPath)\Common7\Tools\Launch-VsDevShell.ps1" -Arch amd64 -SkipAutomaticLocation
cl /nologo /EHsc main.cpp
```

Packages from npm, PyPI, NuGet, crates.io and Go modules are not included. Commit them, for example with `go mod vendor` or `cargo vendor`, or supply them as [approved dependencies](workflows.md#request-a-dependency). npm and Cargo are set to offline mode, so a missing package fails quickly.

An image with every tool uses 16.6 GiB. Allow 25 GiB of free disk space, plus the size of the original image when you use `--from`. The C++ tools took about 15 minutes to add and the rest about ten on a busy host. The scheduler starts a job only when 8 GiB of disk space is free.

To add tools to a finished image without installing Windows again, start from a copy of it:

```sh
python3 scripts/windows-image.py --from windows-ci.qcow2 windows-ci-rust.qcow2 \
  --accept-eula --tools rust,go
```

The original image is not changed. [Register the new image](#manage-images) to use it. To remove a tool or replace its version, build a new image from the installation media. A copy keeps the evaluation's original expiry date.

## Manage images

Register an image to make it available to Windows jobs in every project of this account:

```sh
python3 -m kazeni ci images add server2022 /srv/images/windows-ci.qcow2
python3 -m kazeni ci images list
```

| Command | Result |
| --- | --- |
| `ci images setup` | [Builds and registers an image](#build-an-image-with-the-guided-setup) from media that you downloaded |
| `ci images list` | Every image with its edition, tools, state and days until its evaluation expires |
| `ci images add NAME PATH` | Checks and registers an image. The first one becomes the default. Repeat the command after you change the file |
| `ci images show NAME` | One image |
| `ci images default NAME` | Uses this image for new Windows jobs |
| `ci images remove NAME` | Forgets the image. The file and its description stay |

All commands except `setup` print JSON. If your state is in another directory, add `--state-dir` between `ci` and `images`. The list is one private file in the Kazeni state directory. Workflows still say `runs_on: windows-x64` and cannot choose an image. The [CI window](ci.md) shows the image in use, and [HTTP and MCP clients](ci-api.md) can read the list without file paths.

`KAZENI_WINDOWS_IMAGE` still works. When it is set to an absolute path, it is used instead of the default image. The optional [objective service](objectives.md#resume-queued-work) does not have this variable, so register an image for it.

### Describe an image

`scripts/windows-image.py` writes a description beside each image it builds, in a file named after the image with `.json` added. It holds the Windows edition, tools and versions, the time the image was finished, the evaluation's expiry, and the image's size, modification time and SHA-256. Create one for an older image, or one that you prepared yourself:

```sh
python3 scripts/windows-image.py --describe /srv/images/windows-ci.qcow2
```

This starts the image once with no network, on a temporary overlay that is then deleted. It needs 4 GiB of free memory and reads the whole image to compute its SHA-256. The image itself is not changed. The script asks for the version of each tool in the [table above](#add-build-tools), so other tools are not listed. The answers come from the guest. Kazeni limits their size and format, but it cannot tell whether an image reports them honestly.

### Image states

| State | Meaning | New Windows jobs |
| --- | --- | --- |
| `ready` | The description matches the file | Run |
| `undescribed` | There is no usable description, so the expiry is unknown | Run |
| `expiring` | The evaluation expires within 14 days | Run, with a warning |
| `expired` | The evaluation has expired. Windows would shut itself down during a job | Refused |
| `changed` | The size or modification time differs from the registered file | Refused until you add it again |
| `missing` | The file is absent or unreadable | Refused |

Kazeni checks the state when you plan an [objective](objectives.md) or a [repair check](repair-verification.md), when a run starts and again just before each Windows guest starts. A job that is already running is not stopped. Listing images compares the size and time only. The SHA-256 in a run's record is computed again only when the file's identity or timestamps change.

## Prepare an image yourself

Choose a supported Windows x64 edition that can run with the hardware below. Prepare a standalone qcow2 image using the same QEMU configuration. Verify licence and hardware requirements for your edition, especially TPM and Secure Boot.

| Setting | Value |
| --- | --- |
| Machine | `q35`, KVM, `-cpu host` with Hyper-V enlightenments |
| Memory and CPUs | 4 GiB, 2 cores |
| Firmware | UEFI from the host's OVMF pair (same as the Linux runner). Kazeni starts each job from a fresh copy of the OVMF variables template, so Windows must boot from the default removable-media loader `\EFI\Boot\bootx64.efi` on its EFI partition. Secure Boot keys and TPM are not provided |
| System disk | SATA (AHCI, `ide-hd` on the q35 controller). The inbox `storahci` driver is used, so no storage driver is required |
| Display | Standard VGA |
| Network | None. The runner never attaches a network device |

Prepare the guest before sealing your base image.

1. Install the virtio-win **VirtIO Serial** driver and the **QEMU Guest Agent** service. Set the service to start automatically. Do not block `guest-exec`, `guest-exec-status` or the `guest-file-*` commands in its configuration.
2. Confirm that `C:\Windows\System32\tar.exe`, `cmd.exe` and Windows PowerShell 5.1 at `C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe` exist, and that `%SystemRoot%` is `C:\Windows`.
3. Verify that your organisation permits the runner scripts. The PowerShell process requests `-ExecutionPolicy Bypass` and remains subject to machine policy.
4. Install every toolchain your jobs need, such as Visual Studio Build Tools, Git, Node.js or Python. Jobs have no network access.
5. Apply updates and finish pending restarts before sealing the image. Keep the guest awake during a job. The runner uses `-no-reboot`, so a restart ends the job as a failure.
6. Make sure `C:\kazeni-ci` does not exist. Each job creates it.
7. Shut down cleanly and keep the result as a single qcow2 file without a backing file, external data file or encryption. Check with `qemu-img info --output=json image.qcow2`.

Keep the image outside your repositories, then [describe and register it](#manage-images). The image is opened read-only. Do not boot or modify it while jobs may run. Kazeni records its digest before dispatching the run.

## How a job runs

1. The worker creates `vm/disk.qcow2`, a qcow2 overlay backed by the image. QEMU writes only to the overlay, which is removed with the job's work directory. Every job starts from the provisioned state. Overlay writes [bypass the host's page cache](#disk-cache) where possible.
2. QEMU starts with `-nodefaults`, `-nic none`, no shared folders, no USB passthrough and no CD-ROM. A job with [shared caches](#shared-caches) gets extra disks. The host takes screenshots through a private QMP monitor socket. It communicates with the guest agent over a virtio-serial port named `org.qemu.guest_agent.0`.
3. The host waits up to 7 minutes, within the job deadline, for the guest agent to answer `guest-sync-delimited`. If it does not, the worker may retry boot once as for Linux jobs.
4. The host requires the guest agent commands it uses to be enabled and `guest-get-osinfo` to report `mswindows` on `x86_64`. The reported OS name, version, kernel version and agent version are stored in the job status as `runner`.
5. The host creates `C:\kazeni-ci\in` and `C:\kazeni-ci\out`, then copies [kazeni-runner.ps1](../desktop/windows/kazeni-runner.ps1) to `C:\kazeni-ci\runner.ps1`. It uploads the job's Git archive (at most 64 MiB) and any approved dependency files in 192 KiB chunks. The SHA-256 of each upload is checked in the guest.
6. The runner extracts the archive with `tar.exe` to `C:\kazeni-ci\src`. If the worker supplied dependency files, they are placed in `.kazeni-deps\` in the checkout. A source tree that already contains `.kazeni-deps` is rejected in that case. [Files from earlier jobs](workflows.md#pass-files-between-jobs) are uploaded and checked in the same way, then moved to their paths. The runner refuses a path that exists or passes through a reparse point.
7. Each step's `run` text is written to a file, together with its environment variables as base64, and run with `powershell.exe -File` in the checkout or the step's working directory. Output goes to a guest log file, which the host reads into `step-N.log`. Windows does not let the guest agent open a file that is still being written, so the runner also publishes new output every half second for the live log. The exit status of the step's PowerShell process is recorded. A nonzero status fails the job, and later steps are skipped unless they [ask to run after a failure](workflows.md#control-individual-steps).
8. Each declared artifact is validated, copied by the runner to a fixed output file and read back by the host. The host checks the size reported by the guest and recomputes the SHA-256.

The host never runs workflow commands. Workflow text and repository paths are never used in a guest command line or host path. Guest command lines contain only fixed paths, the action name and integers, such as the step number and its time limit in seconds. Repository paths reach the guest only as file contents.

### Shared caches

A Windows job can use [shared caches](workflows.md#keep-files-between-runs) with an existing image. Archives do not pass through the guest agent. Each restored entry is attached as a read-only NVMe disk, and a job that may save gets an empty one. Windows has a driver for them. The disks have no partitions or drive letters. The host uploads [kazeni-cache.ps1](../desktop/windows/kazeni-cache.ps1), which finds its disk by a marker in the first block.

`~/` is the profile directory of the account that runs the steps. For LocalSystem that is `C:\Windows\System32\config\systemprofile`, so npm's cache is at `~/AppData/Local/npm-cache`. Paths longer than 260 characters are kept. The helper uses its own archive format, so entries are never shared with Linux jobs.

### Check a patch

An [objective](objectives.md#check-the-result) or a [repair check](repair-verification.md) can run Windows jobs on an agent's patch. The Windows image does not need Git. The host builds the source archive with the patch already applied:

1. The worker reads the approved patch again and checks its SHA-256, format and paths.
2. Git applies it to a private index of the exact base commit. This uses the repository's objects but not its checkout, index, hooks or filters. New objects stay in the job's private directory. A patch that does not apply exactly fails the job before Windows starts.
3. The result is archived. It has the same contents as an ordinary job for a commit of that patch, including the base commit's `.gitattributes` and line-ending settings. A patch that changes a `.gitattributes` file is refused, because attributes can leave files such as tests out of the archive. The guest checks the archive's SHA-256 as usual.

As on Linux, renames, mode changes, symbolic links and binary patches are refused, and deletions are applied. Windows jobs also refuse a changed path that Windows cannot store, that differs only by case from another path, or that is new and contains a short-name form such as `NAME~1`. Those names could otherwise reach a different file. A repository that uses Git filters, such as Git LFS, gets the stored pointer files.

### Disk cache

A job can write several gigabytes. With QEMU's `cache=unsafe` these writes stay in host memory until the disk catches up. Kazeni therefore opens the overlay with `cache.direct=on,cache.no-flush=on` after a test read shows that the file system supports it. Otherwise, it uses `cache=unsafe`. Flushes are ignored in both cases because the overlay is never kept.

The base image is still read through the page cache. Those pages are shared between jobs, make repeated starts faster and can be dropped at any time. If the state directory is on tmpfs, the overlay uses memory with either setting. Keep the state directory on a disk for Windows jobs.

### Step semantics

Steps run in Windows PowerShell 5.1. Each step file starts with `$ErrorActionPreference = 'Stop'`. A terminating error exits with status 1. If no explicit `exit` runs, the step exits with the last native command's `$LASTEXITCODE` when it is nonzero, and 0 otherwise. A later successful native command can overwrite an earlier failure. Windows PowerShell 5.1 does not stop on a failed native command in the middle of a step. Use `if ($LASTEXITCODE) { exit $LASTEXITCODE }` after commands that must succeed. Standard input is `NUL`. Steps in a job share the checkout and the guest. Background processes may outlive a step but are not waited for.

Steps run as the account of the guest agent service, normally LocalSystem. The guest is disposable and offline, but anything in the image is visible to the job. Do not keep credentials in the image.

The checkout is a plain extracted tree without a `.git` directory. Paths that are invalid on Windows, such as `aux.txt`, make extraction fail.

### Limits

| Limit | Value |
| --- | --- |
| Source archive | 64 MiB |
| Dependency files | Up to 16 [approved names](workflows.md#request-a-dependency) per job. The host enforces 8 MiB per file and 32 MiB across workflow input names |
| Step log | 32 KiB per step. Later output is not read and the log is marked truncated. Control characters are removed and common credential assignments are masked |
| Step duration | Bounded by the job deadline and an optional `timeout_minutes`. The runner puts such a step in a job object and terminates that object at the limit. The host ends the job if the runner has not reacted two minutes later. A process started through a service, a scheduled task or WMI is outside the job object |
| Files from earlier jobs | 32 per job, 64 MiB in total |
| Artifacts | Regular files under the checkout. Reparse points (symbolic links and junctions) anywhere on the path, directories, `\ : * ? " < > |`, control characters, trailing dots or spaces and device names are rejected. 32 MiB per file and 64 MiB per job, as on Linux |
| Guest agent reply | 1 MiB per JSON line and 60 seconds per request |

## Validate on your machine

For separate checks on Linux, run `python3 scripts/check-powershell.py` with PowerShell 7 on the path. This exercises the step exit codes, the artifact protocol and input placement in a temporary directory. For a live test with your provisioned guest, run the following command on an idle host. This diagnostic starts VMs directly outside the shared scheduler.

```sh
KAZENI_WINDOWS_IMAGE=/srv/images/windows-ci.qcow2 python3 scripts/windows-test.py
```

The script runs three jobs directly through the runner. The first job checks a committed file against a dirty host checkout. It also checks a staged dependency, that no network interface is up, a live partial log, a binary artifact and step persistence. The second job checks that a failing step reports exit code 7 and skips later steps. The third job checks that a file written by the first job is absent. Finally the script checks that the base image digest is unchanged and that each of its QEMU processes exited. It needs KVM, QEMU with `qemu-img` and OVMF. Then run `python3 scripts/ci-windows-test.py` with the same variable to check a Windows and a Linux job through the CI scheduler. If the image has every build tool, add `--tools` to use each of them. `python3 scripts/ci-workflow-test.py` checks environment variables, step options, time limits and files passed between Windows and Linux jobs. Add `--window` to the first script to watch the guest. Evidence is saved in `out/windows-TIME/`.

To check agent work on Windows, run `python3 scripts/windows-verify-test.py /srv/images/windows-ci.qcow2` with the [setup for Mission Control](mission.md). It registers the image in a temporary state directory and uses a scripted model. It runs a mixed Windows and Linux objective with one repair, then a repair check of a failed Windows job. The trial passed on 23 December 2026 with the Windows Server 2022 evaluation image.

## What is not yet verified

- **Other editions.** Only the Windows Server 2022 evaluation has been tried. Windows 11 expects TPM and Secure Boot, which the runner does not provide.
- **Development tools.** Every tool in the table passed one small offline workflow, which included a CMake project, a native Node.js addon, `go test -race` with cgo, and Clippy. Large real projects have not been tried. The complete set was installed in two stages with `--from`, not in a single run.
- **Speed.** Windows took about 80 seconds to boot and prepare each job on the test host.
- **Throughput.** Transfers use base64 JSON over virtio-serial. On the test host, collecting a 32 MiB artifact took 7 to 9 seconds from a Windows guest. Linux guests [use a disk](ci.md) for large files. A Windows job does too, but only for shared caches.
- **Exit codes above 2^31.** NTSTATUS-style codes are recorded as the guest agent reports them, which may be negative.
- **Hardening.** QEMU runs in the same [namespaces and system call filter](isolation-review.md) as the Linux runner. The guest can use its full CPU and memory until the deadline. The overlay can grow until 1 GiB of host disk space remains, so keep enough free space for each concurrent Windows job.
- **Not provided.** Secure Boot and TPM, Windows on ARM, graphical tests, interactive debugging, and networking.
