# Package source

[Documentation](README.md) · [Updates and recovery](recovery.md) · [Build the image](live.md#build) · [Licensing](licensing.md)

Kazeni's own code is installed as pacman packages. A **package source** is a signed pacman repository with those packages. An installed system uses it to move to the next version of Kazeni.

**There is no public package source yet.** By default an installed system has none. The updater, Settings and the Store then say that Kazeni itself is not updated. You can build a source from this code and add it to your own computers.

## The packages

One [PKGBUILD](../packaging/PKGBUILD) makes three packages.

| Package | Contents | Installed system | In the source |
| --- | --- | --- | --- |
| `kazeni` | Command-line tools, Mission Control, the updater, migrations and the identity of the system | Yes | Yes |
| `kazeni-desktop` | Shell, settings, Store, session and the defaults for new accounts | Yes | Yes |
| `kazeni-live` | Live session, installer and the programs inside an agent's guest | No. The installer removes it | No |

The image is built from the same three packages. On an installed system every file of Kazeni belongs to a package, with these exceptions:

- settings that the installer or the updater writes for this computer: `/etc/kazeni-installed`, `/etc/greetd/config.toml`, `/etc/pacman.d/kazeni.conf`, `/etc/mkinitcpio.conf.d/kazeni.conf`, `/etc/sudoers.d/kazeni-admin` and `/var/lib/kazeni`
- `/opt/kazeni/out/guest.iso`, the [image for virtual machines](#the-image-for-virtual-machines)

The installer copies `/etc/greetd/config.toml` from `/usr/share/kazeni/session/greetd.toml` once. A later change of the packaged file does not reach an installed system by itself. It needs a [migration](#migrations).

### Quickshell and Qt

The image and the source also contain **Quickshell**, which draws the desktop. It uses private parts of Qt, and it warns that another Qt than its own is likely to cause crashes. The build of Arch can be older than the Qt beside it. Kazeni therefore builds the same version of Quickshell again. Its package number names the Qt: `0.3.2-1.612011` was made for Qt 6.12.1.

- The updater takes Kazeni's build if it is newer than the one from Arch. As soon as Arch publishes a newer build, it takes that one.
- If an update brings another Qt series, such as 6.13 after 6.12, and no Quickshell was made for it, the updater stops before anything changes and says so. This normally solves itself in a day or two. There is no option to go on anyway. `sudo pacman -Syu` is still possible, but at your own risk, because the desktop may not start afterwards. Run `sudo kazeni-update --checkpoint-only` before it.
- After a small step of Qt, such as 6.12.2 after 6.12.1, the updater says so and goes on. Arch combines them in the same way. Stopping here could hold back security updates for weeks. Build the source again to get a matching Quickshell.

## Build a source

You need Docker or Podman, GnuPG and a signing key of your own:

```sh
gpg --quick-generate-key "Kazeni packages" ed25519 sign 1y
scripts/build-repository --key "Kazeni packages" ~/kazeni-packages
```

> [!IMPORTANT]
> The last value is the lifetime of the key. When the key expires, your computers get no new versions of Kazeni until you [renew it](#renew-or-replace-a-key). Packages of Arch are still updated. Choose a short lifetime such as `30d` only for a trial, and renew the key before that day.

The first run compiles Quickshell, which takes about 12 minutes. Later runs use that package again while Arch has the same Qt, and take about a minute. They do so only if your key has signed it. Otherwise Quickshell is built again. No image is built. The directory then contains the packages, the package lists, a signature for each of them, the source code of Quickshell and the public key as `kazeni.asc`. The program prints the key's **fingerprint**. Write it down.

- The packages are built in a container. The container never sees the private key. The files are signed afterwards, by GnuPG on your computer.
- Name the key so that exactly one secret key matches. The fingerprint is the safest name.
- Raise `pkgver` or `pkgrel` in the PKGBUILD for each new build. The program refuses to replace a package of the same version, because installed computers would not notice the difference.
- Use the same directory again for the next version.

## Add the source to an installed computer

Copy the directory to a USB stick or a shared folder, or serve it with any web server. Then run one of these:

```sh
sudo kazeni-update source add /run/media/you/stick/kazeni-packages
sudo kazeni-update source add http://192.168.1.20:8000/kazeni-packages
```

The updater shows the fingerprint of the key and asks you to **type the fingerprint that was printed where you built the source**. Copying it from the same screen proves nothing. In a script, give it with `--fingerprint`. Then run `sudo kazeni-update`, or choose **Install updates** in Settings or the Store.

> [!WARNING]
> Pacman trusts a key for every repository, not only for the one of Kazeni. Whoever holds this key can install anything as an administrator.

- A directory is copied to `/var/lib/kazeni/source`. For the next version, add the directory again. The key is known then, so no question follows.
- `kazeni-update status` shows the versions, the source, its key and the date of its package list.
- `sudo kazeni-update source remove` forgets the source, its key and the copy. It removes the key first and checks that pacman does not trust it any more.
- One source can be set at a time. Adding another one replaces it and forgets the old key.

`source add` writes `/etc/pacman.d/kazeni.conf`. It is included at the end of `/etc/pacman.conf`, so a package name that Arch uses always means the package of Arch. The only exception is Quickshell, which the updater asks for by name. Pacman itself uses the source only after the updater accepted its first package list, so the Store works in between.

## Renew or replace a key

Computers trust the fingerprint of your **main key**. Everything below it can change:

- **More time.** Run `gpg --quick-set-expire FINGERPRINT 1y`.
- **A new signing key below the main key.** Run `gpg --quick-add-key FINGERPRINT ed25519 sign 1y`. Then revoke the old one if it was lost or stolen.

Build the source again, or export the key again to `kazeni.asc`. Then run `sudo kazeni-update source add` with the same source **on each computer**. The updater recognises the main key, takes over its new dates, signing keys and revocations, and asks no question.

> [!WARNING]
> In 0.51 a revocation reaches a computer only through this command. Until then the computer still accepts files signed with the revoked key. Receiving revocations without a command is planned for 0.52.

A key that was revoked is refused everywhere, also if somebody publishes its old copy again. If the main key itself is lost or stolen, remove the source and add one with a new key.

## What is checked

| Problem | Result |
| --- | --- |
| The package list is not signed, was changed, or is signed by another key | The list is refused |
| The key has expired or was revoked | The list is refused, and the message names the reason |
| The list was signed earlier than one that this computer already used | The list is refused |
| The list offers an older version of Kazeni | The list is refused |
| One of the two packages is missing, their versions differ, or there is a package that does not belong to Kazeni | The list is refused |
| The server does not answer, sends something else or needs longer than a minute for one file | The list is left out |
| A package of Kazeni is missing, is not signed by a trusted key, was changed, or does not arrive within 30 minutes | The list is left out. This is checked before the checkpoint |
| The date of the last list on this computer is damaged | A note. The list is checked in every other way |

**Updates of Arch never wait for the source of Kazeni.** If the list is refused or missing, the updater says why, installs the updates of Arch and ends with the reminder that Kazeni itself was not updated. If the list that is already on the computer lost its valid signature, the updater removes it, because pacman would otherwise refuse all work.

If a package is signed by an unknown key, pacman asks whether to import that key. Answer **n**. An imported key is still not trusted, so the package stays refused either way.

What remains:

- **A source can hold back updates.** If a server keeps serving an old list, the computer cannot know that a newer one exists. The updater shows when the list was signed. Compare that date if you expect a new version.
- **Going back is possible by hand.** An administrator can still install an older package with `pacman -U`. The updater never does. To go back, use a [recovery entry](recovery.md#boot-the-previous-system).
- **The lists of Arch are not signed.** This is the same on every Arch system. Their packages are.
- Removing a source also forgets the date of its last list.

## Build an image that has a source

Before you build an image, fill in [packaging/source.conf](../packaging/source.conf): the address, the fingerprint, and the public key from `kazeni.asc` at the end of the file. The build stops if the key and the fingerprint do not match. Computers installed from this image trust that key from the start. Never put a private key there.

## Migrations

A package update replaces files of the system. A **migration** changes something else, such as a setting in a home directory. Version 0.51 needs none. The [rules for writing one](../packaging/migrations/README.md) are beside them.

- Migrations for the system run as root, right after the packages are installed. Migrations for a user run without root at that user's next sign-in, before the desktop appears.
- They run once and in the order of their numbers. The record is in `/var/lib/kazeni/migrations.json` and `~/.local/state/kazeni/migrations.json`.
- One that was interrupted or failed runs again at the next start, sign-in or update. The ones after it wait.
- A failure does not prevent the sign-in. The desktop shows a notification with the reason, which stays under the bell in the bar. Settings also shows a failure of the system. `journalctl --user -u kazeni-migrate` has the details.

## The image for virtual machines

Agents and CI jobs run in virtual machines that start from `/opt/kazeni/out/guest.iso`. The installer copies it from the installation medium. **A package update does not change this image.** It is several gigabytes, so it is not a package.

The programs inside the image and the ones on your computer talk to each other. Their **guest protocol number** says which ones fit together. The number is in the header of each ISO, and Kazeni reads it before it starts a machine. An older image with an accepted number keeps working. If the number does not fit, Kazeni starts no machine and says that a new image is needed. `kazeni-update status`, Settings and the Store say so too.

To replace the image, [build an ISO](live.md#build) and keep its `SHA256SUMS`, `SHA256SUMS.sig` and `build-key.asc` beside it:

```sh
sudo kazeni-update guest-image out/kazeni-0.51.0-x86_64.iso
```

It checks the signature, the checksum and the protocol number, and asks for the fingerprint of the build key. That key expires a day after the build. The image stays usable, because the updater checks that it was signed before then. The old image stays in place until the new one is complete. [Suspended sessions](suspend.md) continue only with the image they started from, so finish or discard them first.

### What an older image means for security

An older image does not weaken the boundary around a virtual machine. That boundary is on your computer: QEMU, its [confinement](isolation-review.md#guest-process-confinement) and the checks of everything that the machine sends. These parts are packages, so they are updated. They already assume that the programs inside the machine are hostile.

An older image does miss fixes inside the machine, such as those for the browser and the kernel that an agent uses there. Replace it from time to time. If a fix inside the image is important, a new version of Kazeni can refuse older images by raising the lowest accepted number in [guest_image.py](../kazeni/guest_image.py).

An image from someone else is a different matter. It could report false results for a check. Use only an image that you built, or whose fingerprint you confirmed.

Raise the protocol number whenever the programs in the image and on the computer no longer understand each other. A [test](../tests/test_guest_image.py) fails when a program of the guest changes, as a reminder to decide.

## Try the whole path

```sh
make update-container-test
make update-live-test
```

The first command needs Docker or Podman and takes a few minutes. It runs the real updater, the Store helper and pacman with small pretend packages. It goes through the [states of an update](recovery.md#if-an-update-is-interrupted): it presses Ctrl+C, closes the terminal, sends the signal of a shutdown, and kills pacman in the middle of an update and of a repair. It lets steps fail, damages boot images, uses a second kernel, takes the lock away and pretends to be a recovery system. It also tries expired, renewed and revoked keys and a faulty server. Each time it checks the message and the resulting system. `scripts/update-container-test.py NAME` runs only that trial.

The second one needs an ISO, KVM and the internet, and takes about 45 minutes. It installs the ISO in a disposable machine and builds a pretend next version with keys made for the run. It has three parts:

- **version** shows that a wrong fingerprint, a wrong key, a changed list, an older version, a wrongly signed package and a changed guest image are refused. Then it updates, signs in, repairs a migration that fails on purpose, and boots the recovery entry.
- **kernel** installs an older kernel from the archive of Arch. It interrupts the next update while the boot image is made and repairs it. It boots the recovery entry with the older kernel, where the Store and the updater must change nothing, and then starts the repaired system.
- **restore** updates a system with an older kernel, destroys it and boots the recovery entry. It follows the written steps to [make a recovery system the main one](recovery.md#make-a-recovery-system-the-main-one), starts and updates that system, and removes the old one.

It ends with `PASS` or with the first step that failed. With `--disk DIRECTORY`, `scripts/update-test.py` keeps the installed disk there and uses it again. With `--part` it runs one part. The screens are in `out/update-*/`.

## Before you publish a source for others

This has not been done for Kazeni. These are the open points:

- **Keep the key offline.** Use a primary key that stays offline, with a separate signing key that expires. Keep a backup and a revocation certificate. The key must never be on a web server or in a build service.
- **Plan the change of key.** An installed computer trusts one main key. Changes below it arrive with `source add`, and a new main key needs a new source. Neither happens without a command yet.
- **Offer the source code of each version.** The packages are under the [GPL](licensing.md#licence-of-kazeni-os). Keep the matching source beside them. `build-repository` adds the source of Quickshell, but not that of Kazeni.
- **Upload the packages first and the package list last.** `build-repository` does it in this order in its directory.
