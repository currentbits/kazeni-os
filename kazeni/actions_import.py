"""Translate a committed GitHub Actions workflow into the native format, with a report.

Nothing is executed, downloaded or looked up. Every key in the source ends up in
the report as translated, translated with a stated difference, or not translated.
A part that cannot be translated is never dropped quietly: the import is refused,
or in partial mode the affected step or job fails with an explanation.
"""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field as attribute
from fnmatch import fnmatchcase
from fractions import Fraction
from itertools import product
from math import prod
import posixpath
import re
import shlex

import yaml

from . import actions_values as runtime, workflow
from .actions_expr import Unknown, arguments, condition, interpolate, reference, scalar, show, to_text
from .compat import _ActionsLoader, _LINUX_RUNNER, _WINDOWS_RUNNER, _field


T, D, U = "translated", "translated_with_difference", "not_translated"
LABELS = {T: "Translated", D: "Translated with a difference", U: "Not translated"}
MAX_ENV = 64
MAX_ENV_BYTES = 4096
MAX_COMBINATIONS = 256
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")

# feature: (group, GitHub Actions feature, possible statuses, native equivalent, difference or reason)
# docs/actions-compatibility.md is generated from this table. Run this module to print it.
FEATURES = {
    "push": ("Triggers", "`push`", (D,), "`push`",
             "The Forgejo relay ignores tag pushes. GitHub runs a workflow for them unless filters say otherwise."),
    "pull_request": ("Triggers", "`pull_request`", (D, U), "`pull_request`",
                     "Kazeni tests the head commit. GitHub tests the result of merging it. Runs start when a pull "
                     "request is opened, reopened or updated. Other activity types are not translated."),
    "workflow_dispatch": ("Triggers", "`workflow_dispatch`", (T,), "`manual`", ""),
    "trigger_filter": ("Triggers", "`branches`, `paths` and activity type filters", (D,), "None",
                       "The workflow runs more often than on GitHub, because the filter is not applied."),
    "tag_filter": ("Triggers", "`tags` and `tags-ignore`", (U,), "None",
                   "Tag pushes start no run. A `push` trigger limited to tags is left out."),
    "dispatch_input": ("Triggers", "`workflow_dispatch` inputs", (U,), "None",
                       "Manual runs take no inputs. Each use of an input is reported where it occurs."),
    "manual": ("Triggers", "No `workflow_dispatch`", (D,), "`manual`",
               "`manual` is added, so you can also start the workflow yourself. Objectives and other workers need it."),
    "event_other": ("Triggers", "`schedule`, `release`, `workflow_call` and all other events", (U,), "None",
                    "Import is refused if no supported trigger remains."),

    "workflow_name": ("Workflow", "`name`", (T, D), "`name`",
                      "The file name is used if there is none. Names are limited to 128 bytes."),
    "run_name": ("Workflow", "`run-name`", (U,), "None", "Display only. It does not block an import."),
    "env": ("Workflow", "`env` on the workflow, a job or a step", (T, D, U), "`env`",
            "Values must be known before the run. `PATH` and names starting with `KAZENI_`, `GITHUB_` or `RUNNER_` "
            "cannot be set. `CI` is set to `true`, as on GitHub."),
    "defaults": ("Workflow", "`defaults.run`", (T,), "Applied to each `run` step", ""),
    "permissions": ("Workflow", "`permissions`", (U,), "None",
                    "Guests receive no token, so there is nothing to restrict. It does not block an import."),
    "concurrency": ("Workflow", "`concurrency`", (U,), "None",
                    "Runs do not cancel or wait for each other. It does not block an import."),

    "job_name": ("Jobs", "Job `name`", (D,), "Job ID", "Kazeni shows the job ID. The display name is not kept."),
    "job_id": ("Jobs", "Long job IDs", (D,), "Job ID", "IDs are shortened to 64 characters."),
    "needs": ("Jobs", "`needs`", (T,), "`needs`", ""),
    "runner_linux": ("Jobs", "`runs-on: ubuntu-*`", (D,), "`linux-x64`",
                     "The guest is based on Arch Linux, not Ubuntu. Every Ubuntu label selects the same guest. It has "
                     "no network and far fewer tools."),
    "runner_windows": ("Jobs", "`runs-on: windows-*`", (D,), "`windows-x64`",
                       "The guest is the image you prepared. Its Windows edition and tools can differ from GitHub's."),
    "runner_other": ("Jobs", "macOS, ARM, self-hosted, grouped and larger runners", (U,), "None", ""),
    "timeout": ("Jobs", "Job `timeout-minutes`", (D, U), "`timeout_minutes`",
                "The limit is 60 minutes. GitHub allows 360 by default. Kazeni also counts time spent queuing, "
                "booting and collecting artifacts."),
    "matrix": ("Jobs", "`strategy.matrix`", (T, D, U), "`matrix`, or one job per combination",
               "Values must be written out in the file. A workflow can have 32 jobs after expansion. IDs end in the "
               "combination's number."),
    "matrix_rules": ("Jobs", "`matrix.include` and `matrix.exclude`", (T, U), "One job per combination",
                     "Rules that depend on comparing different types, such as a number with text, are not translated."),
    "fail_fast": ("Jobs", "`strategy.fail-fast`", (T, D), "None",
                  "Kazeni always lets the other combinations finish. The run still fails."),
    "max_parallel": ("Jobs", "`strategy.max-parallel`", (U,), "None",
                     "The host's VM budget decides. It does not block an import."),
    "job_if": ("Jobs", "Job `if`", (T, D, U), "`if`",
               "It can use `success()`, `failure()`, `always()` and the results and outputs of the jobs in `needs`. "
               "Other parts must have a fixed value. A job that can never run is left out. After a cancellation no "
               "more jobs start, also not with `always()`."),
    "job_continue_on_error": ("Jobs", "Job `continue-on-error`", (T, U), "None",
                              "Only `false` is translated."),
    "job_outputs": ("Jobs", "Job `outputs`", (T, U), "`outputs`",
                    "Outputs of a matrix with several combinations are not translated, because the last one to finish "
                    "decides on GitHub. An output that is not translated only blocks the import where it is used."),
    "environment": ("Jobs", "`environment`", (U,), "None",
                    "Approvals, protection rules and environment secrets do not exist in Kazeni CI."),
    "container": ("Jobs", "`container`, as text or with `image` and `env`", (D, U), "`container`",
                  "The owner approves the image with `kazeni ci containers pull IMAGE`, and jobs use the copy pulled "
                  "then. The checkout is at `/kazeni/work`. Jobs on Windows cannot run in a container, as on GitHub."),
    "container_option": ("Jobs", "`container.options`, `volumes`, `credentials` and `ports`", (T, D, U), "`user`",
                         "`--user` and `--init` are translated. Every other option is reported. `ports` have no "
                         "effect. Only empty `volumes` and `credentials` are accepted."),
    "services": ("Jobs", "`services`", (D, U), "`services`",
                 "The owner approves each image with `kazeni ci containers pull IMAGE`, and jobs use the copy pulled "
                 "then. Services are offline. GitHub also waits for a health check built into an image. Jobs on "
                 "Windows cannot have services, as on GitHub."),
    "service_ports": ("Jobs", "`services.<id>.ports`", (T, D, U), "`ports`",
                      "Both ports must be fixed, as in `5433:5432`. The port on the runner must be 1024 or higher. "
                      "Random ports, ranges and UDP are not translated. A job in a container needs no port, because its "
                      "steps reach a service by its ID."),
    "service_health": ("Jobs", "Health check in `services.<id>.options`", (T, D, U), "`health`",
                       "`--health-cmd`, `--health-interval`, `--health-timeout`, `--health-retries` and "
                       "`--health-start-period`. Times are rounded up to whole seconds. Settings you leave out use "
                       "Docker's defaults, not those of the image."),
    "service_command": ("Jobs", "`services.<id>.command`", (T, U), "`command`", "It is split as on GitHub."),
    "service_option": ("Jobs", "Other `options`, `volumes`, `credentials` and `entrypoint`", (T, U), "None",
                       "Only empty settings are accepted. The owner signs in to a private registry when pulling the "
                       "image."),
    "reusable_workflow": ("Jobs", "Reusable workflows (`jobs.<id>.uses`)", (U,), "None",
                          "The called workflow is not read."),

    "run_bash": ("Commands", "`run` with Bash on Linux", (T,), "`run`",
                 "GitHub's default shell does not set `pipefail`, but Kazeni does. The import turns it off where a "
                 "command uses a pipe, so the result stays the same."),
    "run_sh": ("Commands", "`shell: sh` on Linux, the default in a container", (T, D), "`run` with a script file",
               "`sh` is Bash in POSIX mode on Arch Linux. It is Dash on Ubuntu. A container uses its own `sh`."),
    "run_powershell": ("Commands", "`shell: powershell` on Windows", (T,), "`run`", ""),
    "run_pwsh": ("Commands", "`run` with PowerShell 7 on Windows, the default", (D, U), "`run`",
                 "Kazeni uses Windows PowerShell 5.1. `>` and `Out-File` write UTF-16, and `2>&1` on a program can "
                 "stop the step. Commands using `&&`, `||`, `??`, `$IsWindows` or `-Parallel` are not translated."),
    "run_cmd": ("Commands", "`shell: cmd` on Windows", (T, U), "`run` with a script file",
                "A line starting with `'@` is not translated."),
    "run_bash_windows": ("Commands", "`shell: bash` on Windows", (D, U), "`run` with a script file",
                         "It needs Git for Windows in the image, in its default location."),
    "run_python": ("Commands", "`shell: python`", (D, U), "`run` with a script file",
                   "It uses the Python in the image or the job's container."),
    "run_other": ("Commands", "PowerShell on Linux and custom shells", (U,), "None", ""),
    "network": ("Commands", "Commands that use the network", (D,), "`run`",
                "Guests are offline, so the command fails unless its packages are in the repository or an approved "
                "dependency. The import recognises common package managers and download tools."),
    "missing_tool": ("Commands", "Tools installed on GitHub's runners", (D,), "`run`",
                     "The import warns about common tools that the Linux image does not have, such as compilers and "
                     "Node.js. It gives no warning for a job that runs in a container."),
    "runner_file": ("Commands", "`GITHUB_OUTPUT`, `GITHUB_ENV`, `GITHUB_PATH`", (T,), "The same files",
                    "Kazeni has tighter limits for names and sizes, and fails the step if a file breaks them."),
    "step_summary": ("Commands", "`GITHUB_STEP_SUMMARY`", (D,), "Log text",
                     "The first 16 KiB appear as plain text at the end of the step's log."),
    "runner_command": ("Commands", "`GITHUB_STATE`, `::add-mask::`, `::set-output::`, `::set-env::`, `::add-path::`",
                       (U,), "None", "Use `GITHUB_OUTPUT`, `GITHUB_ENV` or `GITHUB_PATH`. Kazeni cannot mask a value."),
    "log_command": ("Commands", "`::error::`, `::warning::`, `::notice::`, `::group::`", (D,), "Log text",
                    "The line appears in the log as plain text."),
    "runner_variable": ("Commands", "`GITHUB_SHA`, `RUNNER_OS`, `RUNNER_ARCH`", (T,), "Set in the step",
                        "`GITHUB_SHA` is available on Linux only."),
    "runner_variable_other": ("Commands", "Other `GITHUB_*`, `RUNNER_*` and `ACTIONS_*` variables", (U,), "None", ""),

    "step_name": ("Steps", "Step `name`", (T, D), "`name`", "Names are limited to 128 bytes. An expression that is "
                  "not known before the run removes the name."),
    "step_id": ("Steps", "Step `id`", (T, U), "`id`", "IDs are limited to 64 characters."),
    "step_if": ("Steps", "Step `if`", (T, D, U), "`if`",
                "It can use `success()`, `failure()`, `always()`, earlier steps, `needs` and `env`. Other parts must "
                "have a fixed value. A step that can never run is left out. After a cancellation the guest is "
                "destroyed, so no step runs. Actions that become native settings cannot depend on the run."),
    "step_continue_on_error": ("Steps", "Step `continue-on-error`", (T, D, U), "`continue_on_error`",
                               "Actions that become native settings ignore it."),
    "step_timeout": ("Steps", "Step `timeout-minutes`", (T, D, U), "`timeout_minutes`",
                     "The limit is 60 minutes. Actions that become native settings ignore it."),
    "working_directory": ("Steps", "`working-directory`", (T, U), "`working_directory`",
                          "It must be a relative path inside the checkout that is known before the run."),

    "checkout": ("Actions", "`actions/checkout`", (D, U), "Every job starts with the commit",
                 "The checkout has no Git history, tags, submodules or LFS files, and no `.git` directory on Windows. "
                 "`export-ignore` rules apply. A second checkout is not translated."),
    "checkout_option": ("Actions", "`actions/checkout` options", (T, U), "None",
                        "`fetch-depth: 0`, `submodules`, `lfs`, `path`, `repository`, `token` and other refs are not "
                        "translated."),
    "setup_tool": ("Actions", "`setup-node`, `setup-python`, `setup-go`, `setup-dotnet`, `setup-msbuild`, "
                   "`dtolnay/rust-toolchain`, `actions-rs/toolchain`", (D, U), "A step that checks the version",
                   "Nothing is installed. The step fails if the image has another version. The Linux image provides "
                   "only Python, so other tools are translated only for a job in a container. The step then checks "
                   "the container."),
    "setup_option": ("Actions", "Options of these setup actions", (T, D, U), "Part of the version check",
                     "Versions must be exact or a prefix such as `20` or `3.12.x`. Version ranges and version files "
                     "are not translated. `latest`, `stable` and `lts/*` accept the version in the image."),
    "upload": ("Actions", "`actions/upload-artifact` with one file", (D, U), "`artifacts`",
               "The file is collected at the end of the job, and only if the whole job succeeds. A missing file fails "
               "the job. Smaller size limits apply."),
    "upload_path": ("Actions", "`upload-artifact` with a directory, a pattern or several files", (U,), "None",
                    "Pack the files into one archive first. A path without a file extension counts as a directory."),
    "upload_option": ("Actions", "`upload-artifact` options", (T, D, U), "None",
                      "Kazeni's own retention settings apply."),
    "download": ("Actions", "`actions/download-artifact` from a job in `needs`", (D, U), "`inputs`",
                 "Files are copied before the first step. The job fails if a file already exists at that path. "
                 "Artifacts from other runs or repositories are not translated."),
    "cache": ("Actions", "`actions/cache`, or `cache/restore` with `cache/save` in the same job", (D, U), "`cache`",
              "It is restored before the first step, and saved at the end if the whole job succeeds. Without a hit, a "
              "workflow has to work anyway, so a cache that cannot be translated is left out and does not block an "
              "import."),
    "cache_option": ("Actions", "`actions/cache` options", (T, D, U), "`key`, `paths`, `restore_keys`",
                     "Paths must be plain paths in the checkout or below `~/`. `fail-on-cache-miss: true` blocks the "
                     "import. A cache with `lookup-only` is left out."),
    "setup_cache": ("Actions", "`cache` option of the setup actions", (T, D, U), "`cache`",
                    "Translated on Windows for npm, pip, Go and NuGet, in their default directories. Go uses a cache "
                    "unless it is turned off. Yarn, pnpm and all others start empty, and so does the automatic npm "
                    "cache of `setup-node`."),
    "action_other": ("Actions", "Other actions, including local, Docker and composite actions", (U,), "None",
                     "Their code is not read or run."),

    "expression_static": ("Expressions", "`matrix.*`, `env.*`, `runner.os`, `runner.arch`, operators, `contains`, "
                          "`startsWith`, `endsWith`", (T,), "The resulting text",
                          "The value must be known before the run."),
    "expression_run": ("Expressions", "`steps.<id>.outputs`, `outcome` and `conclusion`, `needs.<job>.outputs` and "
                       "`result`, and `env` after a step wrote to `GITHUB_ENV`", (T, D, U), "Native expressions",
                       "In conditions, `env` and job `outputs`. In a command, the value goes into a variable. "
                       "Characters such as quotes and `$` in it are then plain text, but GitHub pastes them into the "
                       "script. `shell: cmd`, `shell: python`, PowerShell outside quotes and unclear quoting are not "
                       "translated. A script that the workflow calls can change `env` without the import noticing."),
    "expression_sha": ("Expressions", "`github.sha`", (T, D, U), "The commit, read inside the guest",
                       "Translated in Linux commands. In an artifact name it becomes the text `commit`. It is not "
                       "translated elsewhere or on Windows. For a pull request it is the head commit."),
    "hash_files": ("Expressions", "`hashFiles` in the key of a cache", (D, U), "`hashFiles`",
                   "Only committed files count. GitHub also sees files that earlier steps made. Patterns can use `*`, "
                   "`**` and `?`."),
    "cache_hit": ("Expressions", "`steps.*.outputs.cache-hit`", (D,), "No cache",
                  "The result of a lookup is not known before the run. If a workflow reads it, the cache is left out "
                  "and every run behaves like one without a hit."),
    "service_context": ("Expressions", "`job.services.*.ports`", (T,), "The port number", ""),
    "secrets": ("Expressions", "`secrets.*`, `github.token`, `GITHUB_TOKEN`", (U,), "None",
                "Guests receive no secrets or tokens."),
    "expression_other": ("Expressions", "All other contexts and functions", (U,), "None",
                         "This includes `github.ref`, `github.event`, `inputs`, `vars`, outputs of actions and "
                         "`fromJSON`."),

    "limit": ("Other", "Files that exceed a native limit", (U,), "None",
              "Limits include 32 jobs, 32 steps per job and 12 KiB per command."),
    "unknown_field": ("Other", "Any other key", (U,), "None", "The import is refused."),
}

