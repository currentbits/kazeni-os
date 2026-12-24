# Contributing to Kazeni OS

Thank you for helping. Reports from real computers are the most useful contribution at the moment, because nearly all tests so far ran in virtual machines. You do not need to write code for that. Open an issue and choose **Hardware report**.

Everyone who takes part follows the [code of conduct](CODE_OF_CONDUCT.md). Report security problems [in private](SECURITY.md) and not in an issue.

## Before you start

For a small fix, send a pull request. For a new feature or a larger change, open an issue first. The [roadmap](docs/roadmap.md) says what is planned, and it saves you from writing something that does not fit.

## Set up

Follow the first step of the [README](README.md#check-your-computer). Then:

```sh
make mission-setup
```

This creates a Python environment in `out/mission-venv` with the versions of PySide6 and PyYAML that the project uses. You do not need an ISO, KVM or a graphical session for the tests below.

## Test

Run the tests for the part that you change. Each file in `tests/` is one module:

```sh
PYTHONPATH=tests QT_QPA_PLATFORM=offscreen out/mission-venv/bin/python -m unittest tests.test_doctor
```

Run everything before you send the change:

```sh
make mission-test
```

`make test` does the same with your system's Python. Tests skip themselves when an optional program such as Node.js, `jq`, `age` or PySide6 is missing, so read how many were skipped.

If you change something that runs in a virtual machine, try it there too. `make boot-test` checks the desktop, `make task-test` an agent session and `make ci-live-test` a CI run. They need KVM and an ISO built from your change. Say in the pull request what you ran and what you could not run.

## Style

- **Python.** Version 3.11 or later, compact, and only the standard library. PyYAML is allowed for workflows and PySide6 for windows. Ask before you add another dependency.
- **Comments** explain why and not what.
- **Messages** say what went wrong and what the user can do.
- **Tests** come with every change in behaviour, and with every fixed bug.
- **Documentation.** Short sentences in plain English. Change the page that describes the feature in the same pull request. Do not write that something works unless somebody tried it, and say where it was tried. `python3 scripts/check-links.py` checks the links.
- **Name.** Write "Kazeni OS" for the product.

Do not add files from Windows, other projects' logos or screenshots, or keys. `make test` and `python3 scripts/release-check.py` look for some of these.

## Send a change

1. Make a branch and keep one subject per pull request.
2. Sign off each commit with `git commit -s`. See below for what this means.
3. Describe the problem, your solution and your tests.

A maintainer reads every change before it is merged. This is a small project, so it can take a while.

## Licence and sign-off

Your contribution is licensed under [GPL-3.0-or-later](LICENSE), like the rest of Kazeni OS. You keep your copyright. There is no separate agreement to sign.

The line `Signed-off-by: Your Name <you@example.com>` at the end of a commit message says that you agree to the [Developer Certificate of Origin 1.1](https://developercertificate.org/) for that commit. In short: you wrote the change or have the right to submit it under this licence, and you know that the contribution and your sign-off are public. `git commit -s` adds the line from your Git settings.

## Work made with AI

You may use AI tools. Much of Kazeni OS was written with them. The rules are the same as for other work, and you are responsible for the result:

- Read and understand the whole change, and test it yourself.
- Make sure that you may submit it under the project's licence. Your sign-off covers it.
- Say in the pull request which parts were made with AI and which tool you used.
- Answer review questions yourself. Do not let a tool open issues or pull requests that nobody has read.
