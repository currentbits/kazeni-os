# CI workflow reference

[Run CI and configure Forgejo](ci.md)

## Plan a Linux and Windows matrix

Commit a native workflow under `.kazeni/workflows/`. This example creates four independent `test` variants and runs `summarize` after they all succeed. The Windows variants require an owner-prepared runner image.

```yaml
version: 1
name: Verify
triggers: [manual, push, pull_request]
jobs:
  test:
    matrix:
      os: [linux-x64, windows-x64]
      mode: [debug, release]
    runs_on: "${{ matrix.os }}"
    steps:
      - name: "Check ${{ matrix.os }} in ${{ matrix.mode }} mode"
        run: echo "${{ matrix.os }} ${{ matrix.mode }}" > report-${{ matrix.mode }}.txt
    artifacts:
      - name: "report-${{ matrix.os }}-${{ matrix.mode }}.txt"
        path: "report-${{ matrix.mode }}.txt"
  summarize:
    runs_on: linux-x64
    needs: [test]
    steps:
      - run: echo "All variants passed"
```

```sh
python3 -m kazeni ci plan verify.yml --ref HEAD
```

Kazeni varies the last declared axis fastest and assigns IDs `test-1` through `test-4`. The ID suffix is assigned even when a matrix has one variant. Generated IDs must fit within 64 characters and must be distinct from all declared job IDs. Use those generated IDs when requesting logs or artifacts. In the workflow, list original job IDs under `needs` to wait for all variants of those jobs. A dependency transfers files only when the job also declares [inputs](#pass-files-between-jobs).

An `os` axis accepts `linux-x64` and `windows-x64`. Other axes accept unique string values. Axis names start with an ASCII letter or underscore and can also contain digits and hyphens, up to 32 characters total. Values start with an ASCII letter, digit or underscore and can also contain dots and hyphens, up to 64 characters total. Quote numeric-looking strings such as `'3.12'`. A matrix can have up to eight axes. A workflow can have up to 32 jobs after expansion.

Use the literal form `${{ matrix.axis }}` in `runs_on`, step names and commands, artifact names and paths, `env` values of jobs and steps, `outputs`, `working_directory`, and every field of an input. A step `if` can use `matrix.axis` too. Kazeni substitutes these values during planning and applies the usual field limits to the result. Use separate jobs to describe individual combinations outside a Cartesian product. Matrix inclusion and exclusion rules, and expressions in `needs` or `dependencies`, are unsupported. [Values from the run](#use-expressions) work only in `if`, `env` and `outputs`.

Every job requires a platform and at least one step. Job deadlines default to 15 minutes and accept 1 to 60 minutes. A workflow file can occupy up to 128 KiB. Each job can have up to 32 steps and 32 named artifacts. Commands can occupy up to 12 KiB each. Artifacts must be individual regular files inside the checkout. Use slash-separated relative paths on both platforms. On Windows, path components and artifact names must also obey Windows filename restrictions.

### Set environment variables

`env` maps names to strings for the whole workflow, one job or one step. A step value overrides a job value, and a job value overrides a workflow value.

```yaml
version: 1
name: Package
triggers: [manual]
env:
  CONFIGURATION: release
jobs:
  build:
    runs_on: linux-x64
    env:
      CC: gcc
    steps:
      - run: make "$CONFIGURATION"
      - name: Integration tests
        working_directory: tests/integration
        env:
          CC: clang
          LOG_LEVEL: 'debug'
        timeout_minutes: 10
        continue_on_error: true
        run: make check
      - name: Show the compiler log
        if: failure
        run: cat build.log
    artifacts:
      - name: app.tar
        path: dist/app.tar
```

Names use ASCII letters, digits and underscores, start with a letter or underscore and have up to 64 characters. Each level accepts up to 64 names. Values are quoted strings of up to 4 KiB and can contain tabs and line breaks but no other control characters. Quote numbers and words such as `'true'`.

- `PATH` and names that start with `KAZENI_` are refused, whatever their case.
- Names that differ only by case are refused, including across levels. They would be one variable on Windows and two on Linux.
- An empty value sets an empty variable on Linux and removes the variable on Windows, because Windows does not store empty variables.
- Matrix references work at job and step level, not in the workflow's own `env`.
- Values reach the guest as data. Kazeni does not expand `$NAME`, `%NAME%` or commands in them.
- Values are stored with the run and shown in the plan. Do not put secrets in them.

### Control individual steps

| Field | Values | Effect |
| --- | --- | --- |
| `working_directory` | A relative path in the checkout | Starts the step in that directory. The path rules are those of artifacts. The directory must exist when the step starts. A link or junction on the path is refused, even if it points inside the checkout. |
| `id` | A name of up to 64 characters | Lets later steps and the job's `outputs` refer to this step. |
| `if` | `success` (default), `failure`, `always` or [an expression](#use-expressions) | `success` runs while no earlier step has failed the job. `failure` runs only after one has. `always` runs in both cases. |
| `continue_on_error` | `true` or `false` (default) | Records a failure of this step with its exit code but does not fail the job. |
| `timeout_minutes` | 1 to 60 | Stops this step and the processes it started when the time is up. The step then fails with exit code 124. |

A failed step fails the job, even when later `failure` or `always` steps succeed. Steps whose condition does not match are recorded as skipped. A tolerated failure does not count as a failure for later conditions.

Cancelling a run and reaching the job deadline end the job at once. No further step runs, including `always` steps. The job deadline also applies when a step's own limit is longer. Artifacts are collected only from jobs that succeed.

A process started in the background, such as `server &`, keeps running for the later steps of the job. Kazeni ends the step when its shell exits. If a background process still holds the step's output open, the step ends two seconds later and further output from that process is discarded.

On Linux a time limit stops every process in the step's systemd unit, including detached ones. On Windows it stops every process in the step's job object. A step can still leave work running by handing it to another service, for example `systemd-run`, a scheduled task or a Windows service. The guest is destroyed when the job ends.

### Pass values between steps

A step can hand values to later steps through files. Kazeni creates empty files for each step and names them in these variables:

| Variable | Write | Effect |
| --- | --- | --- |
| `KAZENI_OUTPUT` | `name=value` | Later steps read it as `steps.ID.outputs.name`, if this step has an `id`. |
| `KAZENI_ENV` | `name=value` | Sets an environment variable for the later steps of this job. |
| `KAZENI_PATH` | One absolute directory per line | Puts the directory in front of `PATH` for the later steps of this job. The directory added last comes first. |
| `KAZENI_STEP_SUMMARY` | Any text | Adds up to 16 KiB as plain text to the end of the step's log. |

`GITHUB_OUTPUT`, `GITHUB_ENV`, `GITHUB_PATH` and `GITHUB_STEP_SUMMARY` name the same files, so scripts written for GitHub Actions work unchanged. Setting one of these variables in `env` has no effect.

```yaml
version: 1
name: Package
triggers: [manual]
jobs:
  build:
    runs_on: linux-x64
    outputs:
      version: "${{ steps.read.outputs.version }}"
    steps:
      - id: read
        run: |
          echo "version=$(cat VERSION)" >> "$KAZENI_OUTPUT"
          echo "$PWD/tools" >> "$KAZENI_PATH"
      - name: Build
        env:
          VERSION: "${{ steps.read.outputs.version }}"
        run: ./build.sh "$VERSION"
  check:
    runs_on: windows-x64
    needs: [build]
    if: "startsWith(needs.build.outputs.version, '2.')"
    env:
      VERSION: "${{ needs.build.outputs.version }}"
    steps:
      - run: Write-Host "Checking $env:VERSION"
  report:
    runs_on: linux-x64
    needs: [build, check]
    if: "always() && needs.build.result == 'failure'"
    steps:
      - run: echo "The build failed"
```

In PowerShell write `"version=$version" >> $env:KAZENI_OUTPUT`. Use one way of writing to a file throughout a step, because `>>` and `Add-Content` use different text encodings.

For a value with several lines, choose a line that does not occur in it:

```sh
{ echo "notes<<END_OF_NOTES"; cat notes.txt; echo "END_OF_NOTES"; } >> "$KAZENI_OUTPUT"
```

- The files are read when the step ends, also if it failed. If one of them is not valid, the step fails with exit code 1 and nothing from it is used. The step's log gives the reason.
- Names of outputs use letters, digits, `_` and `-`, and ignore case. A name written twice keeps the last value.
- A step's own `env` overrides `KAZENI_ENV`, and `KAZENI_ENV` overrides the `env` of the job and the workflow.
- `KAZENI_ENV` cannot set `PATH`, `BASH_ENV`, `SHELLOPTS`, `BASHOPTS`, `NODE_OPTIONS`, `PSModulePath`, `ComSpec` or names that start with `KAZENI_`, `GITHUB_` or `RUNNER_`.
- The files must be UTF-8 or the UTF-16 that Windows PowerShell writes, without control characters other than tabs and line breaks.
- Values are not secret. Declared job outputs are stored with the run and shown in its log.

| Limit | Value |
| --- | --- |
| One file | 64 KiB |
| One value | 16 KiB |
| Outputs of one step | 64 |
| Variables set through `KAZENI_ENV` in one job | 64, with 32 KiB in total |
| Directories added through `KAZENI_PATH` in one job | 32, each up to 1 KiB long |
| Declared `outputs` of one job | 32, with 32 KiB in total |

### Pass values between jobs

`outputs` maps names to text for the jobs that need this one. The text can use the outputs, outcomes and variables of the job's steps, matrix values and the values of the jobs it needs itself. Nothing else that a step wrote leaves the job.

A job reads `needs.JOB.outputs.NAME` and `needs.JOB.result` of the jobs in its own `needs`. The result is `success`, `failure`, `skipped` or `cancelled`. An expired job counts as `failure`. Outputs are also available if a step failed, as far as the steps wrote them. A job that reached its deadline or was cancelled while its steps ran has none. An output that no step wrote is empty.

**Matrix jobs.** Each variant has its own outputs. Name one of them, such as `needs.test-2.outputs.version`. Planning refuses `needs.test.outputs.version` for a matrix job `test`. GitHub would use the variant that finishes last, so the value could change from run to run. `needs.test.result` does work. It is `failure` if any variant failed.

### Use expressions

An expression compares or combines values during the run. It works in these places:

| Place | Can use |
| --- | --- |
| Step `if` | `steps`, `needs`, `env`, `matrix`, status functions |
| Step `env` | `steps`, `needs`, `env` of the job, `matrix` |
| Job `if` | `needs`, status functions |
| Job `env` | `needs`, `matrix` |
| Job `outputs` | `steps`, `needs`, `env` of the job, `matrix` |

Write `${{ … }}` around it in `env` and `outputs`. In `if` this is optional.

- **Values:** `steps.ID.outputs.NAME`, `steps.ID.outcome`, `steps.ID.conclusion`, `needs.JOB.outputs.NAME`, `needs.JOB.result`, `env.NAME`, text in single quotes, `true` and `false`. `outcome` is `success`, `failure` or `skipped`. `conclusion` is the same, except that it is `success` after a tolerated failure. A step can only refer to steps before it.
- **Operators:** `==`, `!=`, `!`, `&&`, `||` and parentheses. Comparisons ignore case.
- **Functions:** `contains(text, part)`, `startsWith(text, part)` and `endsWith(text, part)`, which ignore case too.
- **Status functions:** `success()`, `failure()` and `always()`. The words `success`, `failure` and `always` mean the same.

Every value is text. A text is true if it is not empty, so `if: steps.read.outputs.changed` also holds for the text `false`. Compare it instead: `steps.read.outputs.changed == 'true'`. Numbers, `<` and `>`, and comparing text with `true` without quotes are refused during planning, and so is a reference to an unknown step, job or declared output.

**Expressions are not allowed in `run`.** A value from a step could contain shell commands. Put it in `env` and use the variable, as in the example above. Kazeni sets the variable as data and never pastes a value into a script. Take care with commands that read a variable as code again, such as `eval`.

### Run jobs under a condition

A job starts once every job in its `needs` has ended and its `if` holds. These rules follow GitHub's:

- Without `if`, or if the condition uses no status function, all jobs before it must have succeeded. This includes the jobs that those jobs needed. If one failed or was skipped, the job is skipped.
- `failure()` holds if any job before it failed. `success()` and `failure()` are both false after a job was only skipped.
- `always()` runs the job in any case. To run a job after a skipped one but not after a failure, use `!failure()`.
- For a matrix job, the condition decides about all variants together, so it cannot use matrix values.
- If a job with `always()` also has [inputs](#pass-files-between-jobs), it fails when the job that makes the files did not succeed.

A job whose condition does not hold is recorded as `skipped`, with the reason. A skipped job does not fail the run: the run succeeds if at least one job succeeded and all others succeeded or were skipped. A run with a failed job fails, even if an `always()` or `failure()` job succeeded after it. If every job was skipped, the run fails, because it checked nothing. GitHub reports success in that case.

Cancelling a run stops everything. Jobs and steps with `always()` do not run then, which differs from GitHub. `cancelled()` is therefore not available.

[Retrying failed jobs](ci.md#retry-only-what-failed) also runs the jobs again that came after a failure, such as a `failure()` report, and evaluates their conditions again. [Per-job dispatch](distributed.md) refuses workflows with job conditions, job outputs or `needs` values. Dispatch the whole workflow to one worker instead. A worker with an older Kazeni version refuses a workflow that uses any of these fields.

### Pass files between jobs

A job can receive artifacts of jobs it needs. Jobs may run on different platforms.

```yaml
version: 1
name: Build and test
triggers: [manual]
jobs:
  build:
    matrix:
      os: [linux-x64, windows-x64]
    runs_on: "${{ matrix.os }}"
    steps:
      - run: python tools/build.py
    artifacts:
      - name: app.zip
        path: dist/app.zip
  test:
    needs: [build]
    runs_on: linux-x64
    inputs:
      - job: build-2
        name: app.zip
        path: downloads/windows-app.zip
    steps:
      - run: python3 -m zipfile -t downloads/windows-app.zip
```

Each input names the producing `job`, the artifact `name` and the `path` for the file in this job's checkout. `inputs` accepts up to 32 entries. Files are in place before the first step starts.

- `needs` lists original job IDs. `job` names one expanded job, so a matrix job needs its suffix, such as `build-2` for the second variant. Planning checks the expanded ID against the expanded `needs`. A matrix consumer can use its own axes, for example `job: "build-${{ matrix.index }}"`.
- Planning fails if the producer does not declare that artifact.
- Before the consumer starts, Kazeni checks the size and SHA-256 of every file. The guest checks them again. A mismatch or a missing file fails that job.
- An input never replaces an existing file or passes through a link. Missing directories are created. `.git` and `.kazeni-deps` are reserved, and the paths of one job must not overlap.
- Files arrive without an executable bit. Run `chmod +x` first if you need it.
- The inputs of one job can total 64 MiB.

[Per-job dispatch](distributed.md) refuses workflows with inputs. Dispatch the whole workflow to one worker instead.

### Keep files between runs

`cache` keeps directories or files of a successful job for later runs, for example downloaded packages or compiler output. It works on Linux and Windows. A job has to work without its caches, because an entry can be missing at any time.

```yaml
version: 1
name: Test
triggers: [manual, push, pull_request]
jobs:
  test:
    runs_on: linux-x64
    cache:
      - key: "npm-${{ hashFiles('**/package-lock.json') }}"
        restore_keys: ["npm-"]
        paths: [~/.npm, node_modules]
    steps:
      - run: ./test.sh
```

| Field | Meaning |
| --- | --- |
| `key` | Text with matrix references and `hashFiles` calls, up to 256 bytes, without commas |
| `restore_keys` | Optional. Up to 8 beginnings of keys, tried in order when no entry has the exact key |
| `paths` | Up to 8 literal paths in the checkout, or below the home directory of the steps with `~/`. Paths of one job must not overlap |

A job can have 8 caches. They are restored after the checkout, approved dependencies and [inputs](#pass-files-between-jobs) are in place, and before the first step.

**Which entry is used.** An entry belongs to one platform and one list of `paths` in that order. Kazeni looks for the exact key, then takes the newest entry whose key starts with the first restore key, then the next. It only considers entries saved by a run of the same commit or one of its ancestors. A branch can therefore use its own entries and those of the history it contains, but not entries saved on another branch before that branch is merged. GitHub instead lets every branch read the newest entries of the default branch. After a squash or rebase merge, entries of the old branch are no longer visible.

**When an entry is saved.** After a job succeeds, if no entry had the exact key and the run is [allowed to save](isolation-review.md#shared-ci-caches). An entry never changes. Change the key to save new contents.

**`hashFiles`** takes up to 8 quoted relative patterns with `*`, `**` and `?`. `**` crosses directories, and a pattern that names a directory covers everything below it. On Windows it ignores case. Kazeni reads the files of the job's commit, or of the commit with the patch applied for a patch check. Uncommitted changes and files made by a step have no effect. The value changes when the contents of a matching file change, but it is not the same value as on GitHub. It is empty if nothing matches. An empty `key` turns the cache off for that run, and an empty restore key is ignored.

**What is kept.** File contents, modification times, symbolic links and long paths. Linux also keeps permissions and hard links. Windows also keeps the read-only, hidden and system attributes, stores each hard link as a separate file and restores a junction as a symbolic link. Sockets, pipes and devices are left out.

**A restored file never replaces an existing one.** If a cached directory contains files that are also in the checkout, the committed files win. GitHub would overwrite them. A cache path that passes through a link in the checkout is refused.

| Limit | Value |
| --- | --- |
| One entry, compressed | 1 GiB |
| New entries of one job | 2 GiB |
| All entries of a project | 10 GiB and 256 entries. The least recently used ones are removed first, but never one that a queued or running job will restore. Anyone who can start push runs can fill the store and so make other branches start without a cache |
| Free host disk space | A Windows job can save only if 12 GiB are free when it starts. A Linux job needs 28 GiB, because its [own disk](ci.md#disk-space-for-linux-jobs) is reserved first. No entry is stored if less than 8 GiB would remain |
| Time | 10 minutes for each restore and each save, within the job's deadline |

In trials on the final 0.49.0 image, a Linux guest saved 105 MB in 2 to 4 seconds and restored it in 1 to 2. With a Windows guest running beside it, each took 11 to 12 seconds. The Windows guest saved 315 MB in 19 to 24 seconds and restored it in 27 to 32. The data was random, which does not compress. Linux caches need an ISO built from this version. With an older one, jobs run without them.

Problems with a cache do not fail the job. A damaged or unusable entry counts as a miss. If an entry cannot be saved, the job still succeeds and its log says why. If the job reaches its deadline while saving, it still succeeds. Cancelling the run then still cancels the job.

Each job records the key, the restored entry, whether a new one was saved, and the time taken. The log starts with this, for example `Cache npm-4f…: restored from npm-9c… (212.4 MiB), saved a new entry (214.0 MiB)`. See [the commands](ci.md#manage-caches) to list and remove entries.

A retry computes the same keys again and can use entries saved since. Jobs reused by `retry --failed` keep their old record. A workflow or job [dispatched to another worker](distributed.md) uses the caches in that worker's own state and never saves there.

### Run service containers

A Linux job can start databases, caches and similar programs from container images before its first step.

```yaml
version: 1
name: Integration
triggers: [manual]
jobs:
  test:
    runs_on: linux-x64
    services:
      db:
        image: postgres:17-alpine
        env:
          POSTGRES_USER: tester
          POSTGRES_DB: shop
          POSTGRES_PASSWORD: only-for-this-test
        ports: ['5433:5432']
        health:
          command: pg_isready -U tester -d shop
          interval_seconds: 2
          retries: 30
      cache:
        image: redis:7-alpine
        ports: [6379]
    steps:
      - run: python3 tests/integration.py --database localhost:5433 --cache localhost:6379
```

| Field | Values |
| --- | --- |
| `image` | An image that the owner has approved. `postgres:17` means `docker.io/library/postgres:17`. A digest such as `name@sha256:…` pins the exact image. |
| `env` | Environment variables for the container, with the rules of [job variables](#set-environment-variables). |
| `ports` | `'5433:5432'` opens port 5432 of the container on the job's `localhost:5433`. `6379` uses the same number for both. TCP only, from 1024 upwards on the job's side. |
| `command` | A list of arguments that replaces the image's default command. |
| `health` | `command` runs in the container's shell. Optional `interval_seconds` (30), `timeout_seconds` (30), `retries` (3) and `start_seconds` (0) have Docker's meaning. |

**The owner approves images.** A workflow never causes a download. `ci plan` and `ci run` refuse a workflow whose images are missing and print the command that adds each one. See [Approve container images](ci.md#approve-container-images).

**Start.** The first step runs when every service is ready. A service with a health check is ready when the check passes. Without `health`, Kazeni uses the check that the image defines, if it has one. Otherwise the service only has to stay up for one second, so add a health check for a program that needs longer. If a service stops or does not become healthy, the job fails, no step runs and the job's log shows the end of the service's output.

**During the job.** Services keep running across steps. They reach each other by their ID, for example `db:5432`, and steps reach them through `localhost` and `ports`. In a [job that runs in a container](#run-the-steps-in-a-container), steps use the ID too. Kazeni does not restart a service that stops later. If a step fails, the job's log also includes the services' output. Service output is not kept when the job succeeds.

**Offline.** The guest has no network interface, so neither the steps nor the containers can reach the internet or your network.

**Secret values.** Service variables are stored with the run, like all workflow text. The plan, the run views and service output hide the values of variables whose names look secret, such as `POSTGRES_PASSWORD` or `API_TOKEN`. Steps can still print them. Use throwaway values.

The image, its layers and the container's files are on the [job's disk](ci.md#disk-space-for-linux-jobs). The guest has 3 GiB of memory for its desktop, the steps and all services. Windows jobs do not support services. [Per-job dispatch](distributed.md) refuses them, and whole-workflow dispatch uses the images that the worker's owner approved.

### Run the steps in a container

A Linux job can run all of its steps inside a container image. Use it for tools that the guest does not have, such as Node.js, Go or a C compiler.

```yaml
version: 1
name: Web tests
triggers: [manual]
jobs:
  test:
    runs_on: linux-x64
    container: node:22-bookworm
    steps:
      - run: node --version
      - run: node --test
  report:
    runs_on: linux-x64
    container:
      image: postgres:17-alpine
      user: root
      env:
        PGUSER: tester
    services:
      db:
        image: postgres:17-alpine
        env: {POSTGRES_USER: tester, POSTGRES_DB: shop, POSTGRES_HOST_AUTH_METHOD: trust}
        health: {command: pg_isready -U tester -d shop, interval_seconds: 2, retries: 30}
    steps:
      - run: psql -h db shop -c 'select 1'
```

| Field | Values |
| --- | --- |
| `image` | An image that the owner has approved, written as for [services](#run-service-containers). `container: IMAGE` is short for a mapping with only this field. |
| `env` | Variables for the whole container, with the rules of [job variables](#set-environment-variables). A variable of the workflow, job or step with the same name wins. |
| `user` | A name or an ID in the image, such as `root` or `'1000:1000'`. The default is the user that the image names, or root. |

`image`, `env` and `user` accept matrix references. The [owner approves the image](ci.md#approve-container-images) first. A job never downloads one, and its steps never run outside the container. If the container cannot start, the job fails before its first step.

**What the steps see.** The checkout is at `/kazeni/work`, where every step starts. `HOME` is `/kazeni/home`, an empty directory on the job's disk, so files in the home directory of the image are not in `~`. `KAZENI_COMMIT` holds the commit ID. The rest of the file system comes from the image. Steps can change it, and later steps see the changes. They cannot see the guest's own files. As on GitHub, the image's entrypoint and command do not run.

**Shell.** Kazeni uses Bash with `-eo pipefail` if the image has it. Otherwise it uses `sh -e`, with `pipefail` if that `sh` supports it. The `sh` of Alpine and BusyBox does, but not every version of Dash. The job's log names the shell. An image with neither, such as a distroless one, is refused. The image needs no other program.

**File ownership.** The checkout and the home directory belong to the container's user, so an image with a user such as `node` can write to them. When the last step has ended, Kazeni stops the container and takes the files back. Artifacts and caches can therefore include files that other users of the container made.

**What stays the same.** [Conditions](#use-expressions), `continue_on_error`, [outputs and variables](#pass-values-between-steps), `working_directory`, time limits, live logs, cancellation, [inputs](#pass-files-between-jobs), [dependencies](#request-a-dependency), artifacts and [caches](#keep-files-between-runs) work as in other jobs. A time limit stops everything that the step started in the container and leaves processes of earlier steps running. Directories added through `KAZENI_PATH` come before the `PATH` of the image. In `cache`, `~/` means the container's home directory. A cache entry does not record the image, so put its name in the key if the files depend on it.

**Services.** Steps reach a service by its ID and the port inside its container, such as `db:5432`. They do not need `ports`, and `localhost` is the job's own container. Without services the container has no network at all, only its own `localhost`.

Windows jobs cannot use `container`. [Per-job dispatch](distributed.md) refuses it, and whole-workflow dispatch uses the image that the worker's owner approved. The image is unpacked on the [job's disk](ci.md#disk-space-for-linux-jobs) for each job. See [how long that takes](ci.md#container-start-time).

### Not supported in native workflows

The execution of GitHub actions is planned. Workflow `version` stays 1. A Kazeni version without the fields described above refuses a workflow that uses them.

### Request a dependency

Add a job-level list such as `dependencies: [toolchain.v1, test-data]` to request inputs by name. Use up to 16 unique names per job. Names use ASCII letters, digits, underscores, dots and hyphens, start with a letter, digit or underscore, and contain at most 64 characters. They are unique ignoring case. Trailing dots and reserved Windows filenames are rejected on either platform.

The host owner maps names to immutable files in the CI dependency policy. Repository workflows supply only the names. The same list applies to each variant of a matrix job. See the [CI setup guide](ci.md).

## Import a GitHub Actions workflow

```sh
python3 -m kazeni --repo /path/to/checkout ci import ci.yml --output ci.yml
```

This translates `.github/workflows/ci.yml` at `HEAD` into `.kazeni/workflows/ci.yml` and reports every difference. The import is refused if a part that affects the result cannot be translated. The [compatibility report](actions-compatibility.md) lists the supported features and the options.

## Review a GitHub Actions workflow

```sh
python3 -m kazeni --repo /path/to/checkout ci analyze ci.yml --ref HEAD
```

The analyzer reads `.github/workflows/ci.yml` at the resolved commit and emits a JSON report. Each finding includes a feature, status, YAML path, one-based line and column, impact and suggested remedy. Sequence indices in YAML paths are one-based. The report inventories triggers and filters, jobs, runner labels, matrix syntax, commands, common action types, and GitHub-specific options and contexts. Use its findings to write and test a native workflow. The analyzer performs no translation, execution, downloads or action lookups. Use `ci import` to translate the file. Its classifications describe syntax and behavior visible in the file. [GitHub workflow syntax](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax) · [Action metadata syntax](https://docs.github.com/en/actions/reference/workflows-and-actions/metadata-syntax)

| Status | Meaning |
| --- | --- |
| `native` | Kazeni has a corresponding capability. Verify the command and its toolchain in the target guest. |
| `translated` | The report describes a manual native equivalent, such as a supported trigger or a runner target. |
| `requires_integration` | The operation needs separately configured tooling or owner policy, such as an approved dependency or a credentialed API operation. |
| `unsupported` | This GitHub behavior has no native equivalent the analyzer can identify. |

Analysis rejects malformed YAML, duplicate keys, aliases, anchors, explicit tags, directives, multiple documents and over-limit inputs. Findings do not change the command's successful exit status. Use the report contents to decide what must change before migration.