# What the bundled Linux image provides (iso/packages.x86_64) and what scripts/windows-tools.json installs.
LINUX_IMAGE = {"python": "3.14"}
WINDOWS_IMAGE = {"node": "26", "python": "3.14", "go": "1.27", "dotnet": "10.0", "rust": "1.100", "msbuild": "18"}
_LINUX_MISSING = {
    "apt", "apt-get", "bundle", "c++", "cargo", "cc", "clang", "clang++", "cmake", "composer", "ctest", "docker",
    "dotnet", "g++", "gcc", "gem", "gh", "go", "gradle", "helm", "java", "javac", "kubectl", "make", "meson", "mvn",
    "ninja", "node", "npm", "npx", "php", "pip", "pip3", "pnpm", "pwsh", "ruby", "rustc", "rustup", "unzip", "yarn",
    "zip",
}
_SETUP = {
    "actions/setup-node": ("node", "node-version", {"check-latest", "cache-dependency-path"}),
    "actions/setup-python": ("python", "python-version", {"check-latest", "cache-dependency-path",
                                                           "allow-prereleases"}),
    "actions/setup-go": ("go", "go-version", {"check-latest", "cache-dependency-path"}),
    "actions/setup-dotnet": ("dotnet", "dotnet-version", {"cache-dependency-path"}),
    "microsoft/setup-msbuild": ("msbuild", None, set()),
    "dtolnay/rust-toolchain": ("rust", "toolchain", set()),
    "actions-rs/toolchain": ("rust", "toolchain", {"profile", "override", "default"}),
}
_VERSION_COMMAND = {"node": "node --version", "python": "python --version", "go": "go version",
                    "rust": "rustc --version", "msbuild": "msbuild -version -nologo"}
_CONTAINER_VERSION = {**{tool: _VERSION_COMMAND[tool] for tool in ("node", "python", "go", "rust")},
                      "dotnet": "dotnet --list-sdks"}
_MOVING = {"", "*", "x", "latest", "stable", "current", "node", "lts", "lts/*"}
_VERSION = re.compile(r"v?([0-9]{1,6}(?:\.[0-9]{1,6}){0,2})(?:\.[x*]){0,2}")

# The default directories of the tools in the Windows image, and the files that name a project's dependencies.
_SETUP_CACHE = {
    ("node", "npm"): (["~/AppData/Local/npm-cache"], ["package-lock.json", "npm-shrinkwrap.json", "yarn.lock"]),
    ("python", "pip"): (["~/AppData/Local/pip/Cache"], ["**/requirements.txt", "**/pyproject.toml"]),
    ("go", "true"): (["~/go/pkg/mod", "~/AppData/Local/go-build"], ["go.mod", "go.sum"]),
    ("dotnet", "true"): (["~/.nuget/packages"], ["packages.lock.json"]),
}
# hashFiles includes everything below a directory. Only a name that is clearly a file is taken as one.
_FILE_NAME = re.compile(
    r"[^/]+\.(?:json5?|jsonc|ya?ml|toml|lockb?|lockfile|resolved|mod|sum|work|txt|xml|gradle|kts?|properties|cfg|ini"
    r"|conf|config|in|py|rb|gemspec|podspec|[cm]?[jt]sx?|cs|csproj|fsproj|vbproj|vcxproj|props|targets|slnx?|go|rs|cc?"
    r"|h|cpp|hpp|cxx|cmake|java|scala|sbt|swift|php|sh|ps1|sql|md|nix|bazel|bzl|proto|css|scss|html|vue|svelte)"
    r"|(?:Docker|Make|Gem|Pip|Pod|Cart|Brew|Rake|Just|Proc|Jenkins)file|gradlew|mvnw")
_DURATION = re.compile(r"([0-9]+(?:\.[0-9]*)?|\.[0-9]+)(ns|us|µs|μs|ms|s|m|h)")
_SECONDS = {"ns": Fraction(1, 10 ** 9), "us": Fraction(1, 10 ** 6), "µs": Fraction(1, 10 ** 6),
            "μs": Fraction(1, 10 ** 6), "ms": Fraction(1, 1000), "s": 1, "m": 60, "h": 3600}
_HEALTH = {"interval": ("interval_seconds", 1, 300), "timeout": ("timeout_seconds", 1, 300),
           "start-period": ("start_seconds", 0, 600)}

# A sourced script or eval inherits pipefail too.
_PIPES = re.compile(r"(?<!\|)\|(?!\|)|\b(?:source|eval)\b|(?<![\w.])\.\s")
_WORKSPACE = re.compile(r"\A\s*\$\{\{\s*github\.workspace\s*\}\}(?:[/\\]|\Z)")
_HEAD_SHA = re.compile(r"\s*\$\{\{\s*(?:github\.event\.pull_request\.head\.sha(?:\s*\|\|\s*github\.sha)?"
                       r"|github\.sha)\s*\}\}\s*")
_RUNNER_FILES = {"GITHUB_OUTPUT", "GITHUB_ENV", "GITHUB_PATH", "GITHUB_STEP_SUMMARY"}
_RUNNER_COMMAND = re.compile(r"\bGITHUB_STATE\b"
                             r"|(?<![\w:])(?i:::(?:set-output|save-state|set-env|add-path|add-mask|stop-commands))\b")
MAX_SCANNED = 256 * 1024
_LOG_COMMAND = re.compile(r"(?<![\w:])::(?:error|warning|notice|debug|group|endgroup)\b", re.I)
_RUNNER_VARIABLE = re.compile(r"\b(?:GITHUB|RUNNER|ACTIONS)_[A-Z0-9_]+\b"
                              r"|(?i:(?<=env:)(?:github|runner|actions)_\w+)")
# Windows finds these in any case. `$github_ref` is an ordinary PowerShell variable, and other names are left alone.
_WINDOWS_VARIABLE = re.compile(
    r"(?<![\w$])(?<!\$\{)(?:GITHUB_(?:ENV|OUTPUT|PATH|STATE|STEP_SUMMARY|TOKEN|ACTION|ACTION_PATH|ACTION_REPOSITORY|ACTIONS"
    r"|ACTOR|ACTOR_ID|API_URL|BASE_REF|EVENT_NAME|EVENT_PATH|GRAPHQL_URL|HEAD_REF|JOB|REF|REF_NAME|REF_PROTECTED"
    r"|REF_TYPE|REPOSITORY|REPOSITORY_ID|REPOSITORY_OWNER|REPOSITORY_OWNER_ID|RETENTION_DAYS|RUN_ATTEMPT|RUN_ID"
    r"|RUN_NUMBER|SERVER_URL|SHA|TRIGGERING_ACTOR|WORKFLOW|WORKFLOW_REF|WORKFLOW_SHA|WORKSPACE)"
    r"|RUNNER_(?:ARCH|DEBUG|ENVIRONMENT|NAME|OS|TEMP|TOOL_CACHE|WORKSPACE)"
    r"|ACTIONS_(?:RUNTIME|RESULTS|CACHE|ID_TOKEN_REQUEST)_(?:URL|TOKEN))(?!\w)", re.I)
_STATIC_VARIABLES = {"RUNNER_OS": {"linux-x64": "Linux", "windows-x64": "Windows"},
                     "RUNNER_ARCH": {"linux-x64": "X64", "windows-x64": "X64"}}
_PWSH = re.compile(r"&&|\|\||\?\?|\$Is(?:Windows|Linux|MacOS|CoreCLR)\b|-Parallel\b", re.I)
# The end of the text ends a match, so that an open quote is only scanned once. Such text is kept.
_PWSH_QUOTED = re.compile(r"'[^']*('|\Z)|\"(?:[^\"`]|`.)*+(\"|`?\Z)|<#.*?(#>|\Z)|#[^\n]*", re.S)
_HERE_END = re.compile(r"^[^\S\n]*['‘’‚‛]@", re.M)
# These run on one line at a time. The bounds keep hostile input from taking quadratic time.
_COMMAND_START = (r"(?:^|[;&|(]|\b(?:then|do|else)\b)\s*(?:sudo\s+(?:-\w{1,40}\s+){0,9})?"
                  r"(?:[A-Za-z_]\w{0,63}=\S{0,200}\s+){0,9}")
_COMMAND_WORD = re.compile(_COMMAND_START + r"([A-Za-z][\w.+-]{0,63})(?=[\s;&|)]|$)")
_NETWORK = re.compile(_COMMAND_START + r"""(
    (?:npm|pnpm)\s+(?:ci|i|install|add|update|publish|audit|exec|dlx)\b | npx\s+\S+
    | yarn(?=\s*(?:$|[;&|])|\s+(?:install|add|dlx|--\S+)) | bun\s+(?:install|add|x)\b | bunx\s+\S+
    | corepack\s+\w+
    | (?:python[0-9.]*\s+-m\s+)?pip[0-9.]*\s+(?:install|download|wheel)\b | pipx\s+(?:install|run)\b
    | uv\s+(?:sync|run|add|lock|pip|tool|python)\b | uvx\s+\S+ | poetry\s+(?:install|add|update|lock|publish)\b
    | (?:pipenv|conda|mamba)\s+(?:install|env|update|sync)\b
    | cargo\s+(?:fetch|install|update|publish|audit|binstall|build|b|test|t|check|c|clippy|run|r|doc|bench)\b
    | go\s+(?:get|install|mod\s+(?:download|tidy|verify)|build|test|vet|run|generate)\b
    | dotnet\s+(?:restore|build|test|publish|run|pack|tool|nuget|workload)\b | nuget\s+(?:install|restore|push)\b
    | (?:apt|apt-get|dnf|yum|apk|brew|choco|winget|scoop|snap|vcpkg)\s+(?:-\S{1,99}\s+){0,9}(?:install|update|upgrade|add)\b
    | pacman\s+-S\w* | (?:gem|bundle|composer)\s+(?:install|update|push|require)\b
    | \S{0,200}(?:mvnw?|gradlew?)(?:\.bat|\.cmd)?\s+\S+
    | (?:curl|wget|iwr|irm|Invoke-WebRequest|Invoke-RestMethod|Start-BitsTransfer)\s+\S+
    | git\s+(?:clone|fetch|pull|push|submodule|ls-remote|lfs)\b | docker\s+(?:pull|push|build|run|login|compose)\b
    | (?:gh|aws|az|gcloud|ssh|scp|rsync|kubectl|helm|twine|vercel|netlify|codecov)\s+\S+ | rustup\s+\S+
    | terraform\s+(?:init|plan|apply)\b
)""", re.X | re.I)


class _Stop(Exception):
    """The step or job being translated cannot continue. The reasons are already in the report."""


class _Report:
    def __init__(self):
        self.entries = {}
        self.covered = set()
        self.peers = {}

    def note(self, node, path, feature, status, text, *, required=False, job="", covers=True):
        if status not in FEATURES[feature][2]:
            raise AssertionError(f"{feature} is not documented as {status}")
        entry = self.entries.setdefault(path, {
            "line": node.start_mark.line + 1, "column": node.start_mark.column + 1, "notes": {}})
        jobs = entry["notes"].setdefault((feature, status, required, text), [])
        if job not in jobs:
            jobs.append(job)
        if covers:
            self.covered.add(path)

    def rows(self):
        order = [T, D, U]
        result = []
        for path, entry in self.entries.items():
            worst = max(entry["notes"], key=lambda note: (order.index(note[1]), note[2]))
            found = {job for jobs in entry["notes"].values() for job in jobs if job}
            everywhere = found.union(*(self.peers.get(job, ()) for job in found))
            notes = []
            for (_, status, _, text), jobs in entry["notes"].items():
                if text and (status != T or worst[1] == T or len(jobs) < len(everywhere)):
                    some = "" if set(jobs) >= everywhere or not all(jobs) else f" (Only in {', '.join(jobs)}.)"
                    notes.append(text + some)
            result.append({"path": path, "line": entry["line"], "column": entry["column"], "feature": worst[0],
                           "status": worst[1], "required": worst[2], "notes": notes})
        return sorted(result, key=lambda row: (row["line"], row["column"], row["path"]))


def _invalid(path, text):
    return ValueError(f"This is not a valid GitHub Actions workflow. {path} {text}.")


def _items(node, path):
    if isinstance(node, yaml.ScalarNode) and scalar(node) is None:
        return {}
    if not isinstance(node, yaml.MappingNode):
        raise _invalid(path, "must be a mapping")
    return {key.value: (key, value) for key, value in node.value}


def _scalar(node, path):
    if not isinstance(node, yaml.ScalarNode):
        raise _invalid(path, "must be a single value")
    return scalar(node)


def _label(text, limit=128):
    text = show(text, limit)
    while len(text.encode("utf-8")) > limit:
        text = text[:-2] + "…"
    return text


def _relative(text, platform, feature):
    """Return a literal path inside the checkout in the form that native workflows accept."""
    path = text.strip()
    if platform == "windows-x64":
        path = path.replace("\\", "/")
    if path.startswith("/") or path.startswith("~"):
        raise Unknown(feature, f"The path {show(path)} is outside the checkout.")
    parts = [part for part in path.split("/") if part not in {"", "."}]
    for part in parts:
        if (part == ".." or not part.isprintable() or any(char in part for char in "\\:*?[]")
                or len(part.encode("utf-8")) > 255
                or platform == "windows-x64" and not workflow._windows_component(part)):
            raise Unknown(feature, f"The path {show(path)} is not a plain relative path.")
    if len("/".join(parts).encode("utf-8")) > 512:
        raise Unknown(feature, "The path is too long.")
    return "/".join(parts)


def _ps_quote(text):
    return "'" + re.sub("(['‘’‚‛])", r"\1\1", text) + "'"


def _unquoted(match):
    return match[0] if not match[0].startswith("#") and not any(match.groups()) else "''"


def _failing(platform, name, reasons):
    text = show("Not translated from GitHub Actions. " + " ".join(dict.fromkeys(reasons)), 1000)
    if platform == "windows-x64":
        run = f"[Console]::Error.WriteLine({_ps_quote(text)})\nexit 1"
    else:
        run = f"printf '%s\\n' {shlex.quote(text)} >&2\nexit 1"
    return {"name": _label("Not translated: " + name), "run": run}


def _unused(base, text):
    while base in text:
        base += "_"
    return base


def _linux_file(script, runner, token, commit='$(jq -er .commit "$XDG_RUNTIME_DIR/kazeni-agent.json")'):
    end = _unused("KAZENI_SCRIPT", script)
    # The import refuses KAZENI_ names in env, so these cannot replace a variable of the workflow.
    lines = ["KAZENI_FILE=$(mktemp)", f"cat > \"$KAZENI_FILE\" <<'{end}'", script.rstrip("\n"), end]
    if token:
        lines += [*([f"KAZENI_COMMIT={commit}"] if commit else []), f'sed -i "s/{token}/$KAZENI_COMMIT/g" "$KAZENI_FILE"']
    return "\n".join([*lines, f'{runner} "$KAZENI_FILE"'])


def _windows_file(script, suffix, feature, prepare, run):
    if _HERE_END.search(script):
        raise Unknown(feature, "A line starting with '@ would end the script early in PowerShell.")
    return "\n".join([f"$script = Join-Path $env:TEMP 'kazeni-step{suffix}'", "$text = @'", script.rstrip("\n"), "'@",
                      f"[IO.File]::WriteAllText($script, {prepare})", run])


