# Package source

[Documentation](README.md) · [Updates and recovery](recovery.md) · [Release key](release-key.md) · [Build the image](live.md#build) · [Licensing](licensing.md)

Kazeni's own code is installed as pacman packages. A **package source** is a signed directory with those packages and one signed **release**. The release names the newest version of Kazeni and the [day of Arch Linux](#the-tested-set) that it was tested with. An installed system with a source moves both together, in one step.

**There is no public package source yet.** By default an installed system has none. The updater, Settings and the Store then say that Kazeni itself is not updated, and the packages of Arch follow its current mirrors. You can build a source from this code and add it to your own computers.

## The packages

The [main recipe](../packaging/PKGBUILD) builds the tools, desktop and live session. A [separate recipe](../packaging/portal/PKGBUILD) builds the screen sharing backend.

| Package | Contents | Installed system | In the source |
| --- | --- | --- | --- |
| `kazeni` | Command-line tools, Mission Control, the updater, migrations and the identity of the system | Yes | Yes |
| `kazeni-desktop` | Shell, settings, Store, session and the defaults for new accounts | Yes | Yes |
| `kazeni-portal-hyprland` | Hyprland portal with fixes for sharing a single window | Yes | Yes |
| `kazeni-live` | Live session, installer and the programs inside an agent's guest | No. The installer removes it | No |

The installed desktop uses the portal registration from Arch. A systemd user service override runs the Kazeni build of the backend on installed desktops. Screen sharing stays disabled in the live session and in agent guests. If an Arch mirror update changes a shared library in a way that breaks the Kazeni backend, sharing will be unavailable until the backend is rebuilt. The service does not switch back to the Arch binary.

On an installed system every file of Kazeni belongs to a package, with these exceptions:

- settings that the installer or the updater writes for this computer: `/etc/kazeni-installed`, `/etc/greetd/config.toml`, `/etc/pacman.d/kazeni.conf`, `/etc/mkinitcpio.conf.d/kazeni.conf`, `/etc/sudoers.d/kazeni-admin` and `/var/lib/kazeni`
- `/etc/kazeni-firewall/settings.json`, the local firewall settings
- `/etc/fonts/conf.d/64-kazeni-cjk.conf`, a link that fontconfig creates once
- `/opt/kazeni/out/guest.iso`, the [image for virtual machines](#the-image-for-virtual-machines)

The installer copies `/etc/greetd/config.toml` from `/usr/share/kazeni/session/greetd.toml` once. A later change of the packaged file does not reach an installed system by itself. It needs a [migration](#migrations).

The image and the source also contain [Quickshell](#quickshell-and-qt). No other package may take the place of one from Arch or of one that you installed. The updater refuses a source with a package of another name, and one with a package of Kazeni that says that it replaces, provides or conflicts with something outside Kazeni.

## The tested set

Arch Linux changes every day. A new version of Hyprland or Qt can break the desktop. A release of Kazeni therefore names one day of the public [Arch Linux Archive](https://wiki.archlinux.org/title/Arch_Linux_Archive). The day is in [packaging/arch-date](../packaging/arch-date). The image and the packages of Kazeni are built from the packages of that day.

| | With a source | Without a source |
| --- | --- | --- |
| Packages from Arch | Those of the day that the release names | The newest ones of the mirrors |
| Security fixes from Arch | With the next release. An urgent fix is a release with a later day | At once, with each update |
| `sudo pacman -Syu` and the Store | Stay inside the tested set | Use the mirrors |
| Kazeni itself | Updated | Not updated |

**The tested packages are often some weeks old.** Whoever runs a source has to watch for security problems in Arch and publish a release when one matters. A release can say that it is urgent, and computers then show that.

- **From the mirrors to a source.** The computer may have packages that are newer than the tested ones. Arch does not support a mixture, so the first update from a source also goes back to the tested versions. Your home folder is not changed. A program can refuse settings that its newer version has written.
- A package that Arch added after the tested day cannot go back. The updater names it and changes nothing until you remove the package or wait for a later release.
- **From a source to the mirrors.** `sudo kazeni-update source remove` puts your own mirror list back. Run `sudo kazeni-update` after it, because the lists and the packages must fit.
- While a source is set, `/etc/pacman.d/mirrorlist` holds only the archive. Your own list is kept in `/var/lib/kazeni/mirrorlist`.
- Other repositories in `/etc/pacman.conf` are not part of the tested set. The updater names them. The release covers `multilib` too, if you use it.

### Quickshell and Qt

**Quickshell** draws the desktop. It uses private parts of Qt, and it warns that another Qt than its own is likely to cause crashes. The build of Arch can be older than the Qt beside it. Kazeni therefore builds the same version of Quickshell again. Its package number names the Qt: `0.3.2-1.612011` was made for Qt 6.12.1.

- **With a source**, each release brings a Quickshell for the Qt of its day, so the two always fit.
- **Without a source**, a computer gets the newest Qt of Arch and keeps the Quickshell of its image until Arch publishes a newer build.
- If an update brings another Qt series, such as 6.13 after 6.12, and no Quickshell was made for it, the updater stops before anything changes and says so. This normally solves itself in a day or two. There is no option to go on anyway. `sudo pacman -Syu` is still possible, but at your own risk, because the desktop may not start afterwards. Run `sudo kazeni-update --checkpoint-only` before it.
- After a small step of Qt, such as 6.12.2 after 6.12.1, the updater says so and goes on. Arch combines them in the same way. Stopping here could hold back security updates for weeks.

## Build a source

You need Docker or Podman, GnuPG and a signing key of your own:

```sh
gpg --quick-generate-key "Kazeni trial (TEST ONLY)" ed25519 sign 30d
scripts/build-repository --test --key "Kazeni trial (TEST ONLY)" ~/kazeni-packages
```

The first run compiles Quickshell, which took 11 minutes on a busy computer. Later runs with the same Qt use that package again and take about a minute. They do so only if your key has signed it and the signature still counts. Otherwise Quickshell is built again. The program prints the key's **fingerprint**. Write it down.

The last value of the first command is the lifetime of the key. After it, your computers refuse new releases until you [renew the key](release-key.md#renew-the-signing-key). For a source that others use, follow [the release key](release-key.md) instead.

| File | Contents |
| --- | --- |
| `release.json` | The newest release: a signed statement, its signature and the public key. **The only file that computers look at first** |
| `kazeni.asc` | The public key |
| `0.53.1-1/` | One directory for each version, which never changes: the packages, the package list, a signature for each file and the source code |

The signed statement holds the version, the time of publication, the day of Arch, whether the release is urgent, and the SHA-256 of the package lists of Kazeni and Arch.

- The packages and the source code archive are made from the **last commit**. The program refuses to start with uncommitted changes. The archive has no Git history, and the [release check](licensing.md#check-a-release) looks for Windows files and private keys in it.
- The packages are built in a container. The container never sees the private key. The files are signed afterwards, by GnuPG on your computer.
- Name the key so that exactly one secret key matches. The fingerprint is the safest name. The secret main key can be missing.
- Raise `pkgver` or `pkgrel` in the PKGBUILD for each new build. The program refuses a version that is not newer, or an earlier day of Arch.
- To move to a later day, change `packaging/arch-date`, build and test an image, and then build the source.
- `--urgent` marks the release as urgent.
- A key with `TEST ONLY` in its name needs `--test`. Never give such a source to others.
- Use the same directory again for the next version. Computers that are in the middle of a download still need the files of the version before.

### Stage a release locally

The builder now signs an inventory of file hashes in the release statement. It includes the package indexes, four packages, the Kazeni source tree and the sources for Quickshell, the Hyprland portal and its protocols. The Kazeni tree includes the portal patch. Older clients can still read the statement.

Use a private build directory and a separate staging directory. Get the main fingerprint from the key owner through an independent channel. This example uses a disposable key whose name contains `TEST ONLY`.

```sh
python3 scripts/stage_repository.py --test --fingerprint "$MAIN" ~/kazeni-packages ~/kazeni-staging
```

The command runs locally. It copies only the expected files, verifies their signatures and hashes on the copies, and replaces `release.json` last. If a file is missing or damaged, clients can still read the previous release. An interrupted attempt can reuse a version directory only when all its files match. Old directories remain available for downloads already in progress. Keep the staging directory private and writable only by its operator.

The staging check requires a new version, a later publication time, the same or a later Arch day, and a release published within the last 45 days. Rebuild older releases that lack the inventory. Omit `--test` for a real signing key. Staging neither uploads files nor enables updates on installed systems. Keep test builds off the public server.

For an encrypted upgrade rehearsal, use the [installation trial prerequisites](install.md#rehearse-on-a-disposable-disk). Supply an older ISO and two separate build directories with the same test main key. The first update must include the preview below. Sign the second with a replacement signing key after revoking the first. The trial uses a loopback server and contacts the Arch archive for the tested packages.

```sh
python3 scripts/staged-update-test.py IMAGE.iso FIRST SECOND --fingerprint "$MAIN" --output out/staged-trial
```

### Serve it

Any static web server can serve the directory. Upload the new version's directory first and `release.json` last. Until then, computers see the release before. If a file is missing or does not fit the release, the updater says so, changes nothing and asks you to try again later.

A [small server](../packaging/source-server/Dockerfile) with fitting settings is included. It keeps no access log, and needs a proxy in front of it for HTTPS:

```sh
docker build -t kazeni-packages packaging/source-server
docker run --rm -p 127.0.0.1:8080:8080 -v ~/kazeni-packages:/srv:ro kazeni-packages
```

## Add the source to an installed computer

Copy the directory to a USB stick or a shared folder, or serve it with any web server. Then run one of these:

```sh
sudo kazeni-update source add /run/media/you/stick/kazeni-packages
sudo kazeni-update source add https://packages.example.org/kazeni
```

The address must start with `https://`. Plain `http://` works only for `localhost` and for private addresses, such as `http://192.168.1.20:8000/kazeni-packages`. The updater does not follow a redirect to another address.

The updater shows the fingerprint of the key and asks you to **type the fingerprint that was printed where you built the source**. Copying it from the same screen proves nothing. In a script, give it with `--fingerprint`. This only records the source. Then run `sudo kazeni-update`, or choose **Install updates** in Settings or the Store.

**Signed update preview.** Review the installed and proposed Kazeni versions, the tested Arch day and the package changes. Downgrades have their own list with both versions. Answer **n** to stop before creating a checkpoint, switching active package lists or installing packages. The updater may already have downloaded files and learned of a key revocation. If the installed packages change during the preview, start again to review the new plan. The first upgrade from 0.58 still uses that version's existing confirmation.

> [!WARNING]
> Pacman trusts a key for every repository, not only for the one of Kazeni. Whoever holds this key can install anything as an administrator.

- The release of a directory is checked and copied at once, so you can take the USB stick away. For the next version, add the directory again. The key is known then, so no question follows.
- `kazeni-update status` shows the versions, the source, its key and when this release was published.
- `sudo kazeni-update source remove` forgets the source and the copies of its packages, takes its key away from pacman, and [follows the mirrors](#the-tested-set) again. If pacman does not let the key go, the updater says so and ends with an error, although everything else is done. It also works if the settings of the source are damaged. If it was interrupted after its first step, the next `sudo kazeni-update` or `source add` says so and finishes it. The key is not trusted again by itself, because you may be removing it for a good reason. To use the same source again, add it with its fingerprint.
- A source cannot be added or removed while [an update is unfinished](recovery.md#if-an-update-is-interrupted). Finish that first.
- One source can be set at a time. Adding another one replaces it and forgets the old key.

**From 0.51:** that updater does not know releases yet. Give it the address of one version's directory, such as `https://packages.example.org/kazeni/0.54.0-1`, and run `sudo kazeni-update`. Restart, and run it again. The restart matters if the first run brought a new kernel. The second run is the one of the new updater. It uses the releases of the same source by itself, and moves the computer to the tested set. If you had added a directory, add it once more after the update.

### What stays on the computer

**Only the updater asks the source. Pacman never does.** The updater copies the packages of a release to a folder below `/var/lib/kazeni/repo`, checks the copies, and lets pacman install Kazeni from there. So a server cannot change a release that your computer uses, and the Store and `sudo pacman -Syu` do not depend on it.

- The package list in that folder is signed by the key that pacman made on your computer. So it stays valid when the key of the source ends or is revoked. If somebody [makes the keyring of pacman again](recovery.md#after-the-keyring-of-pacman-was-made-again), answer **n** when pacman asks to import a key, and run `sudo kazeni-update` once.
- An update needs 2 GiB of free space besides the packages. When it has finished, the updater removes the folder of the release before. A [recovery entry](recovery.md) has its own copy, because it is a copy of the whole system.
- `/etc/pacman.d/kazeni.conf` tells pacman where the folder is. The updater writes this file and includes it in `/etc/pacman.conf` before the repositories of Arch.
- `/var/lib/kazeni/keys` has the public key of each source that you ever added. The one of a removed source ends in `.removed`, and pacman does not use it. It is kept because it can tell that a signing key was revoked.

## The notice

An installed system with a source looks for a new release once a day, at a random time within an hour. If there is one, the desktop shows a notification once and a small arrow in the bar. Both lead to **Updates and recovery** in System settings, which shows the version, the day of Arch, whether the release is urgent and when the computer last checked. **Nothing is ever installed by itself.**

The same page tells you

- that the source has news about its key. Install updates once then, also if no new version is ready,
- from two weeks before it, that the key ends, and what you can do if no new release comes. The desktop also shows a notification about this once,
- that the newest release is older than 45 days, so that fixes from Arch are missing.

A failed check does not disturb you. You see it on that page and in `kazeni-update status`. To look at once, choose **Check now** there, or run:

```sh
kazeni-update check
```

It needs no administrator rights and does not change the system. The switch **Check for updates every day** on the same page turns the daily check off, together with its notifications and the arrow in the bar. It is `updates.check` in the [settings file](settings.md#the-settings-file). The check never runs in the live image or in agents' virtual machines.

**What the server can see:** the check is an ordinary request for `release.json`. It contains the name `kazeni-update` as the user agent, and nothing about your computer, its version or you. As with every request, the server sees your internet address and the time. An update also asks for the package list and the packages of the new release, so the server sees when you update. The packages of Arch come from `archive.archlinux.org`, which sees which ones you download.

## What is checked

| Problem | Result |
| --- | --- |
| The release is not signed, was changed, or is signed by another key | Refused before anything changes |
| The signing key was revoked or has ended | Refused before anything changes |
| The source shows another main key than the one you confirmed | Refused before anything changes |
| The release was published earlier than one that this computer already used | Refused before anything changes |
| The release has an older version of Kazeni, or an earlier day of Arch | Refused before anything changes |
| A package list is not exactly the one that the release names, also a list of Arch | Refused before anything changes |
| `kazeni` or `kazeni-desktop` is missing, or their versions differ | Refused before anything changes |
| A package has a name outside Kazeni, other than `quickshell` | Refused before anything changes |
| A package replaces, provides or conflicts with something outside Kazeni, or belongs to a group | Refused before anything changes |
| A package is missing, was changed, or is not signed by a key of the source | Refused before anything changes |
| The release is dated in the future, or names a later day of Arch than its own date | Refused before anything changes |
| The signing key is younger than the clock of this computer | Refused before anything changes. The updater names the clock |
| The source answers with a redirect, very slowly or without end | Refused before anything changes |
| `IgnorePkg` in `/etc/pacman.conf` holds back Kazeni | Refused before anything changes. Other packages that it holds back are named, and stay as they are |
| `/etc/pacman.conf` names its own server for a repository of the release | Refused before anything changes |
| A package of Arch is missing, is not signed by a trusted key, or was changed | Pacman refuses the whole update. The checkpoint exists by then, but no package was changed, and the updater puts the package lists and servers back |
| The date of the last release on this computer is damaged | A note. The release is checked in every other way |

**With a source, updates of Arch wait for a good release.** Both were tested together, so the updater never installs one without the other. To update Arch alone, for example if a source stays away, run `sudo kazeni-update source remove`.

If a package of Arch is signed by an unknown key, pacman asks whether to import that key. Answer **n**. The name in that question comes from the package itself and can say anything. An imported key is still not trusted, so the file stays refused either way.

What remains:

- **A source can hold back updates.** If a server keeps serving an old release, the computer cannot know that a newer one exists. `kazeni-update status` shows when yours was published, and says so when the newest one that it knows is older than 45 days. After the end date of the signing key, the updater refuses the old release and says why.
- **A key can end before a new release comes.** Then there are no updates, also none from Arch. The Store and the installed packages keep working. `sudo kazeni-update` takes a later date as soon as the source has one. To follow Arch itself in the meantime, run `sudo kazeni-update source remove`.
- **A stolen signing key can do much**, and a source can hold back its revocation. See [what a thief can do](release-key.md#what-a-thief-can-do).
- **Going back is possible by hand.** An administrator can still install an older package with `pacman -U`. The updater never does. To go back, use a [recovery entry](recovery.md#boot-the-previous-system).
- **The lists of Arch are not signed.** With a source, the signed release has their checksums. Without one, this is the same as on every Arch system. The packages are signed in both cases.
- Removing a source also forgets which release this computer used last. It does not forget which keys were revoked.

## Build an image that has a source

Before you build an image, fill in [packaging/source.conf](../packaging/source.conf): the address, the fingerprint, and the public key from `kazeni.asc` at the end of the file. Commit the change, because the image is built from the last commit. The build stops if the key and the fingerprint do not match. Computers installed from this image trust that key from the start, and use the packages of the image's day until their first update. Never put a private key there.

The build refuses a key with `TEST ONLY` in its name, and so does the [release check](licensing.md#check-a-release). For an image that only a trial uses, run `scripts/build-iso --test` and `scripts/release-check.py --allow-test-key`.

## Migrations

A package update replaces files of the system. A **migration** changes something else, such as a setting in a home directory. Versions 0.51 to 0.54 need none. The [rules for writing one](../packaging/migrations/README.md) are beside them.

- Migrations for the system run as root, right after the packages are installed. Migrations for a user run without root at that user's next sign-in, before the desktop appears.
- They run once and in the order of their numbers. The record is in `/var/lib/kazeni/migrations.json` and `~/.local/state/kazeni/migrations.json`.
- One that was interrupted or failed runs again at the next start, sign-in or update. The ones after it wait.
- A failure does not prevent the sign-in. The desktop shows a notification with the reason, which stays under the bell in the bar. Settings also shows a failure of the system. `journalctl --user -u kazeni-migrate` has the details.

## The image for virtual machines

Agents and CI jobs run in virtual machines that start from `/opt/kazeni/out/guest.iso`. The installer copies it from the installation medium. **A package update does not change this image.** It is several gigabytes, so it is not a package.

The programs inside the image and the ones on your computer talk to each other. Their **guest protocol number** says which ones fit together. The number is in the header of each ISO, and Kazeni reads it before it starts a machine. An older image with an accepted number keeps working. If the number does not fit, Kazeni starts no machine and says that a new image is needed. `kazeni-update status`, Settings and the Store say so too.

To replace the image, [build an ISO](live.md#build) and keep its `SHA256SUMS`, `SHA256SUMS.sig` and `build-key.asc` beside it:

```sh
sudo kazeni-update guest-image out/kazeni-0.59.0-x86_64.iso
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

The first command needs Docker or Podman and takes a few minutes. It runs the real updater, the Store helper and pacman with small pretend packages. It goes through the [states of an update](recovery.md#if-an-update-is-interrupted): it presses Ctrl+C, closes the terminal, sends the signal of a shutdown, and kills pacman in the middle of an update and of a repair. It lets steps fail, damages boot images, uses a second kernel, takes the lock away and pretends to be a recovery system. It does some of this with a package source too, also while packages go back to older versions, and it updates a computer from 0.51. Each time it checks the message and the resulting system. `scripts/update-container-test.py NAME` runs only that trial.

The second command needs an ISO that is some days older than today, Docker or Podman, KVM, the internet and about 8 GB of free disk space. It installs the ISO in a disposable machine, replaces the image for virtual machines there, and builds two pretend next versions with keys made for the run. The first one names a later day of Arch than the image. The trial then

1. looks for the notice, the arrow in the bar and the Updates page,
2. offers sources that each have one thing wrong and shows that the system stays as it was. Unit tests cover the rest of [the table above](#what-is-checked),
3. updates Arch and Kazeni together, signs in, installs an app from the tested set and repairs a migration that fails on purpose,
4. meets a server that mixes two releases, an unfinished upload, a new signing key and a revoked one, and updates again,
5. boots the recovery entry from before the update,
6. interrupts the removal of the source at three places, finishes it, moves to the newest packages of Arch, adds the source again and goes back to the tested set,
7. moves the clock of the machine to the end of the signing key and past it, uses the Store there, and renews the key without a new release.

Two parts use their own copies of the installed disk:

- **kernel** installs an older kernel from the archive of Arch. It interrupts the next update while the boot image is made and repairs it. It boots the recovery entry with the older kernel, where the Store and the updater must change nothing, and then starts the repaired system.
- **restore** updates a system with an older kernel, destroys it and boots the recovery entry. It follows the written steps to [make a recovery system the main one](recovery.md#make-a-recovery-system-the-main-one), starts and updates that system, and removes the old one.

It ends with `PASS` or with the first step that failed. The screens are in `out/update-*/`. To do it in parts, keep the machine with `--work DIRECTORY`. The next run goes on after the last part that passed. `--only PART` runs one part and those that it needs. Finish it within two weeks, because the signing key of the second release ends after 16 days.

All parts passed in QEMU on 27 December 2026 with the [0.54.0 image](image-history.md). We used two test releases and the Arch packages of 17 December. We resumed at the kernel trial after the updater refused a command that the trial ran without administrator rights.

We updated installed systems from 0.52.0 and 0.53.0 to 0.54.0 with a signed test source in QEMU. After a restart, the keyboard repeat rate and the choice to turn off automatic checks were still in place. The firewall stayed off and a notice explained how to turn it on. The print service waited for a job. Another update check found nothing pending.

The [0.53.0 image](image-history.md) also passed the full trial on 27 December 2026. An installed 0.51.0 system was updated to 0.53.0 on the same day, by the steps under [Add the source to an installed computer](#add-the-source-to-an-installed-computer). Nothing of this has been tried on a physical computer, and no real power cut was tried. The parts end programs or start the machine again. The trial stopped twice before that. In the first run an update did not finish within seven minutes, probably because of a slow download. In the second run the check did not know a font link that Arch's fontconfig makes. Both limits were in the trial. The parts that had passed in the second run were not repeated.

## Before you publish a source for others

This has not been done for Kazeni. These are the open points:

- **Make the key** as described in [the release key](release-key.md), and publish its fingerprint in a place that people already trust.
- **Watch Arch for security problems.** Computers with a source get fixes from Arch only through you. The plan is a daily job that compares the security notices of Arch with the current release and warns the owner, who approves each urgent release. It is not built yet.
- **Update the image for virtual machines.** It is not part of the source yet. The plan is that a signed release names the matching image and the updater offers to download it.
- **Decide where the packages of Arch come from.** All computers with a source download them from the public archive of Arch. Find out whether that is welcome for many users, or serve these packages too.
