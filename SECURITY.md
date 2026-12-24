# Security policy

Kazeni OS is a development preview. It has not had an outside security audit. Read the [isolation review](docs/isolation-review.md) before you rely on it to contain code that you do not trust.

## Supported versions

Only the newest version on the main branch gets security fixes. Older versions and images do not. Kazeni OS publishes no ISO, so you get a fix when you update the source and build again. An installed system gets Arch Linux updates through [its own updater](docs/recovery.md), but new Kazeni code needs a new build.

## Report a problem in private

Use GitHub's private vulnerability reporting: open the **Security** tab of this repository and choose **Report a vulnerability**. Only the maintainers can see the report. GitHub [describes the steps](https://docs.github.com/en/code-security/security-advisories/guidance-on-reporting-and-writing-information-about-vulnerabilities/privately-reporting-a-security-vulnerability).

Do not describe the problem in a public issue. If the button is missing, ask for a private way to report through [grumpyheron.com](https://grumpyheron.com/), without details.

Tell us:

- the version or commit, and whether you used the source or an installed system
- what an attacker needs and what they can reach
- the smallest steps or program that show it
- whether anyone else knows about it

This is a small project without a fixed response time. We will tell you in the report when we have confirmed or fixed the problem. Please give us a chance to fix it before you publish it. We are glad to name you in the changelog if you like.

## What counts

- Code in a guest that reaches the host, the network, another guest or files outside its own copy of the project
- A client, browser, worker or controller that does more than its grant allows
- A repository, workflow, container image or patch that runs code on the host
- Publishing or applying a change that differs from the one that was approved
- A provider key, token or disk passphrase that ends up in a log, a guest or an export
- An unprivileged user of an installed system who gains administrator rights through Kazeni's own code

These are known limits and not reports by themselves:

- What the owner's own account can do. A program with your shell already has your rights.
- A job that reports success although it did something else. [A passing check](docs/isolation-review.md#what-a-passing-check-means) is the guest's own statement.
- A missing Secure Boot chain, and the short-lived signing key of a local build.
- Problems in Arch Linux packages, QEMU, the kernel or Hyprland. Report them to those projects. Tell us as well if Kazeni's settings make them worse.

## What not to send

Do not send real keys, passwords, recovery keys, private source code, other people's data, disk images or whole state directories. Make a small example with invented values. `python3 -m kazeni doctor --json` describes your computer without account or network names. Read it before you attach it. Test only on computers and accounts that are yours.