def _split(text):
    """Split arguments the way GitHub's runner does. A single quote is an ordinary character there."""
    found, current, quoted, place = [], None, False, 0
    while place < len(text):
        slashes = re.compile(r"\\*").match(text, place)[0]
        place += len(slashes)
        if slashes:
            literal = slashes
            if text[place:place + 1] == '"':
                literal = slashes[:len(slashes) // 2]
                if len(slashes) % 2:
                    literal += '"'
                    place += 1
            current = (current or "") + literal
            continue
        char = text[place]
        if char in " \t" and not quoted:
            if current is not None:
                found.append(current)
            current = None
        elif char != '"':
            current = (current or "") + char
        elif quoted and text[place + 1:place + 2] == '"':
            current += '"'
            place += 1
        else:
            quoted, current = not quoted, current or ""
        place += 1
    return found if current is None else [*found, current]


def _seconds(text):
    """Read a duration such as 1m30s."""
    if text == "0":
        return Fraction(0)
    if not text or _DURATION.sub("", text):
        raise Unknown("service_health", f"{show(text) or 'An empty value'} is not a duration such as 10s.")
    return sum(Fraction(number.rstrip(".")) * _SECONDS[unit] for number, unit in _DURATION.findall(text))


def _hash_patterns(text, platform):
    """Return native patterns for the same committed files as one argument of hashFiles."""
    found = []
    for line in filter(None, (line.strip() for line in text.splitlines())):
        pattern = line.replace("\\", "/") if platform == "windows-x64" else line
        parts = [part for part in pattern.split("/") if part != "."]
        if (pattern.startswith(("/", "!", "~", "#", "--")) or set(pattern) & set("\\[]{}(),'") or not pattern.isprintable()
                or any(part in {"", ".."} or "**" in part and part != "**" for part in parts) or not parts):
            raise Unknown("hash_files", f"The pattern {show(line)} is not supported.")
        *directory, last = parts
        prefix = "/".join([*directory, ""])
        if last in {"*", "**"}:
            found.append("/".join([*directory, *["**"][:not directory or directory[-1] != "**"], "*"]))
        elif _FILE_NAME.fullmatch(last):
            found.append(prefix + last)
        else:
            found += [prefix + last, prefix + last + "/**/*"]
    return found


class _Outputs(dict):
    """Known values that remember whether the workflow used one."""
    read = False

    def __getitem__(self, key):
        self.read = True
        return super().__getitem__(key)


@dataclass
class _Cache:
    """One cache step. What becomes of it is only certain after the last step of the job."""
    kind: str  # both, restore or save
    step: tuple  # the node and path of the action
    options: dict
    problem: str = ""
    key: str = ""
    paths: list = attribute(default_factory=list)
    restore: list = attribute(default_factory=list)
    outputs: _Outputs = attribute(default_factory=_Outputs)
    hashed: bool = False
    late: bool = False  # commands ran before it
    notes: dict = attribute(default_factory=dict)  # option: (status, text)
    feature: str = "cache"
    detail: str = ""


class _Job:
    """State for one combination of one job."""

    def __init__(self, job_id, name, matrix, platform=None, needs=None):
        self.id = job_id
        self.name = name
        self.matrix = matrix
        self.platform = platform
        self.env = {}
        self.steps, self.artifacts, self.inputs, self.extra_needs = [], [], [], []
        self.ids = {}
        self.values = runtime.Values(needs)
        self.services, self.ports, self.caches = {}, {}, []
        self.checked_out = self.ran = False
        self.container = {}
        self.defaults = {}

    def contexts(self, own=()):
        runner = {"os": _STATIC_VARIABLES["RUNNER_OS"].get(self.platform), "arch": "X64"} if self.platform else {}
        env = self.values.hidden({**self.env, **dict(own)}, own)
        return {**self.fixed(), "runner": runner, "env": env, "steps": self.ids,
                "job": {"services": {name: {"ports": ports} for name, ports in self.ports.items()}}}

    def fixed(self):
        """Contexts for the keys of the job itself. An untranslated matrix has no known values."""
        return {} if self.matrix is None else {"matrix": self.matrix}


class _Import:
    def __init__(self, raw, filename):
        try:
            self.root = yaml.compose(workflow._yaml_text(raw), Loader=_ActionsLoader)
        except yaml.YAMLError as exc:
            raise ValueError(f"Invalid GitHub Actions YAML: {exc}") from exc
        self.filename = filename
        self.report = _Report()
        self.job = _Job("", "", {})
        self.symbolic = False
        self.checks_version = False
        self.scanned = {}
        self.uploads = {}
        self.variants = {}
        self.results = {}
        self.skipped = set()
        self.condition = "success"
        self.lost_upload = False

    # ------------------------------------------------------------ report
    def note(self, node, path, feature, status, text="", **options):
        self.report.note(node, path, feature, status, text, job=self.job.id, **options)

    def stop(self, node, path, error, reasons):
        """Record something that has to be translated for a correct result."""
        feature = error.feature if isinstance(error, Unknown) else "unknown_field"
        self.note(node, path, feature, U, str(error), required=True)
        reasons.append(f"Line {node.start_mark.line + 1}: {error}")

    @contextmanager
    def quietly(self):
        report, self.report = self.report, _Report()
        try:
            yield
        finally:
            self.report = report

    def unknown_field(self, key, path, reasons):
        self.stop(key, path, Unknown("unknown_field", f"Kazeni has no equivalent for {show(key.value)}."), reasons)

    # ------------------------------------------------------------ values
    def keep(self, tree):
        """In symbolic mode, leave a plain matrix reference for the native parser."""
        parts = reference(tree)
        if self.symbolic and parts and parts[0] == "matrix" and len(parts) == 2 and parts[1] in (self.job.matrix or {}):
            return "${{ matrix." + parts[1] + " }}"
        return None

    def text(self, node, path, contexts, keep=None):
        value = _scalar(node, path)
        return interpolate(value, contexts, keep) if isinstance(value, str) else to_text(value)

    def static(self, node, path, contexts):
        """Resolve a scalar that may be one expression, and keep its type."""
        value = _scalar(node, path)
        if isinstance(value, str) and "${{" in value:
            value = interpolate(value, contexts)
            return {"true": True, "false": False}.get(value, float(value) if re.fullmatch(r"\d{1,9}", value) else value)
        return value

    def boolean(self, node, path, contexts, feature):
        value = self.static(node, path, contexts)
        if value is None or value == "":
            return False
        if not isinstance(value, bool):
            raise Unknown(feature, "The value must be true or false.")
        return value

    def minutes(self, node, path, contexts, feature):
        value = self.static(node, path, contexts)
        if isinstance(value, bool) or not isinstance(value, float) or value < 1 or value != int(value):
            raise Unknown(feature, "The value must be a whole number of minutes.")
        return int(value)

    def live(self, contexts, find, used):
        """Return a function for interpolate that keeps what only the run decides as a native expression."""
        def keep(tree):
            if text := runtime.live(tree, contexts, find):
                used.append("${{ " + text + " }}")
                return used[-1]
            return None
        return keep

    def environment(self, field, path, contexts, outer=(), find=None):
        found, reasons = {}, []
        seen = {"CI": "CI", **{name.upper(): name for name in outer}}  # GitHub always sets CI.
        if not field:
            return found, reasons
        key, node = field
        try:
            fields = _items(node, path)
        except ValueError:
            self.stop(key, path, Unknown("env", "The variables are computed on GitHub."), reasons)
            return found, reasons
        if len(fields) > MAX_ENV:
            self.stop(key, path, Unknown("env", f"Only {MAX_ENV} variables are allowed at each level."), reasons)
            return found, reasons
        if not fields:
            self.note(key, path, "env", T)
        for name, (key, value) in fields.items():
            place = _field(path, name)
            try:
                if name.upper() == "GITHUB_TOKEN":
                    raise Unknown("secrets", "Kazeni guests receive no GitHub token.")
                used = []
                text = self.text(value, place, contexts, find and self.live(contexts, find, used))
                if (not ENV_NAME.fullmatch(name) or name.upper() == "PATH"
                        or name.upper().startswith(("KAZENI_", "GITHUB_", "RUNNER_"))):
                    raise Unknown("env", f"The variable name {show(name)} is reserved or not allowed.")
                if seen.setdefault(name.upper(), name) != name:
                    raise Unknown("env", f"The name {show(name)} differs only by letter case from another variable.")
                if len(text.encode("utf-8")) > MAX_ENV_BYTES or workflow._COMMAND_CONTROL.search(text):
                    raise Unknown("env", "The value is over 4 KiB or contains control characters.")
                if "${{" in _without(text, used):
                    raise Unknown("expression_other", "The value contains expression text after substitution.")
                found[name] = text
                if used:
                    self.note(key, place, "expression_run", T, "The value is filled in during the run.")
                elif value.style is None and "${{" not in value.value and value.value not in {text, "~", "null"}:
                    self.note(key, place, "env", D, f"GitHub reads the unquoted value {show(value.value)} as "
                                                     f"{show(text)}. This import does the same.")
                else:
                    self.note(key, place, "env", T)
            except Unknown as exc:
                self.stop(key, place, exc, reasons)
                found[name] = exc
        return found, reasons

    def defaults(self, field, path, contexts, outer, reasons):
        found = dict(outer)
        if not field:
            return found
        for name, (key, node) in _items(field[1], path).items():
            place = _field(path, name)
            if name != "run":
                self.unknown_field(key, place, reasons)
                continue
            options = _items(node, place)
            if not options:
                self.note(key, place, "defaults", T)
            for option, (key, value) in options.items():
                child = _field(place, option)
                if option not in {"shell", "working-directory"}:
                    self.unknown_field(key, child, reasons)
                    continue
                try:
                    found[option] = self.directory(value, child, contexts) if option == "working-directory" else \
                        self.text(value, child, contexts)
                    self.note(key, child, "defaults", T)
                except Unknown as exc:
                    self.stop(key, child, exc, reasons)
        if not _items(field[1], path):
            self.note(field[0], path, "defaults", T)
        return found

    def directory(self, node, path, contexts):
        """Return the text of a path, relative to the checkout if it names the workspace."""
        value = _scalar(node, path)
        text = to_text(value)
        return interpolate(_WORKSPACE.sub("", text), contexts)

    # ------------------------------------------------------------ workflow
    def run(self):
        root = self.root
        if not isinstance(root, yaml.MappingNode) or not root.value:
            raise ValueError("GitHub Actions YAML must be a nonempty mapping")
        fields = _items(root, "$")
        for required in ("on", "jobs"):
            if required not in fields:
                raise ValueError(f"This is not a GitHub Actions workflow. It has no {required!r} key.")
        reasons = []
        name = self.filename.rpartition(".")[0]
        if "name" in fields:
            key, node = fields["name"]
            text = to_text(_scalar(node, "$.name"))
            name = _label(text) or name
            changed = bool(text) and name != text
            self.note(key, "$.name", "workflow_name", D if changed else T,
                      "The name was shortened or unusual characters were removed." if changed else "")
        document = {"version": 1, "name": name, "triggers": self.triggers(fields["on"][1], reasons)}
        env, blocked = self.environment(fields.get("env"), "$.env", {})
        reasons += blocked
        defaults = self.defaults(fields.get("defaults"), "$.defaults", {}, {}, reasons)
        for option, (key, _) in fields.items():
            path = _field("$", option)
            if option == "run-name":
                self.note(key, path, "run_name", U, "Runs show the workflow name.")
            elif option in {"permissions", "concurrency"}:
                self.unneeded(key, path, option)
            elif option not in {"name", "on", "env", "defaults", "jobs"}:
                self.unknown_field(key, path, reasons)
        if not any(variable.upper() == "CI" for variable in env):
            if len(env) >= MAX_ENV:
                self.stop(fields["env"][0], "$.env", Unknown("env", "There is no room for the CI variable."), reasons)
            document["env"] = {"CI": "true"}  # GitHub sets the variable, but not `env.CI`.
        document["env"] = {**document.get("env", {}),
                           **{key: value for key, value in env.items() if isinstance(value, str)}}
        document["jobs"] = self.jobs(fields["jobs"][1], env, defaults, reasons)
        self.check_coverage(root, "$")
        return document

    def unneeded(self, key, path, option):
        self.note(key, path, option, U, {
            "permissions": "Guests receive no token, so there is nothing to restrict.",
            "concurrency": "Runs do not cancel or wait for each other.",
        }[option])

    def check_coverage(self, node, path):
        """Fail closed if any part of the source is missing from the report."""
        if path in self.report.covered:
            return
        children = [(_field(path, key.value), value) for key, value in node.value] if isinstance(
            node, yaml.MappingNode) else [(f"{path}[{number}]", value) for number, value in enumerate(node.value, 1)
                                          ] if isinstance(node, yaml.SequenceNode) else []
        if not children:
            raise ValueError(f"The importer did not account for {path} on line {node.start_mark.line + 1}")
        for place, child in children:
            self.check_coverage(child, place)

    def triggers(self, node, reasons):
        path = "$.on"
        if isinstance(node, yaml.MappingNode):
            events = [(key.value, key, value, _field(path, key.value)) for key, value in node.value]
        elif isinstance(node, yaml.SequenceNode):
            events = [(to_text(_scalar(item, path)), item, None, f"{path}[{number}]")
                      for number, item in enumerate(node.value, 1)]
        else:
            events = [(to_text(_scalar(node, path)), node, None, path)]
        found = []
        for event, key, options, place in events:
            fields = _items(options, place) if options is not None and event in {
                "push", "pull_request", "workflow_dispatch"} else {}
            if event == "push":
                self.push(key, place, fields, found, reasons)
            elif event == "pull_request":
                self.pull_request(key, place, fields, found, reasons)
            elif event == "workflow_dispatch":
                found.append("manual")
                self.note(key, place, "workflow_dispatch", T, "Runs start from the CI window or the command line.",
                          covers=not fields)
                for option, (item, _) in fields.items():
                    if option == "inputs":
                        self.note(item, _field(place, option), "dispatch_input", U, "Manual runs take no inputs.")
                    else:
                        self.unknown_field(item, _field(place, option), reasons)
            else:
                self.note(key, place, "event_other", U, f"Kazeni CI does not start runs for {show(event)}.")
        found = list(dict.fromkeys(found))
        if not found:
            self.note(node, path, "event_other", U, "No supported trigger remains. A partial import uses `manual`.",
                      required=True, covers=isinstance(node, yaml.ScalarNode) or not node.value)
        elif "manual" not in found:
            found.append("manual")
            self.note(node, path, "manual", D, "`manual` is added, so you can also start this workflow yourself.",
                      covers=isinstance(node, yaml.ScalarNode))
        return found or ["manual"]

    def filters(self, place, fields, names, text, reasons):
        for option, (key, _) in fields.items():
            if option in names:
                self.note(key, _field(place, option), "trigger_filter", D, text)
            elif option not in {"tags", "tags-ignore", "types"}:
                self.unknown_field(key, _field(place, option), reasons)

    def push(self, key, place, fields, found, reasons):
        tags = [option for option in ("tags", "tags-ignore") if option in fields]
        for option in tags:
            self.note(fields[option][0], _field(place, option), "tag_filter", U, "Tag pushes start no run.")
        if "types" in fields:
            self.unknown_field(fields["types"][0], _field(place, "types"), reasons)
        self.filters(place, fields, {"branches", "branches-ignore", "paths", "paths-ignore"},
                     "The filter is not applied, so every branch push starts a run.", reasons)
        if tags and not {"branches", "branches-ignore"} & fields.keys():
            self.note(key, place, "event_other", U, "This trigger only accepts tags, so it is left out.",
                      covers=False)
            return
        found.append("push")
        self.note(key, place, "push", D, "Tag pushes start no run.", covers=not fields)

    def pull_request(self, key, place, fields, found, reasons):
        usual = {"opened", "reopened", "synchronize"}
        types = usual
        if "types" in fields:
            option, node = fields["types"]
            child = _field(place, "types")
            nodes = node.value if isinstance(node, yaml.SequenceNode) else [node]
            types = {to_text(_scalar(item, child)) for item in nodes} - {""} or usual
            extra = types - usual
            text = "Runs start when a pull request is opened, reopened or updated"
            text += f", but not for {show(', '.join(sorted(extra)))}." if extra else "."
            if types & usual:
                self.note(option, child, "trigger_filter", D, text)
        for option in ("tags", "tags-ignore"):
            if option in fields:
                self.unknown_field(fields[option][0], _field(place, option), reasons)
        self.filters(place, fields, {"branches", "branches-ignore", "paths", "paths-ignore"},
                     "The filter is not applied, so every pull request starts a run.", reasons)
        if not types & usual:
            self.note(fields["types"][0], _field(place, "types"), "pull_request", U,
                      f"Kazeni CI does not start runs for {show(', '.join(sorted(types)))}. The trigger is left out.")
            return
        found.append("pull_request")
        self.note(key, place, "pull_request", D,
                  "Kazeni tests the head commit. GitHub tests the result of merging it.", covers=not fields)

    # ------------------------------------------------------------ jobs
    def jobs(self, node, env, defaults, reasons):
        path = "$.jobs"
        fields = _items(node, path)
        if not fields:
            raise _invalid(path, "must contain a job")
        if len(fields) > workflow.MAX_JOBS:
            raise ValueError(f"A Kazeni workflow can have at most {workflow.MAX_JOBS} jobs. This one has {len(fields)}.")
        specs = {}
        for job, (key, value) in fields.items():
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", job):
                raise _invalid(_field(path, job), "has an invalid ID")
            specs[job] = (key, _items(value, _field(path, job)))
        needs = {job: self.needs(_field(path, job), spec, specs) for job, (_, spec) in specs.items()}
        order = []
        while len(order) < len(specs):
            ready = next((job for job in specs if job not in order and all(need in order for need in needs[job])), None)
            if ready is None:
                raise _invalid(path, "contains a dependency cycle")
            order.append(ready)
        self.uploading = {job for job, (_, spec) in specs.items() if self.has_upload(spec)}
        self.closure = {}
        for job in order:
            self.closure[job] = set(needs[job]).union(*(self.closure[need] for need in needs[job]))
        self.used = set()
        base = {}
        for job in specs:
            base[job] = self.unique(job)
            if base[job] != job:
                self.note(specs[job][0], _field(path, job), "job_id", D, f"The job is renamed to {base[job]}.",
                          covers=False)
        translated = {}
        waiting = len(order)
        count = 0
        for job in order:
            waiting -= 1
            made = self.one_job(job, base[job], _field(path, job), *specs[job], needs[job], env, defaults,
                                list(reasons), workflow.MAX_JOBS - count - waiting)
            for native in made.values() if self.condition != "success" else ():
                native["if"] = self.condition
            translated[job] = made
            count += len(self.variants.get(job, ()))
        document = {}
        for job in specs:
            for name, spec in translated[job].items():
                document[name] = self.finish(spec, translated)
        self.job = _Job("", "", {})
        if not document:
            raise ValueError("Every job in this workflow has a condition that is always false")
        return document

    def finish(self, spec, translated):
        """Turn the names of needed jobs into native IDs, in the parser's key order."""
        needs = [name for need in spec.pop("needs") for name in translated[need]]
        order = ("needs", "if", "runs_on", "matrix", "timeout_minutes", "env", "container", "services", "cache",
                 "inputs", "steps", "artifacts", "outputs")
        spec = {**spec, "needs": needs}
        return {key: spec[key] for key in order if spec.get(key)}

    def unique(self, name):
        candidate = name[:64]
        number = 2
        while candidate in self.used:
            suffix = f"-x{number}"
            candidate = name[:64 - len(suffix)] + suffix
            number += 1
        self.used.add(candidate)
        return candidate

    @staticmethod
    def has_upload(spec):
        steps = spec["steps"][1] if "steps" in spec else None
        return isinstance(steps, yaml.SequenceNode) and any(
            isinstance(step, yaml.MappingNode) and any(
                key.value == "uses" and isinstance(value, yaml.ScalarNode)
                and value.value.lower().startswith("actions/upload-artifact") for key, value in step.value)
            for step in steps.value)

    def needs(self, path, spec, specs):
        if "needs" not in spec:
            return []
        key, node = spec["needs"]
        place = path + ".needs"
        nodes = node.value if isinstance(node, yaml.SequenceNode) else [node]
        found = [to_text(_scalar(item, place)) for item in nodes]
        for need in found:
            if need not in specs:
                raise _invalid(place, f"refers to the unknown job {show(need)}")
        self.note(key, place, "needs", T)
        return list(dict.fromkeys(found))

    def one_job(self, job, base, path, key, spec, needs, env, defaults, reasons, room):
        """Return {native ID: native job} for every combination of one job."""
        self.job = _Job("", job, {})
        self.condition = self.job_condition(job, spec, path, needs, reasons)
        if self.condition == "never":
            self.skipped.add(job)
            self.results[job] = runtime.Need()
            self.note(key, path, "job_if", T, "The job can never run, so it is left out.")
            return {}
        if "uses" in spec:
            self.note(key, path, "reusable_workflow", U, "Reusable workflows are not read or run.", required=True)
            self.variants[job] = [base]
            self.results[job] = runtime.Need([base])
            text = f"Line {key.start_mark.line + 1}: Reusable workflows are not read or run."
            return {base: {"runs_on": "linux-x64", "needs": needs,
                           "steps": [_failing("linux-x64", job, [*reasons, text])]}}
        if "runs-on" not in spec or "steps" not in spec:
            raise _invalid(path, "needs both 'runs-on' and 'steps'")
        self.fixed_fields(spec, path, reasons)
        combinations, axes = self.strategy(spec, path, reasons, room)
        self.uploads[job] = []
        jobs = {}
        states = []
        for number, matrix in enumerate(combinations, 1):
            name = self.unique(f"{base}-{number}") if axes is not None else base
            state = self.state(name, job, matrix, needs)
            jobs[name] = self.combination(state, path, spec, needs, env, defaults, list(reasons))
            states.append(state)
        self.job = _Job("", job, {})
        self.variants[job] = list(jobs)
        self.results[job] = runtime.Need(list(jobs), outputs=self.outputs(spec, path, states, jobs))
        self.report.peers.update(dict.fromkeys(jobs, set(jobs)))
        if axes:
            native = self.native_matrix(axes, combinations, base, jobs, path, spec, needs, env, defaults, reasons)
            node = spec["strategy"][0]
            place = path + ".strategy.matrix"
            if native:
                self.note(node, place, "matrix", T, "Kept as a native matrix.", covers=False)
                self.results[job].group = base
                return {base: native}
            text = "; ".join(f"{name} is {_describe(matrix)}" for name, matrix in zip(jobs, combinations))
            self.note(node, place, "matrix", T, show(f"Each combination becomes a job: {text}.", 2000), covers=False)
        labels = {}
        for state in states:
            if state.platform:
                labels.setdefault(state.platform, set()).add(state.label)
        for platform, found in labels.items():
            if len(found) > 1:
                self.note(spec["runs-on"][0], path + ".runs-on",
                          "runner_linux" if platform == "linux-x64" else "runner_windows", D,
                          f"{show(', '.join(sorted(found)))} all use the same guest, so these jobs do not test "
                          "different systems.")
        return jobs

    def state(self, name, job, matrix, needs):
        return _Job(name, job, matrix, needs={need: self.results[need] for need in needs})

    def job_condition(self, job, spec, path, needs, reasons):
        """Return success, failure, always, never or a native expression."""
        # A job that never runs is left out, so the native workflow cannot know that it was skipped.
        blocked = self.skipped & self.closure[job]
        if "if" not in spec:
            return "never" if blocked else "success"
        key, node = spec["if"]
        place = path + ".if"
        alone = self.closure[job] <= self.skipped
        status = {"cancelled": False, **({"success": not blocked, "failure": False, "always": True} if alone else
                                         {"success": False} if blocked else {})}
        try:
            when, lost = runtime.condition(_scalar(node, place), {}, runtime.Finder(self.state("", job, {}, needs).values, {}),
                                          status)
        except Unknown as exc:
            feature = "job_if" if exc.feature == "expression_other" else exc.feature
            self.stop(key, place, Unknown(feature, str(exc)), reasons)
            return "success"
        if blocked and not runtime.native.explicit(when):
            when = "never"
        if when == "always" and alone:
            when = "success"
        if when != "never":
            self.note(key, place, "job_if", D if lost else T,
                      "A cancelled run starts no more jobs, so the job does not run then." if lost else "")
        return when

    def outputs(self, spec, path, states, jobs):
        """Add the outputs to the native job. Return {name in lower case: native name or why there is none}."""
        if "outputs" not in spec:
            return {}
        key, node = spec["outputs"]
        path += ".outputs"
        fields, found = _items(node, path), {}
        if not fields:
            self.note(key, path, "job_outputs", T)
        for name, (key, value) in fields.items():
            place = _field(path, name)
            state, used = states[0], []
            try:
                if len(jobs) > 1:
                    raise Unknown("job_outputs", "The last combination of the matrix to finish decides this output on "
                                                 "GitHub.")
                if not runtime.native.NAME.fullmatch(name) or len(fields) > workflow.MAX_OUTPUTS or name.lower() in found:
                    raise Unknown("job_outputs", f"Names are limited to 64 characters, and a job to "
                                                 f"{workflow.MAX_OUTPUTS} outputs.")
                contexts = state.contexts()
                text = self.text(value, place, contexts, self.live(
                    contexts, runtime.Finder(state.values, state.env), used))
                if ("${{" in _without(text, used) or len(text.encode("utf-8")) > MAX_ENV_BYTES
                        or workflow._COMMAND_CONTROL.search(text)):
                    raise Unknown("job_outputs", "The value is over 4 KiB or contains characters that are not allowed.")
                self.note(key, place, "job_outputs", T)
                found[name.lower()] = name
            except Unknown as exc:
                self.note(key, place, "job_outputs", U, str(exc))
                found[name.lower()] = exc
                continue
            native = next(iter(jobs.values()))
            native.setdefault("outputs", {})[name] = "" if state.failed else text
        return found

    def fixed_fields(self, spec, path, reasons):
        """Handle the job keys that do not depend on the matrix."""
        for option, (key, _) in spec.items():
            place = _field(path, option)
            if option == "name":
                self.note(key, place, "job_name", D, "Kazeni shows the job ID instead.")
            elif option in {"permissions", "concurrency"}:
                self.unneeded(key, place, option)
            elif option == "environment":
                self.stop(key, place, Unknown("environment", "Approvals and environment secrets are not available."),
                          reasons)
            elif option not in {"needs", "if", "runs-on", "strategy", "env", "defaults", "timeout-minutes",
                                "continue-on-error", "steps", "services", "outputs", "container"}:
                self.unknown_field(key, place, reasons)

    # ------------------------------------------------------------ matrix
    def strategy(self, spec, path, reasons, room):
        """Return (combinations, axes). Axes is None without a matrix and {} if it cannot stay a native matrix."""
        if "strategy" not in spec:
            return [{}], None
        path += ".strategy"
        key, node = spec["strategy"]
        if isinstance(node, yaml.ScalarNode) and "${{" in node.value:
            self.stop(key, path, Unknown("matrix", "The strategy is computed on GitHub."), reasons)
            return [None], None
        fields = _items(node, path)
        if not fields:
            self.note(spec["strategy"][0], path, "matrix", T)
        result = [{}], None
        if "matrix" in fields:
            key, node = fields["matrix"]
            place = path + ".matrix"
            try:
                combinations, axes = self.expand(node, place)
                if len(combinations) > room:
                    raise Unknown("limit", f"The matrix has {len(combinations)} combinations, but a workflow can only "
                                           f"have {workflow.MAX_JOBS} jobs.")
                result = combinations, axes
            except Unknown as exc:
                self.stop(key, place, exc, reasons)
                result = [None], None
        for option, (key, value) in fields.items():
            place = _field(path, option)
            if option == "fail-fast":
                try:
                    off = not self.boolean(value, place, {}, "expression_other")
                except Unknown:
                    off = False
                self.note(key, place, "fail_fast", T if off else D,
                          "" if off else "The other combinations finish after one fails.")
            elif option == "max-parallel":
                self.note(key, place, "max_parallel", U, "The host's VM budget decides how many jobs run together.")
            elif option != "matrix":
                self.unknown_field(key, place, reasons)
        if "matrix" in fields and "fail-fast" not in fields:
            self.note(fields["matrix"][0], path + ".matrix", "fail_fast", D,
                      "The other combinations finish after one fails.", covers=False)
        return result

    def value(self, node, path):
        if isinstance(node, yaml.SequenceNode):
            return [self.value(item, f"{path}[{number}]") for number, item in enumerate(node.value, 1)]
        if isinstance(node, yaml.MappingNode):
            return {key.value: self.value(item, _field(path, key.value)) for key, item in node.value}
        value = scalar(node)
        if isinstance(value, str):
            return interpolate(value, {})
        if isinstance(value, float) and to_text(value) != node.value:
            self.note(node, path, "matrix", D,
                      f"GitHub reads the unquoted number {node.value} as {to_text(value)}. This import does the same.")
        return value

    def expand(self, node, path):
        if isinstance(node, yaml.ScalarNode):
            raise Unknown("matrix", "The matrix is computed on GitHub.")
        fields = _items(node, path)
        rules = {"include": [], "exclude": []}
        axes = {}
        for name, (key, value) in fields.items():
            place = _field(path, name)
            if not isinstance(value, yaml.SequenceNode):
                raise Unknown("matrix", f"The values of {show(name)} are computed on GitHub.")
            found = self.value(value, place)
            if name in rules:
                if any(not isinstance(item, dict) or not item for item in found):
                    raise _invalid(place, "must be a list of mappings")
                rules[name] = found
                self.note(key, place, "matrix_rules", T)
                continue
            if not found:
                raise _invalid(place, "must not be empty")
            axes[name] = found
            self.note(key, place, "matrix", T)
        if len({name.lower() for name in axes}) != len(axes):
            raise _invalid(path, "repeats a name")
        if prod(map(len, axes.values())) > MAX_COMBINATIONS or len(rules["include"]) > MAX_COMBINATIONS:
            raise Unknown("limit", f"GitHub allows at most {MAX_COMBINATIONS} combinations.")
        originals = [dict(zip(axes, values)) for values in product(*axes.values())] if axes else []
        for rule in rules["exclude"]:
            if rule.keys() - axes.keys():
                raise Unknown("matrix_rules", "An exclude rule uses a name that is not in the matrix.")
            originals = [item for item in originals
                         if not all([_same(item[name], value) for name, value in rule.items()])]
        combinations = [dict(item) for item in originals]
        for rule in rules["include"]:
            matched = False
            for original, item in zip(originals, combinations):
                if all([_same(original[name], value) for name, value in rule.items() if name in original]):
                    item.update(rule)
                    matched = True
            if not matched:
                combinations.append(dict(rule))
        if not combinations:
            raise Unknown("matrix_rules", "The exclude rules remove every combination.")
        return combinations, {} if rules["include"] or rules["exclude"] else axes

    def native_matrix(self, axes, combinations, base, jobs, path, spec, needs, env, defaults, reasons):
        """Return one job with a native matrix, but only if it expands to exactly the same jobs."""
        if list(jobs) != [f"{base}-{number}" for number in range(1, len(jobs) + 1)] or len(axes) > \
                workflow.MAX_MATRIX_AXES:
            return None
        runner = _scalar(spec["runs-on"][1], path) if isinstance(spec["runs-on"][1], yaml.ScalarNode) else None
        match = workflow._MATRIX_REFERENCE.fullmatch(runner.strip()) if isinstance(runner, str) else None
        native = {}
        for name, values in axes.items():
            try:
                values = [to_text(value) for value in values]
            except Unknown:
                return None
            if match and match[1] == name:
                values = [_platform(value) for value in values]
            native[name] = values
        try:
            workflow._matrix(native, "matrix")
        except ValueError:
            return None
        self.symbolic = True
        try:
            with self.quietly():
                state = self.state(next(iter(jobs)), self.job.name, combinations[0], needs)
                uploads = list(self.uploads[state.name])
                template = self.combination(state, path, spec, needs, env, defaults, list(reasons))
                self.uploads[state.name] = uploads
        finally:
            self.symbolic = False
            self.job = _Job("", self.job.name, {})
        if match:
            template["runs_on"] = "${{ matrix." + match[1] + " }}"
        choices = [dict(zip(native, values)) for values in product(*native.values())]
        for choice, expanded in zip(choices, jobs.values()):
            if _render(template, choice) != expanded:
                return None
        return {**template, "matrix": native}

    # ------------------------------------------------------------ one combination
    def combination(self, state, path, spec, needs, env, defaults, reasons):
        self.job = state
        key, node = spec["runs-on"]
        state.label = ""
        try:
            state.platform, state.label = self.runner(node, path + ".runs-on")
            linux = state.platform == "linux-x64"
            self.note(key, path + ".runs-on", "runner_linux" if linux else "runner_windows", D,
                      f"{show(state.label)} becomes the Arch-based Linux guest." if linux else
                      f"{show(state.label)} becomes your own Windows image.")
        except Unknown as exc:
            self.stop(key, path + ".runs-on", exc, reasons)
        contexts = state.fixed()
        state.failed = True
        own, blocked = self.environment(spec.get("env"), path + ".env", contexts, env, runtime.Finder(state.values, {}))
        reasons += blocked
        state.env = {**env, **own}
        state.defaults = self.defaults(spec.get("defaults"), path + ".defaults", contexts, defaults, reasons)
        timeout = self.job_limits(spec, path, contexts, reasons)
        node = spec["steps"][1]
        if not isinstance(node, yaml.SequenceNode) or not node.value:
            raise _invalid(path + ".steps", "must be a list of steps")
        if state.platform is None:
            for option in {"steps", "services", "container"} & spec.keys():
                self.note(spec[option][0], f"{path}.{option}", "runner_other", U,
                          f"The {option} settings were not examined, because the job has no runner.")
            self.lost_upload = self.lost_upload or state.name in self.uploading
            return {"runs_on": "linux-x64", "needs": needs, "steps": [_failing("linux-x64", state.name, reasons)]}
        if "container" in spec:
            self.container(*spec["container"], path + ".container", reasons)
        if "services" in spec:
            self.services(*spec["services"], path + ".services", reasons)
        for number, step in enumerate(node.value, 1):
            self.step(step, f"{path}.steps[{number}]")
        caches = self.finish_caches()
        for name, ports in state.ports.items():
            if ports.read:
                key, value = spec["services"]
                place = _field(path + ".services", name) + ".ports"
                self.note(_items(_items(value, place)[name][1], place)["ports"][0], place, "service_context", T,
                          "Uses of these ports were replaced with their numbers.", covers=False)
        if not state.checked_out:
            self.note(spec["steps"][0], path + ".steps", "checkout", D,
                      "This job has no checkout step. In Kazeni the repository's files are present anyway.",
                      covers=False)
        for items, limit, name in ((state.steps, workflow.MAX_STEPS, "steps"),
                                   (state.artifacts, workflow.MAX_ARTIFACTS, "artifacts")):
            if len(items) > limit:
                error = Unknown("limit", f"A job can have at most {limit} {name}.")
                self.note(spec["steps"][0], path + ".steps", "limit", U, str(error), required=True, covers=False)
                reasons.append(str(error))
        if reasons:
            self.lost_upload = self.lost_upload or state.name in self.uploading
            return {"runs_on": state.platform, "needs": needs,
                    "steps": [_failing(state.platform, state.name, reasons)]}
        state.failed = False
        self.uploads[state.name] += [(state.id, item["name"], item["path"]) for item in state.artifacts]
        if not state.steps:
            state.steps.append({"name": "No commands", "run": "exit 0"})
        return {"runs_on": state.platform, "needs": list(dict.fromkeys([*needs, *state.extra_needs])),
                "timeout_minutes": timeout, "env": own, "container": state.container, "services": state.services, "cache": caches,
                "inputs": state.inputs, "steps": state.steps, "artifacts": state.artifacts}

    # ------------------------------------------------------------ container
    def image(self, key, node, path, feature):
        """Return the image of a container and note who approves it, or an empty text if none is named."""
        image = self.text(node, path, self.job.fixed(), self.keep).strip()
        if not image:
            return ""
        plain = workflow._MATRIX_REFERENCE.sub("x", image) if self.symbolic else image
        try:
            full = workflow.container_reference(plain)
        except ValueError:
            raise Unknown(feature, f"Kazeni cannot use the image {show(image)}.") from None
        self.note(key, path, feature, D, f"Before the first run, the owner has to approve the image with "
                                         f"`kazeni ci containers pull {full}`. Jobs use that copy, even if the "
                                         "registry changes later.")
        return image

    def container(self, key, node, path, reasons):
        """Translate the container that runs the steps. GitHub uses none if the image is empty."""
        state = self.job
        none = "GitHub starts no container without an image, so the steps run directly in the guest."
        state.container = {"image": ""}  # Steps are examined as steps in a container even if this one is refused.
        try:
            if state.platform != "linux-x64":
                raise Unknown("container", "A container needs a Linux job, also on GitHub.")
            if isinstance(node, yaml.ScalarNode):
                state.container = {"image": image} if (image := self.image(key, node, path, "container")) else {}
                if not image:
                    self.note(key, path, "container", D, none)
                return
        except Unknown as exc:
            self.stop(key, path, exc, reasons)
            return
        fields = _items(node, path)
        if "image" not in fields:
            raise _invalid(path, "needs an 'image'")
        try:
            image = self.image(*fields["image"], path + ".image", "container")
            if not image:
                state.container = {}
                self.note(key, path, "container", D, none)
                return
        except Unknown as exc:
            self.stop(fields["image"][0], path + ".image", exc, reasons)
            image = ""
        env = self.container_environment(fields, path, reasons)
        user = ""
        for option, (item, value) in fields.items():
            place = _field(path, option)
            try:
                if option == "options":
                    user = self.container_options(item, value, place, reasons)
                elif option == "ports":
                    self.note(item, place, "container_option", D, "The ports are left out. Nothing outside the job can "
                                                                  "connect to it.")
                elif option in {"volumes", "credentials"}:
                    if not self.empty(value, place):
                        raise Unknown("container_option", {
                            "volumes": "The container cannot use `volumes`. It has the checkout and a home directory.",
                            "credentials": "Guests receive no `credentials`. The owner imports an image that needs an "
                                           "account with `kazeni ci containers add`."}[option])
                    self.note(item, place, "container_option", T)
                elif option not in {"image", "env"}:
                    raise Unknown("container_option", f"The container cannot use {show(option)}.")
            except Unknown as exc:
                self.stop(item, place, exc, reasons)
        state.container = {field: found for field, found in (("image", image), ("env", env), ("user", user)) if found}

    @staticmethod
    def empty(node, path):
        return not _scalar(node, path) if isinstance(node, yaml.ScalarNode) else not node.value

    def container_environment(self, fields, path, reasons):
        """Return the variables of a container without the empty ones, which GitHub does not set."""
        env, blocked = self.environment(fields.get("env"), path + ".env", self.job.contexts())
        reasons += blocked
        for variable, text in env.items():
            if text == "":
                self.note(_items(fields["env"][1], path)[variable][0], _field(path + ".env", variable), "env", D,
                          "GitHub does not set an empty variable in a container, so it is left out.")
        return {variable: text for variable, text in env.items() if isinstance(text, str) and text}

    def container_options(self, key, node, path, reasons):
        """Return the user from Docker's options and report every other option on its own."""
        parts, user = _split(self.text(node, path, self.job.fixed()).strip()), ""
        while parts:
            option, given, value = parts.pop(0).partition("=")
            if option == "--init" and not given:
                continue  # The process that keeps the container alive already does this.
            if option in {"--user", "-u"}:
                user = value if given else parts.pop(0) if parts else ""
                if not workflow._CONTAINER_USER.fullmatch(user):
                    self.stop(key, path, Unknown("container_option", f"The user {show(user)} is not a name or an ID."),
                              reasons)
                continue
            if not given and parts and not parts[0].startswith("-"):
                parts.pop(0)
            self.stop(key, path, Unknown("container_option", f"The Docker option {show(option)} is not supported."),
                      reasons)
        self.note(key, path, "container_option", T)
        return user

    # ------------------------------------------------------------ services
    def services(self, key, node, path, reasons):
        state = self.job
        if state.platform != "linux-x64":
            self.stop(key, path, Unknown("services", "Services need a Linux job, also on GitHub."), reasons)
            return
        if isinstance(node, yaml.ScalarNode) and "${{" in node.value:
            self.stop(key, path, Unknown("services", "The services are computed on GitHub."), reasons)
            return
        fields = _items(node, path)
        used = {}
        for name, (item, value) in fields.items():
            place = _field(path, name)
            try:
                service = self.service(name, item, _items(value, place), place, reasons)
                if service is None:
                    continue
                for port in service["ports"]:
                    guest = port.partition(":")[0]
                    if guest in used:
                        raise Unknown("service_ports", f"The services {show(used[guest])} and {show(name)} both use "
                                                       f"port {guest}.")
                    used[guest] = name
                state.services[name] = {field: found for field, found in service.items() if found}
            except Unknown as exc:
                self.stop(item, place, exc, reasons)
        if len(state.services) > workflow.MAX_SERVICES:
            self.stop(key, path, Unknown("limit", f"A job can have at most {workflow.MAX_SERVICES} services."), reasons)
        if not fields:
            self.note(key, path, "service_option", T)

    def service(self, name, key, fields, path, reasons):
        """Return a native service, or None if GitHub would not start it."""
        state = self.job
        contexts = state.fixed()
        if "image" not in fields:
            raise _invalid(path, "needs an 'image'")
        item, node = fields["image"]
        place = path + ".image"
        service = {"image": "", "env": {}, "ports": [], "command": [], "health": {}}
        try:
            service["image"] = self.image(item, node, place, "services")
            if not service["image"]:
                self.note(key, path, "services", D, "GitHub does not start a service without an image. It is left out.")
                return None
        except Unknown as exc:
            self.stop(item, place, exc, reasons)
        if not workflow._SERVICE_ID.fullmatch(name):
            self.stop(key, path, Unknown("services", f"The service ID {show(name)} must use lower-case letters, start "
                                                     "with a letter and have at most 32 characters."), reasons)
        env = self.container_environment(fields, path, reasons)
        # GitHub's runner sets both variables in every service.
        service["env"] = {"CI": "true", "GITHUB_ACTIONS": "true", **env}
        if len(service["env"]) > workflow.MAX_ENVIRONMENT:
            self.stop(fields["env"][0], path + ".env", Unknown("env", "There are too many variables."), reasons)
        for option, (item, node) in fields.items():
            place = _field(path, option)
            try:
                if option == "ports":
                    try:
                        service["ports"] = self.service_ports(name, item, node, place, contexts)
                    except Unknown:
                        if not state.container:
                            raise
                        self.note(item, place, "service_ports", D, "The ports are left out. Steps in a container reach "
                                                                   f"the service as {show(name)} on its own port.")
                elif option == "options":
                    service["health"] = self.service_options(item, node, place, contexts)
                elif option == "command":
                    service["command"] = _split(self.text(node, place, contexts))
                    if len(service["command"]) > 32 or any(
                            not part.strip() or "${{" in part or workflow._COMMAND_CONTROL.search(part)
                            or len(part.encode("utf-8")) > 4096 for part in service["command"]):
                        raise Unknown("service_command", "The command has an empty part, is too long or contains "
                                                         "characters that native workflows do not allow.")
                    self.note(item, place, "service_command", T)
                elif option in {"volumes", "credentials", "entrypoint"}:
                    if not self.empty(node, place):
                        raise Unknown("service_option", {
                            "volumes": "Services cannot use `volumes`.",
                            "credentials": "Guests receive no `credentials`. The owner signs in to the registry when "
                                           "pulling the image.",
                            "entrypoint": "The `entrypoint` of an image cannot be changed."}[option])
                    self.note(item, place, "service_option", T)
                elif option not in {"image", "env"}:
                    raise Unknown("service_option", f"Services cannot use {show(option)}.")
            except Unknown as exc:
                self.stop(item, place, exc, reasons)
        if not service["health"]:
            self.note(key, path, "services", D, "The workflow gives no health check. GitHub waits for one that is "
                                                "built into the image. Add one with `--health-cmd` if the first step "
                                                "needs a service that is ready.", covers=False)
        return service

    def service_ports(self, name, key, node, path, contexts):
        nodes = node.value if isinstance(node, yaml.SequenceNode) else None
        if nodes is None:
            raise Unknown("service_ports", "The `ports` are not a list.")
        ports, known = [], _Outputs()
        for number, item in enumerate(nodes, 1):
            text = self.text(item, f"{path}[{number}]", contexts).strip()
            match = re.fullmatch(r"(?:(?:127\.0\.0\.1|0\.0\.0\.0):)?([0-9]{1,5}):([0-9]{1,5})(?:/tcp)?", text)
            if not match:
                raise Unknown("service_ports", f"The port {show(text)} " + (
                    "uses a protocol other than TCP." if re.search(r"/(?!tcp$)", text) else
                    "is a range." if "-" in text else
                    f"has no fixed port on the runner. Write {text.partition('/')[0]}:{text.partition('/')[0]}."
                    if re.fullmatch(r"[0-9]{1,5}(/tcp)?", text) else "is not of the form 5433:5432."))
            guest, container = (int(part) for part in match.groups())
            if guest < 1024:
                raise Unknown("service_ports", f"The port {show(text)} needs port {guest} of the runner, but Kazeni "
                                               "allows only 1024 and higher.")
            if guest > 65535 or not 1 <= container <= 65535:
                raise Unknown("service_ports", f"The port {show(text)} is out of range.")
            if str(container) in known:
                raise Unknown("service_ports", f"The port {container} of the service is published twice.")
            ports.append(f"{guest}:{container}")
            known[str(container)] = str(guest)
        if len(ports) > workflow.MAX_PORTS:
            raise Unknown("service_ports", f"A service can have at most {workflow.MAX_PORTS} ports.")
        self.job.ports[name] = known
        self.note(key, path, "service_ports", T)
        return ports

    def service_options(self, key, node, path, contexts):
        text = self.text(node, path, contexts).strip()
        health, rounded = {}, []
        parts = _split(text)
        while parts:
            option, given, value = parts.pop(0).partition("=")
            kind = option.removeprefix("--health-")
            if not option.startswith("--health-") or kind not in {"cmd", "retries", *_HEALTH}:
                hint = " Only double quotes group words here, also on GitHub." if "'" in text else ""
                raise Unknown("service_option", f"The Docker option {show(option)} is not supported.{hint}")
            if not given:
                if not parts:
                    raise Unknown("service_health", f"{option} has no value.")
                value = parts.pop(0)
            if kind == "cmd":
                if not value.strip() or "${{" in value or workflow._COMMAND_CONTROL.search(value) or len(
                        value.encode("utf-8")) > 4096:
                    raise Unknown("service_health", "The health command is empty, too long or contains characters that "
                                                    "native workflows do not allow.")
                health["command"] = value
                continue
            if kind == "retries":
                field, low, high = "retries", 1, 100
                if not re.fullmatch(r"[0-9]{1,9}", value):
                    raise Unknown("service_health", f"{option} must be a whole number.")
                number = int(value)
            else:
                field, low, high = _HEALTH[kind]
                exact = _seconds(value)
                number = -(-exact.numerator // exact.denominator)
                if number != exact:
                    rounded.append(f"{option} is {number} seconds instead of {value}.")
            if not low <= number <= high:
                raise Unknown("service_health", f"{option} must be from {low} to {high}" + (
                    "." if kind == "retries" else " seconds."))
            health[field] = number
        if health and "command" not in health:
            raise Unknown("service_health", "The health settings need `--health-cmd`, because Kazeni cannot change the "
                                            "check that is built into an image.")
        self.note(key, path, "service_health", D if rounded else T, " ".join(rounded))
        return health

    # ------------------------------------------------------------ caches
    def cache_key(self, node, path, contexts, cache):
        """Return one key, or the lines of several. Calls of hashFiles stay for the native parser."""
        kept = []

        def keep(tree):
            found = arguments(tree, "hashfiles", contexts)
            parts = reference(tree) or ()
            if found is not None:
                patterns = [pattern for text in found for pattern in _hash_patterns(text, self.job.platform)]
                if not 1 <= len(patterns) <= workflow.MAX_CACHE_ENTRIES:
                    raise Unknown("hash_files", f"hashFiles needs 1 to {workflow.MAX_CACHE_ENTRIES} patterns.")
                kept.append("${{ hashFiles(" + ", ".join(f"'{pattern}'" for pattern in patterns) + ") }}")
                cache.hashed = True
            elif len(parts) == 4 and (parts[0], parts[2], parts[3]) == ("steps", "outputs", "cache-primary-key"):
                earlier = next((other for other in self.job.caches if other.outputs is self.job.ids.get(
                    parts[1], {}).get("outputs")), None)
                if not earlier or not earlier.key:
                    return None
                kept.append(earlier.key)
                cache.hashed = cache.hashed or earlier.hashed
            else:
                return self.keep(tree)
            return f"\0{len(kept) - 1}\0"

        lines = []
        for line in self.text(node, path, contexts, keep).splitlines():
            line = line.strip()
            plain = workflow._MATRIX_REFERENCE.sub("x", line) if self.symbolic else line
            if "${{" in plain:
                raise Unknown("expression_other", "The key contains expression text after substitution.")
            line = re.sub(r"\0([0-9]+)\0", lambda match: kept[int(match[1])], line)
            if line and not self.symbolic:
                try:
                    workflow._cache_key(line, "The key", {})
                except ValueError as exc:
                    raise Unknown("cache_option", f"{exc}.") from None
            lines += [line] if line else []
        return lines

    def cache_paths(self, node, path, contexts):
        text = "\n".join(_WORKSPACE.sub("", line) if _WORKSPACE.sub("", line).strip() else line
                         for line in to_text(_scalar(node, path)).splitlines())
        found = []
        for line in interpolate(text, contexts, self.keep).splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            place = line.replace("\\", "/") if self.job.platform == "windows-x64" else line
            if line.startswith("!") or re.search(r"[*?\[\]]", place):
                raise Unknown("cache_option", f"The path {show(line)} is a pattern. Only plain paths can be cached.")
            home = "~/" if place.startswith("~/") else ""
            place = _relative(place[len(home):], self.job.platform, "cache_option")
            first = place.split("/")[0].casefold()
            if not place or first.startswith("~") or not home and first in {".git", ".kazeni-deps"}:
                raise Unknown("cache_option", f"The directory {show(line)} cannot be cached.")
            found.append(home + place)
        # A path inside another one is saved with it.
        found = [place for place in dict.fromkeys(found) if not any(
            place.startswith(other + "/") for other in found)]
        if not 1 <= len(found) <= workflow.MAX_CACHE_ENTRIES:
            raise Unknown("cache_option", f"A cache needs 1 to {workflow.MAX_CACHE_ENTRIES} paths.")
        return found

    def drop_cache(self, cache, text, status=U, feature=""):
        self.note(*cache.step, feature or cache.feature, status, text + " The job starts without this cache.",
                  covers=cache.feature == "cache")
        for option, (item, _, child) in cache.options.items():
            if child not in self.report.covered:
                self.note(item, child, "cache_option", U, "The cache is left out.")

    def finish_caches(self):
        """Decide which caches keep their meaning when they are restored first and saved last."""
        state = self.job
        native, taken = [], {}
        for item in state.inputs:
            taken[item["path"].casefold()] = "a downloaded artifact"
        saves = [cache for cache in state.caches if cache.kind == "save" and not cache.problem]
        for cache in [*(one for one in state.caches if one.kind != "save"),
                      *(one for one in state.caches if one.kind == "save")]:
            partner = None
            if cache.kind == "restore" and not cache.problem:
                partner = next((save for save in saves if save.key == cache.key and set(save.paths) == set(cache.paths)),
                               None)
                if not partner:
                    cache.problem = ("Kazeni saves every cache that it restores, but no step of this job saves this one "
                                     "with the same key and paths.")
            if cache.kind == "save":
                if any(cache is save for _, save in native):
                    continue
                cache.problem = cache.problem or ("Kazeni restores every cache that it saves, but no translated step of "
                                                  "this job restores this one with the same key and paths.")
            if cache.problem:
                self.drop_cache(cache, cache.problem)
                continue
            if cache.outputs.read:
                self.drop_cache(cache, "The workflow uses the result of the lookup, which is only known during a run.",
                                D, "cache_hit")
                continue
            clash = next((other for place in cache.paths for used, other in taken.items() if
                          f"{place}/".casefold().startswith(used + "/") or used.startswith(f"{place}/".casefold())), "")
            if clash or len(native) == workflow.MAX_CACHES:
                self.drop_cache(cache, f"Its paths overlap with {clash}." if clash else
                                f"A job can have at most {workflow.MAX_CACHES} caches.")
                continue
            taken.update({place.casefold(): "another cache" for place in cache.paths})
            native.append((cache, partner))
            for one in filter(None, (cache, partner)):
                self.keep_cache(one)
        return [{"key": cache.key, "paths": cache.paths, "restore_keys": cache.restore} if cache.restore else
                {"key": cache.key, "paths": cache.paths} for cache, _ in native]

    def keep_cache(self, cache):
        saved = "saved after the last step if the whole job succeeds"
        text = {"both": f"The cache is restored before the first step and {saved}.",
                "restore": "The cache is restored before the first step.",
                "save": f"The cache is {saved}, with the files as they are then."}[cache.kind]
        if cache.kind != "save":
            text += " GitHub keeps caches of different branches apart. Kazeni has its own rules and size limits."
        self.note(*cache.step, cache.feature, D, text + cache.detail, covers=cache.feature == "cache")
        if cache.late and cache.kind != "save":
            self.note(*cache.step, cache.feature, D, "Commands before this step already see the cached files.",
                      covers=False)
        if cache.hashed:
            item, child = (cache.options["key"][0], cache.options["key"][2]) if "key" in cache.options else cache.step
            self.note(item, child, "hash_files", D, "The hash covers committed files only. Files made by earlier steps "
                                                    "do not change the key.", covers=False)
        for option, (item, _, child) in cache.options.items():
            self.note(item, child, "cache_option", *cache.notes.get(option, (T, "")))

    def runner(self, node, path):
        if isinstance(node, yaml.SequenceNode) and len(node.value) == 1:
            node = node.value[0]
        if not isinstance(node, yaml.ScalarNode):
            raise Unknown("runner_other", "Kazeni CI cannot select a runner by group or by several labels.")
        label = self.text(node, path, self.job.fixed()).strip()
        platform = _platform(label)
        if platform is None:
            raise Unknown("runner_other", f"Kazeni CI has no {show(label)} runner.")
        return platform, label

    def job_limits(self, spec, path, contexts, reasons):
        limit = workflow.MAX_TIMEOUT_MINUTES
        timeout = limit
        if "timeout-minutes" in spec:
            key, node = spec["timeout-minutes"]
            place = path + ".timeout-minutes"
            try:
                wanted = self.minutes(node, place, contexts, "timeout")
                timeout = min(wanted, limit)
                self.note(key, place, "timeout", D, "Kazeni also counts time spent queuing and booting." if
                          wanted <= limit else f"The limit is {limit} minutes instead of {wanted}.")
            except Unknown as exc:
                self.stop(key, place, exc, reasons)
        else:
            self.note(spec["runs-on"][0], path + ".runs-on", "timeout", D,
                      f"No timeout is set. The job stops after {limit} minutes instead of GitHub's 360.")
        if "continue-on-error" in spec:
            key, node = spec["continue-on-error"]
            place = path + ".continue-on-error"
            try:
                if self.boolean(node, place, contexts, "job_continue_on_error"):
                    raise Unknown("job_continue_on_error", "A failed job always fails the run.")
                self.note(key, place, "job_continue_on_error", T)
            except Unknown as exc:
                self.stop(key, place, exc, reasons)
        return timeout

    # ------------------------------------------------------------ steps
    def step(self, node, path):
        fields = _items(node, path)
        if ("run" in fields) == ("uses" in fields):
            raise _invalid(path, "needs either 'run' or 'uses'")
        state = self.job
        with self.quietly():
            own, _ = self.step_environment(fields, path)
        contexts = state.contexts(own)
        reasons = []
        self.checks_version = self.unsure = False
        caching = "uses" in fields and to_text(_scalar(fields["uses"][1], path)).strip().lower().startswith("actions/cache")
        when, note = "success", None
        if "if" in fields:
            key, value = fields["if"]
            try:
                when, note = self.step_condition(_scalar(value, path + ".if"), contexts, own)
                if caching and when not in {"success", "failure", "always", "never"}:
                    raise Unknown("step_if", "Whether the step runs is only known during the run.")
            except Unknown as exc:
                when = None
                if caching:  # Without the cache, it does not matter whether GitHub would have run the step.
                    self.note(key, path + ".if", "step_if", U, str(exc))
                    self.unsure = True
                else:
                    self.stop(key, path + ".if", exc, reasons)
            if when == "never":
                status, text = note
                self.note(key, path, "step_if", status, text)
                if "id" in fields:
                    state.values.steps[to_text(_scalar(fields["id"][1], path)).lower()] = None
                return
            if when:
                self.note(key, path + ".if", "step_if", *(note or (T, "")))
        made = {}
        name = self.step_name(fields, path, contexts)
        try:
            if "run" in fields:
                made = self.command(fields, path, contexts, own, reasons)
            else:
                made = self.use(fields, path, contexts, when, reasons)
        except _Stop:
            pass
        native = bool(made)
        for option in ("continue-on-error", "timeout-minutes"):
            if option in fields:
                self.step_limit(option, *fields[option], _field(path, option), contexts, made if native else None,
                                reasons)
        for option, (key, _) in fields.items():
            if option not in {"run", "uses", "with", "name", "id", "if", "env", "continue-on-error",
                              "timeout-minutes", "shell", "working-directory"}:
                self.unknown_field(key, _field(path, option), reasons)
        if reasons:
            label = name or (to_text(_scalar(fields["uses"][1], path)) if "uses" in fields else "run")
            self.lost_upload = self.lost_upload or "uses" in fields and state.name in self.uploading
            made = _failing(state.platform, label, reasons)
            native = True
        elif native and name:
            made = {"name": name, **{key: value for key, value in made.items() if key != "name"}}
        if "id" in fields:
            self.identify(*fields["id"], path + ".id", made if native and not reasons else None, "run" in fields)
        if native:
            if when and when != "success":
                made["if"] = when
            state.steps.append(made)
        state.ran = state.ran or "run" in fields
        if "run" in fields and "GITHUB_ENV" in to_text(_scalar(fields["run"][1], path)).upper():
            state.values.loose = True

    def step_environment(self, fields, path):
        state = self.job
        return self.environment(fields.get("env"), path + ".env", state.contexts(), state.env,
                                runtime.Finder(state.values, state.env))

    def identify(self, key, node, path, made, command):
        """Give the native step its ID, so that later expressions can refer to it."""
        name = to_text(_scalar(node, path))
        steps = self.job.values.steps
        if made is None:
            self.note(key, path, "step_id", T, "No native step has this ID. Each use is reported where it occurs.")
        elif not runtime.native.NAME.fullmatch(name) or name.lower() in {step[0].lower() for step in steps.values() if step}:
            self.note(key, path, "step_id", U, "The ID is too long, not allowed or used twice. Each use is reported "
                                               "where it occurs.")
        else:
            made["id"] = name
            steps[name.lower()] = name, command
            self.note(key, path, "step_id", T)

    def step_condition(self, value, contexts, own):
        lost = "A cancelled run destroys the guest, so the step does not run then."
        try:
            success, failure, cancelled = condition(value, contexts)
        except Unknown:
            state = self.job
            when, cancelled = runtime.condition(value, contexts, runtime.Finder(state.values, state.env, own),
                                               {"cancelled": False})
            if when != "never":
                return when, (D, lost) if cancelled else None
            success = failure = False
        if success or failure:
            when = "always" if success and failure else "success" if success else "failure"
            return when, (D, lost) if cancelled else None
        if cancelled:
            return "never", (U, "The step only runs after a cancellation, which destroys the guest. It is left out.")
        return "never", (T, "The step can never run here, so it is left out.")

    def step_name(self, fields, path, contexts):
        if "name" not in fields:
            return ""
        key, node = fields["name"]
        try:
            text = self.text(node, path + ".name", contexts, self.keep)
        except Unknown:
            self.note(key, path + ".name", "step_name", D, "The name depends on a value from GitHub, so it is left out.")
            return ""
        name = text if text.isprintable() and text.strip() and len(text.encode("utf-8")) <= 128 else _label(text)
        if "${{" in workflow._MATRIX_REFERENCE.sub("", name) or not self.symbolic and "${{" in name:
            name = _label(name)
        self.note(key, path + ".name", "step_name", T if name == text else D,
                  "" if name == text else "The name was shortened or unusual characters were removed.")
        return name

    def step_limit(self, option, key, node, path, contexts, made, reasons):
        feature = "step_continue_on_error" if option == "continue-on-error" else "step_timeout"
        try:
            if option == "continue-on-error":
                value = self.boolean(node, path, contexts, feature)
                if made is None and value:
                    self.note(key, path, feature, D, "The native setting cannot be ignored if it fails.")
                    return
                if value and self.checks_version:
                    self.note(key, path, feature, D, "GitHub ignores a failed installation. Here, a wrong version of "
                                                     "the tool still fails the job.")
                    return
                if made is not None and value:
                    made["continue_on_error"] = True
            else:
                value = self.minutes(node, path, contexts, feature)
                if made is None:
                    self.note(key, path, feature, D, "No native step remains, so the limit has no effect.")
                    return
                made["timeout_minutes"] = min(value, workflow.MAX_TIMEOUT_MINUTES)
                if value > workflow.MAX_TIMEOUT_MINUTES:
                    self.note(key, path, feature, D, f"The limit is {workflow.MAX_TIMEOUT_MINUTES} minutes instead of "
                                                     f"{value}.")
                    return
            self.note(key, path, feature, T)
        except Unknown as exc:
            self.stop(key, path, exc, reasons)

    # ------------------------------------------------------------ run
    def command(self, fields, path, contexts, own, reasons):
        state = self.job
        made = {}
        if "with" in fields:
            self.unknown_field(fields["with"][0], path + ".with", reasons)
        own, blocked = self.step_environment(fields, path)
        reasons += blocked
        directory = state.defaults.get("working-directory", "")
        place = path + ".working-directory"
        key = fields["run"][0]
        try:
            if "working-directory" in fields:
                key = fields["working-directory"][0]
                directory = self.directory(fields["working-directory"][1], place, contexts)
            directory = _relative(directory, state.platform, "working_directory")
            if "working-directory" in fields:
                self.note(key, place, "working_directory", T)
        except Unknown as exc:
            self.stop(key, place if "working-directory" in fields else path + ".run", exc, reasons)
        shell = state.defaults.get("shell", "")
        key, node = fields["run"]
        place = path + ".run"
        try:
            if "shell" in fields:
                shell = self.text(fields["shell"][1], path + ".shell", contexts)
            script = self.script(key, node, place, contexts, own, shell.strip())
            run = self.native(key, place, script, shell.strip(), own)
            if len(run.encode("utf-8")) > workflow.MAX_COMMAND_BYTES:
                raise Unknown("limit", f"The command exceeds {workflow.MAX_COMMAND_BYTES // 1024} KiB.")
        except Unknown as exc:
            if "shell" in fields:
                self.note(fields["shell"][0], path + ".shell", "defaults", T)
            self.stop(key, place, exc, reasons)
            raise _Stop from None
        if "shell" in fields:
            self.note(fields["shell"][0], path + ".shell", "defaults", T)
        self.warnings(key, place, script)
        if "name" not in fields and run != script:
            first = next((line.strip() for line in script.splitlines() if line.strip()), "")
            made["name"] = _label("Run " + first)
        made["run"] = run
        if directory:
            made["working_directory"] = directory
        if own:
            made["env"] = own
        return made

    def script(self, key, node, path, contexts, own, shell):
        """Return the script text after substitution. It may contain self.token for the commit."""
        value = to_text(_scalar(node, path))
        state = self.job
        self.token = _unused("KAZENI-SOURCE-COMMIT", value)
        used, late, blank = [], {}, _unused("KAZENIVALUE", value)
        find = runtime.Finder(state.values, state.env, own, separate=True)

        def keep(tree):
            if reference(tree) in {("github", "sha")}:
                if self.job.platform != "linux-x64":
                    raise Unknown("expression_sha", "The commit is not available inside the Windows guest.")
                used.append(True)
                return self.token
            if kept := self.keep(tree):
                return kept
            parts = reference(tree)
            template = own.get(parts[1]) if parts and parts[0] == "env" and len(parts) == 2 else None
            if not (isinstance(template, str) and "${{" in template):
                text = runtime.live(tree, contexts, find)
                template = text and "${{ " + text + " }}"
            # A marker stands for the value until the quotes around it are known.
            return late.setdefault(template, f"{blank}{len(late)}X") if template else None

        script = interpolate(value, contexts, keep)
        if late:
            names = {}
            for template, marker in late.items():
                name = runtime.variable(re.sub(r"\$\{\{|\}\}", " ", template),
                                       {*state.env, *own, *names.values(), *re.findall(r"\w+", value.upper())})
                names[marker] = name
                own[name] = template
            script = runtime.insert(script, names, shell, state.platform == "windows-x64")
        if not script.strip():
            raise Unknown("unknown_field", "The command is empty.")
        if len(script.encode("utf-8")) > workflow.MAX_COMMAND_BYTES:
            raise Unknown("limit", f"The command exceeds {workflow.MAX_COMMAND_BYTES // 1024} KiB.")
        if not used:
            self.token = ""
        remaining = workflow._MATRIX_REFERENCE.sub("", script) if self.symbolic else script
        if "${{" in remaining:
            raise Unknown("expression_other", "The command contains expression text after substitution.")
        if workflow._COMMAND_CONTROL.search(script):
            raise Unknown("limit", "The command contains control characters that native workflows do not allow.")
        if late:
            self.note(key, path, "expression_run", D, "Values that are only known during the run are passed in the "
                      f"variables {show(', '.join(names.values()), 300)}. Special characters in them stay plain text.")
        if "${{" in value and used:
            self.note(key, path, "expression_sha", T, "The commit is read inside the guest.")
        elif value.count("${{") > len(late):
            self.note(key, path, "expression_static", T, "Expressions were replaced with their values.")
        return script

    def native(self, key, path, script, shell, own):
        """Return the native command for a script written for a GitHub shell."""
        if match := _RUNNER_COMMAND.search(script):
            raise Unknown("runner_command", f"{show(match[0])} has no effect outside GitHub's runner.")
        linux = self.job.platform == "linux-x64"
        prelude = []
        found = [match[0] for match in _RUNNER_VARIABLE.finditer(script)]
        if not linux:
            found += [match[0] for match in _WINDOWS_VARIABLE.finditer(script)]
        for original in dict.fromkeys(found):
            name = original.upper()
            if name == "GITHUB_TOKEN":
                raise Unknown("secrets", "Kazeni guests receive no GitHub token.")
            if name in _RUNNER_FILES and (original == name or not linux):
                if name == "GITHUB_STEP_SUMMARY":
                    self.note(key, path, "step_summary", D, "The summary appears in the step's log as plain text.")
                else:
                    self.note(key, path, "runner_file", T, f"{name} names a file, as on GitHub.")
                continue
            if original in _STATIC_VARIABLES or not linux and name in _STATIC_VARIABLES:
                own[name] = _STATIC_VARIABLES[name][self.job.platform]
            elif original == "GITHUB_SHA" and linux:
                prelude = ["GITHUB_SHA=$KAZENI_COMMIT" if self.job.container else
                           'GITHUB_SHA=$(jq -er .commit "$XDG_RUNTIME_DIR/kazeni-agent.json")', "export GITHUB_SHA"]
            else:
                raise Unknown("runner_variable_other", f"The variable {show(original)} is not set in the guest.")
            self.note(key, path, "runner_variable", T, f"{name} is set for this step.")
        run = (self.linux if linux else self.windows)(key, path, script, shell)
        return "\n".join([*prelude, run])

    def linux(self, key, path, script, shell):
        if self.job.container:
            return self.inside(key, path, script, shell)
        if shell == "" and not self.token:
            self.note(key, path, "run_bash", T)
            return "set +o pipefail\n" + script if _PIPES.search(script) else script
        if shell == "bash" and not self.token:
            self.note(key, path, "run_bash", T)
            return script
        if shell in {"", "bash"}:
            self.note(key, path, "run_bash", T)
            return _linux_file(script, "bash -e" if shell == "" else "bash --noprofile --norc -eo pipefail", self.token)
        if shell == "sh":
            self.note(key, path, "run_sh", D, "`sh` is Bash in POSIX mode on Arch Linux, not Dash.")
            return _linux_file(script, "sh -e", self.token)
        if shell == "python":
            self.note(key, path, "run_python", D, f"The guest has Python {LINUX_IMAGE['python']}.")
            return _linux_file(script, "python", self.token)
        raise Unknown("run_other", f"The Linux image cannot run the shell {show(shell)}.")

    def inside(self, key, path, script, shell):
        """Return a command for the shell of the job's container. That is Bash or, without it, sh.

        The runner sets KAZENI_COMMIT in every container.
        """
        if shell == "bash":
            self.note(key, path, "run_bash", T)
            if self.token:
                return _linux_file(script, "bash --noprofile --norc -eo pipefail", self.token, None)
            return ('if [ -z "$BASH_VERSION" ]; then echo "This step needs Bash, which the container does not have." >&2; '
                    "exit 1; fi\n" + script)
        if shell in {"", "sh"}:
            self.note(key, path, "run_sh", T, "GitHub also uses sh in a container unless the workflow names a shell."
                      if shell == "" else "")
            return _linux_file(script, "sh -e", self.token, None)
        if shell == "python":
            self.note(key, path, "run_python", D, "The container must include Python.")
            return _linux_file(script, "python", self.token, None)
        raise Unknown("run_other", f"Kazeni cannot run the shell {show(shell)} in a container.")

    def windows(self, key, path, script, shell):
        if shell == "powershell":
            self.note(key, path, "run_powershell", T)
            return script
        if shell in {"", "pwsh"}:
            if match := _PWSH.search(_PWSH_QUOTED.sub(_unquoted, script)):
                raise Unknown("run_pwsh", f"{show(match[0])} needs PowerShell 7. The guest runs Windows PowerShell 5.1.")
            self.note(key, path, "run_pwsh", D, "The command runs in Windows PowerShell 5.1 instead of PowerShell 7.")
            return script
        if shell == "cmd":
            made = _windows_file(script, ".cmd", "run_cmd",
                                 "(\"@echo off`n$text`n\".Replace(\"`r\", '').Replace(\"`n\", \"`r`n\"))",
                                 '& $env:ComSpec /D /E:ON /V:OFF /S /C "CALL $script"')
            self.note(key, path, "run_cmd", T)
            return made
        if shell == "bash":
            made = _windows_file(script, ".sh", "run_bash_windows", "(\"$text`n\".Replace(\"`r\", ''))",
                                 '& "$env:ProgramFiles\\Git\\bin\\bash.exe" --noprofile --norc -eo pipefail '
                                 "($script.Replace('\\', '/'))")
            self.note(key, path, "run_bash_windows", D, "Your Windows image must include Git for Windows.")
            return made
        if shell == "python":
            made = _windows_file(script, ".py", "run_python", "\"$text`n\"", "& python $script")
            self.note(key, path, "run_python", D, "Your Windows image must include Python.")
            return made
        raise Unknown("run_other", f"The Windows guest cannot run the shell {show(shell)}.")

    def warnings(self, key, path, script):
        if self.symbolic:
            return
        if match := _LOG_COMMAND.search(script):
            self.note(key, path, "log_command", D, f"{match[0]} appears in the log as plain text.")
        # Combinations of a matrix usually share the script. The bound keeps hostile input from taking minutes.
        if script not in self.scanned:
            if sum(map(len, self.scanned)) + len(script) > MAX_SCANNED:
                self.note(key, path, "network", D, "The workflow is too long to look for downloads and missing tools "
                                                   "in this command.")
                return
            lines = [re.sub(r"(^|\s)#.*", r"\1", line).strip() for line in script.replace("\\\n", " ").splitlines()]
            self.scanned[script] = (
                list(dict.fromkeys(show(match[1], 40) for line in lines for match in _NETWORK.finditer(line))),
                sorted({match[1] for line in lines for match in _COMMAND_WORD.finditer(line)} & _LINUX_MISSING))
        network, missing = self.scanned[script]
        if network:
            self.note(key, path, "network", D, f"Guests are offline. These commands fail if they need to download "
                                               f"anything: {', '.join(network[:6])}.")
        if self.job.platform == "linux-x64" and missing and not self.job.container:
            self.note(key, path, "missing_tool", D, f"The Linux image does not include {', '.join(missing)}.")

    # ------------------------------------------------------------ uses
    def use(self, fields, path, contexts, when, reasons):
        key, node = fields["uses"]
        place = path + ".uses"
        original = to_text(_scalar(node, place)).strip()
        name, _, ref = original.partition("@")
        name = name.lower()
        options = {option.lower(): (item, value, _field(path + ".with", option))
                   for option, (item, value) in _items(fields["with"][1], path + ".with").items()
                   } if "with" in fields else {}
        for option in ("shell", "working-directory"):
            if option in fields:
                self.unknown_field(fields[option][0], _field(path, option), reasons)
        handler = {"actions/checkout": self.checkout, "actions/upload-artifact": self.upload,
                   "actions/download-artifact": self.download, "actions/cache": self.cache,
                   "actions/cache/restore": self.cache, "actions/cache/save": self.cache}.get(name)
        if name in _SETUP:
            handler = self.setup
        if handler is None or not ref:
            self.whole_step(fields, path)
            kind = ("Docker actions are not run." if name.startswith("docker://") else
                    "Local actions are not read or run." if name.startswith((".", "$/")) else
                    f"The images have no tool for {show(original)}." if name.startswith("actions/setup-") else
                    f"The action {show(original)} is not read or run.")
            feature = "setup_tool" if name.startswith("actions/setup-") else "action_other"
            self.stop(key, place, Unknown(feature, kind), reasons)
            raise _Stop
        self.when = when
        decided = when in {None, "success", "always"}
        if handler != self.cache and not decided and (when == "failure" or handler != self.setup):
            self.whole_step(fields, path)
            feature = {"actions/checkout": "checkout", "actions/upload-artifact": "upload",
                       "actions/download-artifact": "download"}.get(name, "setup_tool")
            self.stop(key, place, Unknown(feature, "The native equivalent cannot depend on " + (
                "an earlier failure." if when == "failure" else "what happens during the run.")), reasons)
            raise _Stop
        if "env" in fields:
            self.note(fields["env"][0], path + ".env", "env", T, "The native equivalent does not use it.")
        if "with" in fields and not options:
            self.note(fields["with"][0], path + ".with", "expression_static", T)
        self.contexts = contexts
        try:
            made = handler(key, place, name, ref, options, fields, reasons)
        except Unknown as exc:
            self.stop(key, place, exc, reasons)
            made = {}
        for item, _, child in options.values() if handler != self.cache else ():
            if child not in self.report.covered:
                self.note(item, child, "unknown_field", U, "This option was not examined, because the action could "
                                                           "not be translated.")
        return made

    def whole_step(self, fields, path):
        """The action itself is untranslated, so its settings need no separate explanation."""
        for option in ("with", "env"):
            if option in fields:
                self.note(fields[option][0], _field(path, option), "action_other", U,
                          "These settings belong to an action that was not translated.")

    def option(self, options, name, default=""):
        if name not in options:
            return default
        _, node, path = options[name]
        return self.text(node, path, self.contexts, self.keep if name == "name" else None)

    def checkout(self, key, path, _name, _ref, options, _fields, reasons):
        state = self.job
        harmless = {"persist-credentials", "show-progress", "set-safe-directory", "clean", "github-server-url"}
        allowed = {"fetch-depth": {"1", ""}, "submodules": {"false", ""}, "lfs": {"false", ""},
                   "fetch-tags": {"false", ""}, "path": {"", ".", "./"}, "ref": {""}, "repository": {""},
                   "token": set(), "ssh-key": set(), "sparse-checkout": {""}}
        for option, (item, node, child) in options.items():
            try:
                if option not in harmless:
                    head = option == "ref" and isinstance(node, yaml.ScalarNode) and _HEAD_SHA.fullmatch(node.value)
                    if not head and self.option(options, option) not in allowed.get(option, ()):
                        raise Unknown("checkout_option", {
                            "fetch-depth": "The guest has no Git history or tags.",
                            "submodules": "Submodules are not part of the checkout.",
                            "lfs": "LFS files are not part of the checkout.",
                        }.get(option, f"The checkout option {show(option)} is not supported."))
                self.note(item, child, "checkout_option", T)
            except Unknown as exc:
                self.stop(item, child, exc, reasons)
        if state.checked_out:
            raise Unknown("checkout", "A second checkout would reset files that earlier steps changed.")
        if state.inputs:
            raise Unknown("checkout", "This checkout would delete the artifacts downloaded before it.")
        state.checked_out = True
        self.note(key, path, "checkout", D, "Every job starts with the commit's files, without Git history."
                  if state.platform == "linux-x64" else
                  "Every job starts with the commit's files, without a .git directory.")
        if state.ran:
            self.note(key, path, "checkout", D, "Files made by earlier steps are kept. GitHub would delete them.")
        return {}

    def setup(self, key, path, name, ref, options, fields, reasons):
        state = self.job
        tool, version_option, harmless = _SETUP[name]
        linux = state.platform == "linux-x64"
        # Only the run shows what a container has.
        image = dict.fromkeys(_CONTAINER_VERSION, "") if state.container else LINUX_IMAGE if linux else WINDOWS_IMAGE
        where = "container" if state.container else "image"
        wanted, components = "", []
        manager = ""
        if tool == "go" and not re.fullmatch(r"v[1-3](?:\.\d+)*", ref):
            manager = "true"  # From version 4, setup-go has a cache unless it is turned off.
        if name == "dtolnay/rust-toolchain":
            wanted = "" if ref in {"master", "main", "v1"} or re.fullmatch(r"[0-9a-f]{40}", ref) else ref
            if not wanted and "toolchain" not in options:
                raise Unknown("setup_option", "The Rust version is not written in the workflow.")
        for option, (item, node, child) in options.items():
            try:
                text = self.option(options, option).strip()
                if option == version_option:
                    wanted = text
                    if text and scalar(node) != node.value and to_text(scalar(node)) != node.value:
                        self.note(item, child, "setup_option", D, f"GitHub reads the unquoted number {node.value} as "
                                                                  f"{text}. This import does the same.")
                elif option == "cache":
                    manager = text if text != "false" and (text or tool != "go") else "" if text else manager
                    if not manager:
                        self.note(item, child, "setup_cache", T)
                    continue
                elif option == "package-manager-cache":
                    off = text == "false"
                    self.note(item, child, "setup_cache", T if off else U,
                              "" if off else "The automatic cache is left out.")
                    continue
                elif option in {"architecture", "target", "targets", "msbuild-architecture"} and text in {
                        "", "x64", "x86_64-pc-windows-msvc"}:
                    pass
                elif option in {"components", "component"} and tool == "rust":
                    components = [part for part in re.split(r"[\s,]+", text) if part]
                    if set(components) - {"cargo", "clippy", "rustc", "rustfmt", "rust-std"}:
                        raise Unknown("setup_option", "The image includes only Cargo, Clippy, rustc and rustfmt.")
                elif option not in harmless:
                    raise Unknown("setup_option", "Version files are not read. Write the version in the workflow."
                                  if option.endswith("-file") else
                                  f"The option {show(option)} is not supported.")
                self.note(item, child, "setup_option", T)
            except Unknown as exc:
                self.stop(item, child, exc, reasons)
        if tool not in image:
            raise Unknown("setup_tool", f"A Linux container has no {tool}." if state.container else
                          f"The Kazeni Linux image does not include {tool}.")
        versions = [part.strip() for part in wanted.splitlines() if part.strip()] or [""]
        if len(versions) > 1 and tool != "dotnet":
            raise Unknown("setup_option", "Only one version can be checked.")
        prefixes = []
        for version in versions:
            match = _VERSION.fullmatch(version)
            if not match and version.lower() not in _MOVING:
                raise Unknown("setup_option", f"The version {show(version)} is not an exact version or a prefix.")
            prefixes.append(match[1] if match else "")
        for prefix in prefixes:
            ours, theirs = image[tool].split("."), prefix.split(".")
            if not prefix:
                self.note(key, path, "setup_tool", D, f"Any {tool} version in the {where} is accepted.")
            elif not state.container and any(a != b for a, b in zip(ours, theirs)):
                if linux:
                    raise Unknown("setup_tool", f"The Linux image has {tool} {image[tool]}, not {prefix}.")
                self.note(key, path, "setup_tool", D, f"The documented Windows image has {tool} {image[tool]}. The step "
                                                      f"fails unless your image has {prefix}.")
        self.note(key, path, "setup_tool", D, f"Nothing is installed. The step checks the {tool} version in the {where}.")
        if manager:
            self.setup_cache(key, path, tool, manager, prefixes, options, fields)
        label = f"Check {tool} {', '.join(prefixes)}".rstrip(" ,")
        self.checks_version = True
        return {"name": label, "run": _check_container(tool, prefixes, components) if state.container else
                _check(tool, prefixes, linux, components)}

    def setup_cache(self, key, path, tool, manager, prefixes, options, fields):
        state = self.job
        item, _, child = options.get("cache", (key, None, path))
        cache = _Cache("both", (item, child), {}, late=state.ran, hashed=True, feature="setup_cache",
                       outputs=_Outputs({"cache-hit": "false"}))
        state.caches.append(cache)
        if "cache" in options:
            self.report.covered.add(child)  # The note follows after the last step.
        if "id" in fields:
            state.ids[to_text(_scalar(fields["id"][1], path))] = {"outputs": cache.outputs}
        if state.platform == "linux-x64":
            cache.problem = ("Guests are offline, so it would stay empty." if state.container else
                             "The Linux image has no pip, so it would stay empty.")
            return
        if (tool, manager) not in _SETUP_CACHE:
            cache.problem = f"Where {tool} keeps the files of {show(manager)} is not certain."
            return
        cache.paths, files = _SETUP_CACHE[tool, manager]
        name = f"setup-{tool}-Windows-x64-" + (f"{tool}-{prefixes[0] or 'any'}-" if tool in {"python", "go"} else "") + (
            manager if manager != "true" else "modules" if tool == "go" else "packages")
        try:
            if chosen := self.option(options, "cache-dependency-path").strip():
                files = _hash_patterns(chosen, state.platform)
            if "${{" in "".join(files) or len(files) > workflow.MAX_CACHE_ENTRIES:
                raise Unknown("hash_files", "The dependency files are not known before the run.")
        except Unknown as exc:
            self.note(options["cache-dependency-path"][0], options["cache-dependency-path"][2], exc.feature, U, str(exc))
            cache.problem = str(exc)
            return
        cache.key = f"{name}-${{{{ hashFiles({', '.join(repr(file) for file in files)}) }}}}"
        if tool == "python":
            cache.restore = [name + "-"]
        cache.detail = (f" The key is built from {show(', '.join(files))}. GitHub fails the step if no such file "
                        "exists. Kazeni does not.")

    def cache(self, key, path, name, _ref, options, fields, reasons):
        state = self.job
        kind = {"actions/cache": "both", "actions/cache/restore": "restore", "actions/cache/save": "save"}[name]
        cache = _Cache(kind, (key, path), options, late=state.ran)
        state.caches.append(cache)
        problems = []
        if self.unsure or self.when == "failure":
            problems.append("The step runs only under a condition that Kazeni does not know in advance."
                            if self.unsure else "The step runs only after a failure.")
        elif self.when == "always" and kind == "save":
            cache.notes["key"] = D, "GitHub also saves the cache after a failure. Kazeni does not."
        for option, (item, node, child) in options.items():
            try:
                if option == "key":
                    found = self.cache_key(node, child, self.contexts, cache)
                    if len(found) != 1:
                        raise Unknown("cache_option", "The key must be a single line.")
                    cache.key = found[0]
                elif option == "path":
                    cache.paths = self.cache_paths(node, child, self.contexts)
                elif option == "restore-keys" and kind != "save":
                    cache.restore = self.cache_key(node, child, self.contexts, cache)
                elif option in {"fail-on-cache-miss", "lookup-only", "enablecrossosarchive", "save-always"}:
                    on = self.boolean(node, child, self.contexts, "cache_option")
                    if on and option == "fail-on-cache-miss" and kind != "save":
                        self.stop(item, child, Unknown("cache_option", "A Kazeni job cannot fail because of a missing "
                                                       "cache. Pass the files as an artifact instead."), reasons)
                        problems.append("The step must fail without a hit.")
                    elif on and option == "lookup-only" and kind != "save":
                        raise Unknown("cache_option", "The step only looks for a cache and does not restore it.")
                    elif on and option != "fail-on-cache-miss":
                        cache.notes[option] = D, {
                            "enablecrossosarchive": "Whether Linux and Windows jobs share a cache follows Kazeni's rules.",
                            "save-always": "Kazeni saves nothing after a failure."}.get(option, "It has no effect here.")
                elif option != "upload-chunk-size":
                    cache.notes[option] = D, "The action ignores this option."
            except Unknown as exc:
                if option == "fail-on-cache-miss":
                    self.stop(item, child, exc, reasons)
                else:
                    self.note(item, child, exc.feature, U, str(exc))
                problems.append(str(exc))
        hashed_early = not state.checked_out and (cache.hashed or any(not place.startswith("~/") for place in cache.paths))
        if hashed_early:
            problems.append("On GitHub this step runs before the checkout.")
        if not problems and not (cache.key and cache.paths):
            problems.append("The step has no key or no path.")
        if not cache.key.endswith(") }}") and cache.key not in cache.restore and cache.key:
            cache.restore.insert(0, cache.key)  # GitHub also accepts a cache whose key starts with this one.
        if len(cache.restore) > workflow.MAX_CACHE_ENTRIES:
            problems.append(f"A cache can have at most {workflow.MAX_CACHE_ENTRIES} restore keys.")
        cache.problem = " ".join(problems)
        if kind != "save":
            # Without a hit GitHub sets this output to an empty string.
            cache.outputs.update({"cache-hit": "", **({"cache-matched-key": ""} if kind == "restore" else {})})
            if "id" in fields:
                state.ids[to_text(_scalar(fields["id"][1], path))] = {"outputs": cache.outputs}
        return {}

    def artifact_name(self, options, default=""):
        """Resolve an artifact name. The commit is the same for a whole run, so its text can be fixed."""
        if "name" not in options:
            return default
        item, node, path = options["name"]
        replaced = []

        def keep(tree):
            if reference(tree) == ("github", "sha"):
                replaced.append(True)
                return "commit"
            return self.keep(tree)

        text = self.text(node, path, self.contexts, keep)
        if replaced:
            self.note(item, path, "expression_sha", D, "The name contains the text `commit` instead of the commit ID.")
        return text or default

    def upload(self, key, path, _name, _ref, options, _fields, reasons):
        state = self.job
        for option, (item, node, child) in options.items():
            try:
                if option == "if-no-files-found":
                    strict = self.option(options, option) == "error"
                    self.note(item, child, "upload_option", T if strict else D,
                              "" if strict else "A missing file fails the job.")
                elif option == "retention-days":
                    self.note(item, child, "upload_option", D, "Kazeni's own retention settings apply.")
                elif option in {"compression-level", "include-hidden-files"}:
                    self.note(item, child, "upload_option", T)
                elif option not in {"name", "path"}:
                    raise Unknown("upload_option", f"The option {show(option)} is not supported.")
            except Unknown as exc:
                self.stop(item, child, exc, reasons)
        if "path" not in options:
            raise Unknown("upload_path", "The step names no file.")
        item, node, child = options["path"]
        try:
            hidden = self.option(options, "include-hidden-files") == "true"
            raw = _WORKSPACE.sub("", to_text(_scalar(node, child)))
            text = interpolate(raw, self.contexts, self.keep).strip()
            if "\n" in text or re.search(r"[*?\[\]!]", workflow._MATRIX_REFERENCE.sub("", text)):
                raise Unknown("upload_path", "Only one file can be collected, not a pattern or a list.")
            if text.endswith(("/", "\\")):
                raise Unknown("upload_path", "A directory cannot be collected.")
            file = self.symbolic and text or _relative(text, state.platform, "upload_path")
            last = file.rpartition("/")[2]
            if "." not in last.strip("."):
                raise Unknown("upload_path", f"{show(file) or 'The checkout'} looks like a directory, which cannot be "
                                             "collected.")
            if not hidden and any(part.startswith(".") for part in file.split("/")):
                raise Unknown("upload_path", "GitHub skips hidden files unless include-hidden-files is set.")
            self.note(item, child, "upload", D, "The file is collected at the end of the job, if the job succeeds.")
        except Unknown as exc:
            self.stop(item, child, exc, reasons)
            file = None
        native = self.artifact_name(options, "artifact")
        if "name" in options:
            self.note(options["name"][0], options["name"][2], "expression_static", T)
        safe = workflow._MATRIX_REFERENCE.sub("x", native) if self.symbolic else native
        if not workflow._ARTIFACT_NAME.fullmatch(safe) or not workflow._windows_component(safe):
            raise Unknown("upload_option", f"The artifact name {show(native)} contains characters Kazeni does not allow.")
        if any(entry["name"] == native for entry in state.artifacts):
            raise Unknown("upload_option", f"The artifact {show(native)} is uploaded twice.")
        self.note(key, path, "upload", D, "The file is stored as it is, not in a ZIP archive. Smaller size limits apply.")
        if file and not reasons:
            state.artifacts.append({"name": native, "path": file})
        return {}

    def download(self, key, path, _name, ref, options, _fields, reasons):
        state = self.job
        if self.condition != "success" and runtime.native.explicit(self.condition):
            raise Unknown("download", "This job can run although another job failed or was skipped. A native job then "
                                      "has no input files.")
        for option, (item, node, child) in options.items():
            if option in {"name", "path", "pattern", "merge-multiple"}:
                self.note(item, child, "download", D, "The files are copied before the first step.")
            else:
                self.stop(item, child, Unknown("download", "Only artifacts from the same run are available."
                                               if option in {"run-id", "repository", "github-token"} else
                                               f"The option {show(option)} is not supported."), reasons)
        merge = "merge-multiple" in options and self.boolean(
            options["merge-multiple"][1], options["merge-multiple"][2], self.contexts, "download")
        target = self.directory(options["path"][1], options["path"][2], self.contexts) if "path" in options else ""
        target = _relative(target, state.platform, "download")
        name = self.artifact_name(options)
        needed = self.closure[state.name]
        available = [(job, *item) for job in self.variants if job in needed for item in self.uploads.get(job, ())]
        if name:
            found = [item for item in available if item[2] == name]
            if len(found) != 1:
                raise Unknown("download", f"No single translated upload named {show(name)} exists in a job that this "
                                          "job needs.")
            merge = True
        else:
            pattern = self.option(options, "pattern") or "*"
            if re.search(r"[^\w.*?-]", pattern):
                raise Unknown("download", f"The pattern {show(pattern)} is not supported.")
            # The set of artifacts is only certain once every upload in the run has finished and was translated.
            if self.uploading - needed or any(not self.uploads.get(job) for job in self.uploading) or \
                    self.lost_upload:
                raise Unknown("download", "The set of artifacts is not certain. Name each artifact, or add every "
                                          "uploading job to `needs`.")
            found = [item for item in available if fnmatchcase(item[2], pattern)]
            if not found:
                raise Unknown("download", "No translated upload matches.")
            if len(found) == 1 and not merge:
                # From version 5, a single match is written to `path` itself, without a directory for its name.
                major = re.fullmatch(r"v(\d+)(?:\.\d+)*", ref or "")
                if not major:
                    raise Unknown("download", "Where a single artifact is written depends on the action's version. "
                                              "Use a version tag, such as v5, or name the artifact.")
                merge = int(major[1]) >= 5
        taken = {item["path"] for item in state.inputs}
        copies = []
        for job, producer, artifact, file in found:
            parts = [target, "" if merge else artifact, posixpath.basename(file)]
            place = _relative("/".join(part for part in parts if part), state.platform, "download")
            if place.split("/")[0].casefold() in {".git", ".kazeni-deps"}:
                raise Unknown("download", f"The path {show(place)} is reserved.")
            if any(f"{other}/".casefold().startswith(f"{place}/".casefold())
                   or f"{place}/".casefold().startswith(f"{other}/".casefold()) for other in taken):
                raise Unknown("download", f"Two artifacts would be written to {show(place)}.")
            taken.add(place)
            copies.append((job, {"job": producer, "name": artifact, "path": place}))
        state.inputs += [item for _, item in copies]
        # A job that is needed indirectly has to be named directly to be an input.
        state.extra_needs += [job for job, _ in copies]
        self.note(key, path, "download", D, "The files are copied before the first step.")
        return {}


def _without(text, parts):
    for part in parts:
        text = text.replace(part, "")
    return text


def _platform(label):
    label = label.lower()
    if label == "linux-x64" or _LINUX_RUNNER.fullmatch(label):
        return "linux-x64"
    if label == "windows-x64" or _WINDOWS_RUNNER.fullmatch(label):
        return "windows-x64"
    return None


def _same(left, right):
    """Compare matrix values. Refuse where GitHub's answer might depend on the type or letter case."""
    if type(left) is type(right):
        if left == right:
            return True
        if not isinstance(left, str) or left.casefold() != right.casefold():
            return False
    elif isinstance(left, (dict, list)) or isinstance(right, (dict, list)):
        return False
    elif to_text(left).casefold() != to_text(right).casefold():
        return False
    raise Unknown("matrix_rules", "A rule compares values that differ only in type or letter case. Write both the "
                                  "same way.")


def _describe(matrix):
    return ", ".join(f"{name}={value if isinstance(value, (dict, list)) else to_text(value)}"
                     for name, value in matrix.items())


def _render(template, choice):
    """Expand a job with a native matrix in the fields where the native parser substitutes values."""
    def replace(text):
        return workflow._MATRIX_REFERENCE.sub(lambda match: choice.get(match[1], match[0]), text)

    job = deepcopy(template)
    job["runs_on"] = replace(job["runs_on"])
    for item in [*job["steps"], *job.get("artifacts", ())]:
        for field in {"name", "run", "path"} & item.keys():
            item[field] = replace(item[field])
    for service in [*job.get("services", {}).values(), *filter(None, [job.get("container")])]:
        service["image"] = replace(service["image"])
    for item in job.get("cache", ()):
        item["key"] = replace(item["key"])
        for field in {"paths", "restore_keys"} & item.keys():
            item[field] = [replace(text) for text in item[field]]
    return job


def _check(tool, prefixes, linux, components):
    """Return a command that prints a tool's version and fails if it is not the wanted one."""
    if linux:
        lines = ["python --version"]
        if prefixes[0]:
            lines.append(f"python -c 'import sys; v = \"%d.%d.%d\" % sys.version_info[:3]; "
                         f"sys.exit(None if (v + \".\").startswith(\"{prefixes[0]}.\") else "
                         f"\"This job needs Python {prefixes[0]}. The image has \" + v)'")
        return "\n".join(lines)
    if tool == "dotnet":
        lines = ["$found = @(dotnet --list-sdks | ForEach-Object { $_.Split(' ')[0] + '.' })", '"dotnet $found"']
        lines += [f"if (-not ($found -like '{prefix}.*')) {{ throw 'This job needs .NET SDK {prefix}.' }}"
                  for prefix in prefixes if prefix]
        return "\n".join(lines)
    lines = [f"$found = [regex]::Match(\"$({_VERSION_COMMAND[tool]})\", '\\d+(\\.\\d+)+').Value", f'"{tool} $found"']
    if prefixes[0]:
        lines.append(f"if (\"$found.\" -notlike '{prefixes[0]}.*') "
                     f"{{ throw \"This job needs {tool} {prefixes[0]}. The image has $found.\" }}")
    lines += [f"cargo {command} --version" for component, command in (("clippy", "clippy"), ("rustfmt", "fmt"))
              if component in components]
    return "\n".join(lines)


def _check_container(tool, prefixes, components):
    """The same for a job's container, whose shell may be Dash or that of BusyBox."""
    lines = [f"found=$({_CONTAINER_VERSION[tool]})", 'echo "$found"']
    lines.append("found=$(echo \"$found\" | sed -n 's/^[^0-9]*\\([0-9][0-9.]*\\).*/\\1/p')")
    for prefix in filter(None, prefixes):
        lines.append(f'case " "$(echo $found | sed "s/ /. /g")". " in *" {prefix}."*) ;; '
                     f'*) echo "This job needs {tool} {prefix}. The container has $found." >&2; exit 1 ;; esac')
    lines += [f"cargo {command} --version" for component, command in (("clippy", "clippy"), ("rustfmt", "fmt"))
              if component in components]
    return "\n".join(lines)


def translate(raw, filename="workflow.yml"):
    """Return (native document, report rows) without checking the document against the native parser."""
    importer = _Import(raw, filename)
    document = importer.run()
    return document, importer.report.rows()


def convert(raw, filename="workflow.yml", *, partial=False, source=""):
    """Return the native YAML and a report. The YAML is None if it would be incomplete, unless partial is set."""
    from .editor_store import dump_document
    document, report = translate(raw, filename)
    complete = not any(row["required"] for row in report)
    header = f"# Imported from .github/workflows/{filename}{source} by kazeni ci import. Read the report before use.\n"
    if not complete:
        header += "# Incomplete: steps that could not be translated fail on purpose.\n"
    text = header + dump_document(document)
    try:
        workflow.parse(text.encode("utf-8"))
    except ValueError as exc:
        raise ValueError(f"The translated workflow is not valid, so nothing was imported: {exc}") from exc
    return {"complete": complete, "partial": partial and not complete,
            "summary": {status: sum(row["status"] == status for row in report) for status in (T, D, U)},
            "report": report, "yaml": text if complete or partial else None}


def import_committed(repo, filename, ref="HEAD", *, partial=False):
    """Translate .github/workflows/FILENAME at a commit. Nothing is written."""
    from .ci import revision, workflow_blob
    commit = revision(repo, ref)
    raw = workflow_blob(repo, commit, ".github/workflows", filename)
    return {"commit": commit, "filename": filename,
            **convert(raw, filename, partial=partial, source=f" at {commit}")}


def describe(result):
    """Return the report as text for a terminal or a window."""
    names = {T: "translated", D: "translated with a difference", U: "not translated"}
    counts = ", ".join(f"{result['summary'][status]} {names[status]}" for status in (T, D, U))
    lines = [f"{result['filename']} at {result['commit'][:12]}: {counts}."]
    blocking = [row for row in result["report"] if row["required"]]
    sections = (("Not translated and needed for a correct result", blocking),
                ("Not translated, but not needed for the result",
                 [row for row in result["report"] if row["status"] == U and not row["required"]]),
                ("Translated with a difference", [row for row in result["report"] if row["status"] == D]),
                ("Translated", [row for row in result["report"] if row["status"] == T]))
    for title, rows in sections:
        if rows:
            lines += ["", title]
        for row in rows:
            lines.append(f"  line {row['line']:<4} {row['path']}")
            lines += [f"            {note}" for note in row["notes"]]
    if blocking:
        lines += ["", "The affected steps and jobs fail with an explanation." if result["yaml"] else
                  "Nothing was imported. A partial import replaces the affected steps and jobs with ones that fail."]
    return "\n".join(lines)


def save(repo, name, text):
    """Write a new file in .kazeni/workflows/ of a checkout. Existing files are never replaced."""
    from pathlib import Path
    from .editor_store import Conflict, WorkflowStore
    if not (Path(repo) / ".git").exists():
        raise ValueError("Saving needs the top directory of a Git checkout")
    store = WorkflowStore(repo)
    store.check_name(name)
    try:
        store.save(name, text, None)
    except Conflict as exc:
        raise ValueError(f".kazeni/workflows/{name} already exists. Choose another name.") from exc
    return f".kazeni/workflows/{name}"


def table():
    """Return the compatibility table that docs/actions-compatibility.md contains."""
    lines, group = [], None
    for section, feature, statuses, native, difference in FEATURES.values():
        if section != group:
            lines += ["", f"### {section}", "", "| GitHub Actions | Status | Kazeni | Difference or reason |",
                      "| --- | --- | --- | --- |"]
            group = section
        status = LABELS[statuses[0]] + "".join(
            (" or " if one == statuses[-1] else ", ") + LABELS[one].lower() for one in statuses[1:])
        lines.append("| " + " | ".join(cell.replace("|", "\\|") for cell in (feature, status, native, difference)) + " |")
    return "\n".join(lines[1:]) + "\n"


if __name__ == "__main__":
    print(table(), end="")
