# Kazeni OS

Kazeni OS is a desktop operating system based on Arch Linux and Hyprland. It has its own shell with a launcher, a window overview and three themes, an app store, system settings, an encrypted installer, and checkpoints to go back to after a bad update.

It is also made for working with AI agents. Agents run on this desktop, and they can use disposable virtual machines for their work. Each machine has its own desktop, a copy of one Git commit and no network. You watch it, take over when you want, and review a patch before anything from it reaches your project.

It is for developers who want the code that agents write to run away from their own files, and who want tests to run on their own hardware.

The limits hold for the virtual machine. The built-in coding agent can only work through it. An agent that you connect yourself, such as a coding tool you already use, keeps the access that it has on your system.

You do not have to install it. The tools also run from this repository on another Linux system.

![The Kazeni OS live desktop with a terminal, a file manager and the list of agent commands](docs/images/desktop-agent-commands.webp)

## Status

**Version [0.62.0](docs/roadmap.md#062--coding-when-this-computer-is-busy) is available as a source code preview.** In Mission Control, [set up the compute pool](docs/compute-pool.md#set-up-the-pool-in-mission-control) and choose **Review pool placement** on a coding assignment. You can check why a task is waiting, where it ran and when its worker last replied.

The experimental [compute pool](docs/compute-pool.md) is off by default. Review the project, commit and model destinations before enabling submissions. We [tested two peers on one host](docs/image-history.md#0620-development-image-2-january-2027). A T3 Code trial on two separate machines remains open.

Start in [Agents](docs/mission.md#agents-panel) to connect a client, manage [local models](docs/local-models.md) or inspect [usage](docs/usage.md). Open the [project console](docs/agent-console.md) with **Super+Shift+A**.

Expect rough edges and changes that break things. Do not use it as your only computer.

| | What to expect |
| --- | --- |
| **Works in our trials** | The live desktop, the encrypted installer, updates of Arch and Kazeni with checkpoints, virtual machines for agents with patch review, teams of agents, [Mission Control](docs/mission.md), Remote Studio in a browser, Linux and Windows CI, and the command line, [HTTP](docs/studio-api.md) and [MCP](docs/coding.md) interfaces |
| **Tried only in virtual machines** | All of the above. The desktop and installer have not been tested on physical computers. Graphics cards, Wi-Fi, Bluetooth, sound and laptop sleep [still need tests](docs/hardware.md) |
| **Tried only with stand-ins** | Most agent trials used a scripted model, and most remote trials used several identities on one computer |
| **Not there** | An ISO to download, signed releases, a public source for Kazeni updates, ARM, Secure Boot, dual boot and macOS workers. Nobody outside the project has audited the isolation |

The [roadmap](docs/roadmap.md) lists what is open, and the [isolation review](docs/isolation-review.md) says what was checked.

## What it looks like

| Setup after the first sign-in | An objective in the browser |
| --- | --- |
| ![Setup window with three themes and Kitsu, the desktop fox](docs/images/desktop-first-setup.webp) | ![A finished objective with its team, a failed check, an automatic repair and a passing check](docs/images/browser-objective.webp) |

These pictures come from automated trials of version 0.49. The browser trial used a scripted model.

## Requirements

- Linux on an x86-64 processor with virtualization (KVM).
- 16 GB of memory. A virtual machine for an agent or a Linux CI job uses 3 GiB, and one starts only when 4 to 5 GiB is free. A smaller computer may do for one at a time, but nobody has tried that yet.
- 20 GB of free disk space. A build used 9 GB for a while, the finished image has 2.1 GB, and a Linux CI job starts only when 17 GiB is free.
- Python 3.11 or later with PyYAML, Git, Make, QEMU 7.1 or later with OVMF, and Docker for the build.

You do not need to install these by hand first. The check below names what is missing and prints the command for Arch, Debian, Ubuntu and Fedora.

## Get started

You need Git and Python for the first step. Use a computer that you trust, and a normal user account.

### Check your computer

Copy the address of this repository from its page, then:

```sh
git clone ADDRESS kazeni
cd kazeni
python3 -m kazeni doctor
```

The check changes nothing and uses no network. It says what this computer can do, and what to install or change. Run it again until it says that the main path works. It does not need Mission Control or Windows for that.

### Build and start the desktop

```sh
make iso
make boot-test
make live
```

- `make iso` builds the image from the last commit into `out/`. That took 9 minutes on our computer with 10 CPU threads. To try changes that are not committed, run `scripts/build-iso --changed`. It downloads Arch packages and runs a **privileged Docker container**, because the build mounts file systems. Read [scripts/build-iso](scripts/build-iso) first if you want to know what it does.
- `make boot-test` starts the image without a window, uses the desktop and saves pictures in `out/boot-*/`. That took one minute on the same computer.
- `make live` opens the desktop in a window. Press **Super+Space** to search and **Super+Return** for a terminal. Close the window to end it. Nothing is written to your disks.

[More about the live image](docs/live.md)

### Run a first agent

This needs no AI model. A small program in a fresh virtual machine reads the last commit of this repository, writes a report and sends back a patch:

```sh
python3 -m kazeni run
```

It prints its progress as lines of JSON and took about half a minute here. The last line names a directory with `report.patch` and `desktop.png`. Your files are not changed. Then give a real task to a model in [Mission Control](docs/mission.md):

```sh
make mission-setup
make mission
```

Choose **Set up an agent** and follow the [first agent guide](docs/first-agent.md). You can use a local model server, OpenAI or Anthropic with your own key, or a small model on the processor. To use the agent that you already have, [connect it over MCP](docs/coding.md).

### Run CI

```sh
python3 -m kazeni ci run
```

This runs [verify.yml](.kazeni/workflows/verify.yml) for the last commit, each job in its own virtual machine without a network. It took about a minute here. Copy the `id` that it prints to read the logs with `python3 -m kazeni ci logs ID`. The [CI guide](docs/ci.md) shows how to write a workflow for your own project. You can also [import a GitHub Actions workflow](docs/actions-compatibility.md). Windows jobs need an image that you [build from your own Windows files](docs/windows.md).

### Install it

The [installer](docs/install.md) erases a whole disk. Try it in a virtual machine first.

## Read more

- [Documentation](docs/README.md), grouped for users, operators and developers
- [Changelog](CHANGELOG.md) and [roadmap](docs/roadmap.md)
- [Contributing](CONTRIBUTING.md), [security policy](SECURITY.md) and [code of conduct](CODE_OF_CONDUCT.md)
- [Design studies](design/README.md) with an [offline prototype](design/Kazeni.html) that uses sample data

## Licence

Copyright © 2026 Grumpy Heron Studio.

Kazeni's own code and documentation are free software. You may redistribute and change them under the terms of the [GNU General Public License](LICENSE) as published by the Free Software Foundation, either version 3 or, at your option, any later version. Kazeni comes without any warranty.

The Manrope font is under the [SIL Open Font License](design/assets/Manrope-OFL.txt). An image that you build also contains Arch Linux packages under their own licences. See [licensing and redistribution](docs/licensing.md).

Kazeni OS is an independent project. It is not affiliated with or endorsed by Arch Linux, Microsoft or any other project named here. It has no connection to the Kazeni data service at kazeni.eu.
