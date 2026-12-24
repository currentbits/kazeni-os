# GitHub Actions compatibility

[CI guide](ci.md) · [Workflow reference](workflows.md) · [Specification index](../README.md)

`kazeni ci import` translates a GitHub Actions workflow into a [native workflow](workflows.md) and reports every difference. This page lists what it can translate. The import works today and is covered by offline tests. The [remaining work](#not-available-yet) is listed at the end.

Kazeni does not run GitHub Actions workflows directly. After an import, the native file is the one that runs. Later changes to the GitHub file have no effect on it.

## Import a workflow

The command reads a committed file from `.github/workflows/`. It prints the native YAML to standard output and the report to standard error. It runs nothing and has no network access.

```sh
python3 -m kazeni ci import ci.yml
python3 -m kazeni ci import ci.yml --ref main --output ci.yml
```

| Option | Effect |
| --- | --- |
| `--ref REF` | Read the file at another branch, tag or commit. The default is `HEAD`. |
| `--output NAME.yml` | Write a new file in `.kazeni/workflows/` of the checkout. An existing file is never replaced. |
| `--partial` | Accept an incomplete result. See below. |
| `--json` | Print the YAML and the report as one JSON document. |

You can also choose **Import…** in the Continuous integration window, preview the report and the YAML, and save the file. Tools can use `POST /v1/ci/import` or the `ci_import` MCP tool. [Both return text and write nothing](ci-api.md).

Read the report, commit the new file, and then plan a run.

## Read the report

Every key in the source file gets one status:

| Status | Meaning |
| --- | --- |
| Translated | The native workflow does the same. |
| Translated with a difference | It works, but not in exactly the same way. The report says how. |
| Not translated | Kazeni has no equivalent. |

Some untranslated keys do not affect the result of a job, such as `permissions` in a guest that has no token. They are listed but do not stop the import.

If a correct result needs something that cannot be translated, the import is refused and the command exits with status 1. With `--partial` it writes the file anyway. Each affected step is replaced by one that fails and names the reason. If the problem affects a whole job, the job gets a single failing step. A replaced step never passes, even if the original step had `continue-on-error`.

An import cannot tell whether your code works in the guest. It does not look inside scripts that the workflow calls, so it cannot see that a script uses the network or a `GITHUB_*` variable. Run the native workflow and compare the results before you rely on it.

## What is supported

"Or" in the status column means that it depends on the details, which the last column explains.

### Triggers

| GitHub Actions | Status | Kazeni | Difference or reason |
| --- | --- | --- | --- |
| `push` | Translated with a difference | `push` | The Forgejo relay ignores tag pushes. GitHub runs a workflow for them unless filters say otherwise. |
| `pull_request` | Translated with a difference or not translated | `pull_request` | Kazeni tests the head commit. GitHub tests the result of merging it. Runs start when a pull request is opened, reopened or updated. Other activity types are not translated. |
| `workflow_dispatch` | Translated | `manual` |  |
| `branches`, `paths` and activity type filters | Translated with a difference | None | The workflow runs more often than on GitHub, because the filter is not applied. |
| `tags` and `tags-ignore` | Not translated | None | Tag pushes start no run. A `push` trigger limited to tags is left out. |
| `workflow_dispatch` inputs | Not translated | None | Manual runs take no inputs. Each use of an input is reported where it occurs. |
| No `workflow_dispatch` | Translated with a difference | `manual` | `manual` is added, so you can also start the workflow yourself. Objectives and other workers need it. |
| `schedule`, `release`, `workflow_call` and all other events | Not translated | None | Import is refused if no supported trigger remains. |

### Workflow

| GitHub Actions | Status | Kazeni | Difference or reason |
| --- | --- | --- | --- |
| `name` | Translated or translated with a difference | `name` | The file name is used if there is none. Names are limited to 128 bytes. |
| `run-name` | Not translated | None | Display only. It does not block an import. |
| `env` on the workflow, a job or a step | Translated, translated with a difference or not translated | `env` | Values must be known before the run. `PATH` and names starting with `KAZENI_`, `GITHUB_` or `RUNNER_` cannot be set. `CI` is set to `true`, as on GitHub. |
| `defaults.run` | Translated | Applied to each `run` step |  |
| `permissions` | Not translated | None | Guests receive no token, so there is nothing to restrict. It does not block an import. |
| `concurrency` | Not translated | None | Runs do not cancel or wait for each other. It does not block an import. |

### Jobs

| GitHub Actions | Status | Kazeni | Difference or reason |
| --- | --- | --- | --- |
| Job `name` | Translated with a difference | Job ID | Kazeni shows the job ID. The display name is not kept. |
| Long job IDs | Translated with a difference | Job ID | IDs are shortened to 64 characters. |
| `needs` | Translated | `needs` |  |
| `runs-on: ubuntu-*` | Translated with a difference | `linux-x64` | The guest is based on Arch Linux, not Ubuntu. Every Ubuntu label selects the same guest. It has no network and far fewer tools. |
| `runs-on: windows-*` | Translated with a difference | `windows-x64` | The guest is the image you prepared. Its Windows edition and tools can differ from GitHub's. |
| macOS, ARM, self-hosted, grouped and larger runners | Not translated | None |  |
| Job `timeout-minutes` | Translated with a difference or not translated | `timeout_minutes` | The limit is 60 minutes. GitHub allows 360 by default. Kazeni also counts time spent queuing, booting and collecting artifacts. |
| `strategy.matrix` | Translated, translated with a difference or not translated | `matrix`, or one job per combination | Values must be written out in the file. A workflow can have 32 jobs after expansion. IDs end in the combination's number. |
| `matrix.include` and `matrix.exclude` | Translated or not translated | One job per combination | Rules that depend on comparing different types, such as a number with text, are not translated. |
| `strategy.fail-fast` | Translated or translated with a difference | None | Kazeni always lets the other combinations finish. The run still fails. |
| `strategy.max-parallel` | Not translated | None | The host's VM budget decides. It does not block an import. |
| Job `if` | Translated, translated with a difference or not translated | `if` | It can use `success()`, `failure()`, `always()` and the results and outputs of the jobs in `needs`. Other parts must have a fixed value. A job that can never run is left out. After a cancellation no more jobs start, also not with `always()`. |
| Job `continue-on-error` | Translated or not translated | None | Only `false` is translated. |
| Job `outputs` | Translated or not translated | `outputs` | Outputs of a matrix with several combinations are not translated, because the last one to finish decides on GitHub. An output that is not translated only blocks the import where it is used. |
| `environment` | Not translated | None | Approvals, protection rules and environment secrets do not exist in Kazeni CI. |
| `container`, as text or with `image` and `env` | Translated with a difference or not translated | `container` | The owner approves the image with `kazeni ci containers pull IMAGE`, and jobs use the copy pulled then. The checkout is at `/kazeni/work`. Jobs on Windows cannot run in a container, as on GitHub. |
| `container.options`, `volumes`, `credentials` and `ports` | Translated, translated with a difference or not translated | `user` | `--user` and `--init` are translated. Every other option is reported. `ports` have no effect. Only empty `volumes` and `credentials` are accepted. |
| `services` | Translated with a difference or not translated | `services` | The owner approves each image with `kazeni ci containers pull IMAGE`, and jobs use the copy pulled then. Services are offline. GitHub also waits for a health check built into an image. Jobs on Windows cannot have services, as on GitHub. |
| `services.<id>.ports` | Translated, translated with a difference or not translated | `ports` | Both ports must be fixed, as in `5433:5432`. The port on the runner must be 1024 or higher. Random ports, ranges and UDP are not translated. A job in a container needs no port, because its steps reach a service by its ID. |
| Health check in `services.<id>.options` | Translated, translated with a difference or not translated | `health` | `--health-cmd`, `--health-interval`, `--health-timeout`, `--health-retries` and `--health-start-period`. Times are rounded up to whole seconds. Settings you leave out use Docker's defaults, not those of the image. |
| `services.<id>.command` | Translated or not translated | `command` | It is split as on GitHub. |
| Other `options`, `volumes`, `credentials` and `entrypoint` | Translated or not translated | None | Only empty settings are accepted. The owner signs in to a private registry when pulling the image. |
| Reusable workflows (`jobs.<id>.uses`) | Not translated | None | The called workflow is not read. |

### Commands

| GitHub Actions | Status | Kazeni | Difference or reason |
| --- | --- | --- | --- |
| `run` with Bash on Linux | Translated | `run` | GitHub's default shell does not set `pipefail`, but Kazeni does. The import turns it off where a command uses a pipe, so the result stays the same. |
| `shell: sh` on Linux, the default in a container | Translated or translated with a difference | `run` with a script file | `sh` is Bash in POSIX mode on Arch Linux. It is Dash on Ubuntu. A container uses its own `sh`. |
| `shell: powershell` on Windows | Translated | `run` |  |
| `run` with PowerShell 7 on Windows, the default | Translated with a difference or not translated | `run` | Kazeni uses Windows PowerShell 5.1. `>` and `Out-File` write UTF-16, and `2>&1` on a program can stop the step. Commands using `&&`, `\|\|`, `??`, `$IsWindows` or `-Parallel` are not translated. |
| `shell: cmd` on Windows | Translated or not translated | `run` with a script file | A line starting with `'@` is not translated. |
| `shell: bash` on Windows | Translated with a difference or not translated | `run` with a script file | It needs Git for Windows in the image, in its default location. |
| `shell: python` | Translated with a difference or not translated | `run` with a script file | It uses the Python in the image or the job's container. |
| PowerShell on Linux and custom shells | Not translated | None |  |
| Commands that use the network | Translated with a difference | `run` | Guests are offline, so the command fails unless its packages are in the repository or an approved dependency. The import recognises common package managers and download tools. |
| Tools installed on GitHub's runners | Translated with a difference | `run` | The import warns about common tools that the Linux image does not have, such as compilers and Node.js. It gives no warning for a job that runs in a container. |
| `GITHUB_OUTPUT`, `GITHUB_ENV`, `GITHUB_PATH` | Translated | The same files | Kazeni has tighter limits for names and sizes, and fails the step if a file breaks them. |
| `GITHUB_STEP_SUMMARY` | Translated with a difference | Log text | The first 16 KiB appear as plain text at the end of the step's log. |
| `GITHUB_STATE`, `::add-mask::`, `::set-output::`, `::set-env::`, `::add-path::` | Not translated | None | Use `GITHUB_OUTPUT`, `GITHUB_ENV` or `GITHUB_PATH`. Kazeni cannot mask a value. |
| `::error::`, `::warning::`, `::notice::`, `::group::` | Translated with a difference | Log text | The line appears in the log as plain text. |
| `GITHUB_SHA`, `RUNNER_OS`, `RUNNER_ARCH` | Translated | Set in the step | `GITHUB_SHA` is available on Linux only. |
| Other `GITHUB_*`, `RUNNER_*` and `ACTIONS_*` variables | Not translated | None |  |

### Steps

| GitHub Actions | Status | Kazeni | Difference or reason |
| --- | --- | --- | --- |
| Step `name` | Translated or translated with a difference | `name` | Names are limited to 128 bytes. An expression that is not known before the run removes the name. |
| Step `id` | Translated or not translated | `id` | IDs are limited to 64 characters. |
| Step `if` | Translated, translated with a difference or not translated | `if` | It can use `success()`, `failure()`, `always()`, earlier steps, `needs` and `env`. Other parts must have a fixed value. A step that can never run is left out. After a cancellation the guest is destroyed, so no step runs. Actions that become native settings cannot depend on the run. |
| Step `continue-on-error` | Translated, translated with a difference or not translated | `continue_on_error` | Actions that become native settings ignore it. |
| Step `timeout-minutes` | Translated, translated with a difference or not translated | `timeout_minutes` | The limit is 60 minutes. Actions that become native settings ignore it. |
| `working-directory` | Translated or not translated | `working_directory` | It must be a relative path inside the checkout that is known before the run. |

### Actions

| GitHub Actions | Status | Kazeni | Difference or reason |
| --- | --- | --- | --- |
| `actions/checkout` | Translated with a difference or not translated | Every job starts with the commit | The checkout has no Git history, tags, submodules or LFS files, and no `.git` directory on Windows. `export-ignore` rules apply. A second checkout is not translated. |
| `actions/checkout` options | Translated or not translated | None | `fetch-depth: 0`, `submodules`, `lfs`, `path`, `repository`, `token` and other refs are not translated. |
| `setup-node`, `setup-python`, `setup-go`, `setup-dotnet`, `setup-msbuild`, `dtolnay/rust-toolchain`, `actions-rs/toolchain` | Translated with a difference or not translated | A step that checks the version | Nothing is installed. The step fails if the image has another version. The Linux image provides only Python, so other tools are translated only for a job in a container. The step then checks the container. |
| Options of these setup actions | Translated, translated with a difference or not translated | Part of the version check | Versions must be exact or a prefix such as `20` or `3.12.x`. Version ranges and version files are not translated. `latest`, `stable` and `lts/*` accept the version in the image. |
| `actions/upload-artifact` with one file | Translated with a difference or not translated | `artifacts` | The file is collected at the end of the job, and only if the whole job succeeds. A missing file fails the job. Smaller size limits apply. |
| `upload-artifact` with a directory, a pattern or several files | Not translated | None | Pack the files into one archive first. A path without a file extension counts as a directory. |
| `upload-artifact` options | Translated, translated with a difference or not translated | None | Kazeni's own retention settings apply. |
| `actions/download-artifact` from a job in `needs` | Translated with a difference or not translated | `inputs` | Files are copied before the first step. The job fails if a file already exists at that path. Artifacts from other runs or repositories are not translated. |
| `actions/cache`, or `cache/restore` with `cache/save` in the same job | Translated with a difference or not translated | `cache` | It is restored before the first step, and saved at the end if the whole job succeeds. Without a hit, a workflow has to work anyway, so a cache that cannot be translated is left out and does not block an import. |
| `actions/cache` options | Translated, translated with a difference or not translated | `key`, `paths`, `restore_keys` | Paths must be plain paths in the checkout or below `~/`. `fail-on-cache-miss: true` blocks the import. A cache with `lookup-only` is left out. |
| `cache` option of the setup actions | Translated, translated with a difference or not translated | `cache` | Translated on Windows for npm, pip, Go and NuGet, in their default directories. Go uses a cache unless it is turned off. Yarn, pnpm and all others start empty, and so does the automatic npm cache of `setup-node`. |
| Other actions, including local, Docker and composite actions | Not translated | None | Their code is not read or run. |

### Expressions

| GitHub Actions | Status | Kazeni | Difference or reason |
| --- | --- | --- | --- |
| `matrix.*`, `env.*`, `runner.os`, `runner.arch`, operators, `contains`, `startsWith`, `endsWith` | Translated | The resulting text | The value must be known before the run. |
| `steps.<id>.outputs`, `outcome` and `conclusion`, `needs.<job>.outputs` and `result`, and `env` after a step wrote to `GITHUB_ENV` | Translated, translated with a difference or not translated | Native expressions | In conditions, `env` and job `outputs`. In a command, the value goes into a variable. Characters such as quotes and `$` in it are then plain text, but GitHub pastes them into the script. `shell: cmd`, `shell: python`, PowerShell outside quotes and unclear quoting are not translated. A script that the workflow calls can change `env` without the import noticing. |
| `github.sha` | Translated, translated with a difference or not translated | The commit, read inside the guest | Translated in Linux commands. In an artifact name it becomes the text `commit`. It is not translated elsewhere or on Windows. For a pull request it is the head commit. |
| `hashFiles` in the key of a cache | Translated with a difference or not translated | `hashFiles` | Only committed files count. GitHub also sees files that earlier steps made. Patterns can use `*`, `**` and `?`. |
| `steps.*.outputs.cache-hit` | Translated with a difference | No cache | The result of a lookup is not known before the run. If a workflow reads it, the cache is left out and every run behaves like one without a hit. |
| `job.services.*.ports` | Translated | The port number |  |
| `secrets.*`, `github.token`, `GITHUB_TOKEN` | Not translated | None | Guests receive no secrets or tokens. |
| All other contexts and functions | Not translated | None | This includes `github.ref`, `github.event`, `inputs`, `vars`, outputs of actions and `fromJSON`. |

### Other

| GitHub Actions | Status | Kazeni | Difference or reason |
| --- | --- | --- | --- |
| Files that exceed a native limit | Not translated | None | Limits include 32 jobs, 32 steps per job and 12 KiB per command. |
| Any other key | Not translated | None | The import is refused. |

## How some features are translated

- **Matrix.** A simple matrix stays a native matrix. If the native matrix would change any job, each combination becomes its own job instead. This happens with `include` and `exclude`, and when a step uses the name of the runner, such as `ubuntu-latest`. The job IDs are the same either way, for example `test-1` and `test-2`.
- **Other shells.** Native steps use Bash on Linux and Windows PowerShell on Windows. For `sh`, `cmd`, `python` and Bash on Windows, the step writes the script to a temporary file and runs it with the same options as GitHub.
- **Commit ID.** A Linux guest knows which commit it received. A command that contains `${{ github.sha }}` reads it when the step runs.
- **Skipped jobs.** A job whose condition can never hold is left out, and so is a job that needs it. If the second job has a condition such as `!failure() && !cancelled()`, GitHub runs it anyway, and so does Kazeni. Its expressions then see the result `skipped` and empty outputs for the missing job.
- **Conditions.** The import works out what is known before the run, such as `runner.os` or a matrix value, and leaves the rest for the run. `runner.os == 'Linux' && steps.build.outputs.changed == 'true'` becomes `steps.build.outputs.changed == 'true'` on Linux. A condition that still needs `github`, `inputs`, `vars` or a function such as `fromJSON` stops the import. So does a comparison of an output with a number or with `true` without quotes.
- **Values in commands.** GitHub pastes the value of `${{ steps.build.outputs.version }}` into the script, so a value such as `$(command)` runs as code. The import never does that. It sets a variable such as `STEPS_BUILD_OUTPUTS_VERSION` for the step and writes `${STEPS_BUILD_OUTPUTS_VERSION}` in its place, with the quotes that this position needs. Two things can differ: characters such as quotes, `$` and `*` keep no special meaning beyond that of a variable, and a value with several lines does not become several commands. If the position is unclear, the import is refused and names the step. Move the expression to `env` in the GitHub file then, which also protects the workflow on GitHub.
- **Files for values.** `GITHUB_OUTPUT`, `GITHUB_ENV`, `GITHUB_PATH` and `GITHUB_STEP_SUMMARY` name the same files as [Kazeni's own variables](workflows.md#pass-values-between-steps). Text that PowerShell 5.1 writes with `>>` is UTF-16 and is read correctly. Kazeni's limits for names and sizes are tighter than GitHub's. A step that exceeds them fails.
- **Variables that change.** After a step that mentions `GITHUB_ENV`, `env.NAME` is read during the run. The import cannot see that a script which the workflow calls writes to that file. In that case `${{ env.NAME }}` keeps the value from the workflow, but `$NAME` in a command is right.
- **Setup actions.** The guest cannot download a tool, so the step checks the installed version. A wrong version fails the job even if the setup step has `continue-on-error`. The [Windows image guide](windows.md#add-build-tools) lists the tools that `scripts/windows-image.py` can install. The Linux image has Python and Git, but no Node.js, Go, Rust, .NET, C or C++ compiler.
- **Containers.** The import prints the command that approves the image. As on GitHub, a step uses the image's `sh` unless the workflow names another shell. Each entry in `options` that Kazeni cannot translate is reported separately. A container sees only the checkout and a home directory, so `volumes` stop the import. The workflow's services need no `ports`, because steps in a container reach them by their ID.
- **Services.** The import prints the command that the owner runs once for each image, such as `kazeni ci containers pull postgres:18`. A tag can point to a newer image on GitHub later, but Kazeni keeps the one that was pulled. The options are split as Docker's command line is on GitHub: only double quotes group words. An option that is not a health check stops the import, because it can change how the service behaves.
- **Caches.** GitHub restores a cache at its step. A native cache is restored before the first step, and it is saved after the last one if the whole job succeeds. The report lists what follows from this: a step before the cache step already sees the files, `hashFiles` covers committed files only, and a cache is not limited to one branch as on GitHub. A key that does not end in a hash also matches as a prefix, as it does on GitHub.
- **Caches that are left out.** The job then starts without the files, as it does after a miss. If the workflow reads `cache-hit`, the import leaves out that cache, so a step that depends on a hit never skips work by mistake. Expect these jobs to take longer. `fail-on-cache-miss: true` stops the import instead.
- **Numbers without quotes.** GitHub reads `python-version: 3.10` as `3.1`. The import does the same and says so. Quote the value in the source file to fix it.

## Not available yet

These parts of the [compatibility programme](ci.md#github-actions-compatibility-programme) remain proposed: running local, composite, JavaScript and Docker actions, reusable workflows, secrets, conditions on the branch or event, scheduled runs, outputs of actions and outputs of a matrix with several combinations.

On 23 December 2026, `scripts/actions-import-test.py` ran translated workflows on a Linux guest and a Windows Server 2022 guest. It covers every supported shell, tool version checks, files passed between jobs and parts that fail on purpose. On 24 December 2026 the same script passed on the 0.50.0 image with translated service containers, caches and a `container` job, which ran as a user other than root and passed an output to a second job. `scripts/ci-values-test.py` ran a translated workflow with step and job outputs, `GITHUB_OUTPUT`, `GITHUB_ENV` and conditions on both guests. The workflows were written for these trials. Workflows from public projects have not been tried.

GitHub documents its side in the [workflow syntax reference](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax) and the [contexts reference](https://docs.github.com/en/actions/reference/workflows-and-actions/contexts). The table was written against those pages in December 2026.
