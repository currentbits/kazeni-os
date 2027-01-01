# The release key

[Documentation](README.md) · [Package source](package-source.md) · [Licensing](licensing.md)

Whoever signs a [package source](package-source.md) can install anything on the computers that use it. This page is for the person who keeps the key of a source that others use. For a trial on your own computers, the short way in [Build a source](package-source.md#build-a-source) is enough.

**The real key of Kazeni OS does not exist yet.** Every command here was tried from the top with throwaway keys on 25 December 2026, with GnuPG 2.4.9. One container without a network played the offline computer, and another one the build computer.

## Two keys

| Key | What it does | Where it is |
| --- | --- | --- |
| Main key | Only says which signing keys are valid. Computers trust its fingerprint | On storage that is never connected to the internet |
| Signing key | Signs packages and releases. It ends after some months and can be revoked | On the computer that builds the source |

Computers learn about new, renewed and revoked signing keys from the source itself. They accept such news only if the main key signed it. So a signing key can be replaced without any action by the users. The main key cannot.

You need:

- **a computer without a network.** The live image of Kazeni works: start it from a USB stick, do not connect it, and open Terminal. The keys are in memory there, so they are gone after you switch it off
- **two backup sticks**, which hold the main key and are only ever used in that computer
- **one build stick**, which goes to the build computer. **Use one that never held the main key.** A deleted file can often be read again
- **two different passphrases**, a long one for the main key and another one for the signing key

The passphrase of the main key is typed on the offline computer only. If the build computer ever asks for it, something went wrong: stop there.

## Rehearse a replacement

Run `python3 scripts/rehearse-release-key.py` with GnuPG installed. The rehearsal creates temporary test keys and simulates two clients, including one that misses a replacement. It checks expiry, loss of a signing key, revocation, replay and recovery with a new signing key. It uses a simulated package state and changes the time only for the test GnuPG commands. For installation and reboot checks use the [staged upgrade trial](package-source.md#stage-a-release-locally).

Before any public activation, record who holds the offline main key and backups, who publishes urgent Arch fixes and who can announce a compromise. Compare the entire main fingerprint against a copy distributed independently of the package server, such as a printed copy from the offline key ceremony. A replacement main key requires a new independent announcement and explicit confirmation on each computer. See [loss of the main key](#if-the-main-key-is-lost-or-stolen).

## Make the main key

On the offline computer:

```sh
export GNUPGHOME=$(mktemp -d)
gpg --quick-generate-key "Kazeni OS packages" ed25519 cert never
MAIN=$(gpg --list-keys --with-colons | awk -F: '$1 == "fpr" { print $10; exit }')
gpg --quick-add-key "$MAIN" ed25519 sign 6m
SIGN=$(gpg --list-keys --with-colons | awk -F: '$1 == "fpr" { key = $10 } END { print key }')
echo "Main key: $MAIN"
```

GnuPG asks for a passphrase. Choose the one for the main key, and keep it apart from the USB sticks. Then write the fingerprint of the main key on paper. This is the one that you publish.

Six months for the signing key is a compromise. Shorter limits the harm of a [stolen key](#what-a-thief-can-do) more, but you have to renew it more often.

### Back it up

Do this with the first backup stick, and again with the second one. Put the directory of the stick in place of `/run/media/you/backup`.

```sh
BACKUP=/run/media/you/backup
gpg --armor --export-secret-keys "$MAIN" > "$BACKUP/main-key.asc"
cp "$GNUPGHOME/openpgp-revocs.d/$MAIN.rev" "$BACKUP/main-key-revocation.txt"
sync
```

`main-key.asc` holds both secret keys and is protected by the passphrase. GnuPG has made the revocation certificate already. It needs no passphrase: whoever has it can declare the main key invalid, but cannot sign anything. Keep the two sticks in different places.

Test each stick before you rely on it. This reads the file into an empty keyring and unlocks both keys there, so it asks for the passphrase:

```sh
TEST=$(mktemp -d)
gpg --homedir "$TEST" --import "$BACKUP/main-key.asc"
gpgconf --homedir "$TEST" --kill all
gpg --homedir "$TEST" --armor --export-secret-keys "$MAIN" | grep -q "PRIVATE KEY" && echo "The backup and its passphrase work."
```

Rely on a stick only if you see the last sentence. With a wrong passphrase or a damaged file it does not appear.

### Give the build computer only the signing key

Still on the offline computer. Both keys have the same passphrase so far. These commands put a copy of the signing key into a keyring of its own and give it another passphrase there. Then they write it to the build stick, with the public key beside it.

```sh
BUILD=/run/media/you/build
COPY=$(mktemp -d)
gpg --armor --export-secret-subkeys "$SIGN!" | gpg --homedir "$COPY" --import
gpg --homedir "$COPY" --passwd "$MAIN"
gpg --homedir "$COPY" --armor --export-secret-subkeys "$SIGN!" > "$BUILD/signing-key.asc"
gpg --armor --export "$MAIN" > "$BUILD/kazeni.asc"
sync
```

The `!` means exactly this key. GnuPG asks for a passphrase several times:

1. The first export and the import after it ask for the passphrase of the main key.
2. `--passwd` asks for the passphrase of the main key and then for the new one. It ends with `error changing passphrase: No secret key`. That is about the main key, which is not in this keyring, and it is what you want.
3. **The export to the build stick asks for the new one**, the passphrase of the signing key. With another passphrase GnuPG leaves the signing key out, but still writes a file.

So look at the file before you leave the offline computer:

```sh
TEST=$(mktemp -d)
gpg --homedir "$TEST" --batch --import "$BUILD/signing-key.asc"
gpg --homedir "$TEST" --list-secret-keys
```

It must show a line that starts with `sec#` and one that starts with `ssb` and a space. If the list is empty, or if it says `ssb#`, the signing key is not in the file. Then repeat the export to the build stick.

On the build computer, with the build stick:

```sh
gpg --import /run/media/you/build/signing-key.asc /run/media/you/build/kazeni.asc
gpg --list-secret-keys
```

It asks for the passphrase of the signing key. The list must show both of these:

- `sec#`. The `#` says that the secret main key is not there
- `ssb` without a `#`. This is the secret signing key

Then erase the build stick, and [build the source](package-source.md#build-a-source) with the fingerprint of the main key from your paper:

```sh
MAIN=THE-FINGERPRINT-FROM-YOUR-PAPER
scripts/build-repository --key "$MAIN" ~/kazeni-packages
```

It warns when the signing key ends within 30 days, when it has no end, and when the secret main key is on the build computer too.

## Renew the signing key

**Do this at least a month before the key ends, and publish a new release with it.** Computers refuse every release of a key that has ended. Two weeks before that day, they start to tell their users. The Store and the installed packages go on working after it, but there are no updates until a release with a valid key is there. Each computer takes the new date with its next `sudo kazeni-update`.

On the offline computer, with a backup stick:

```sh
export GNUPGHOME=$(mktemp -d)
BACKUP=/run/media/you/backup
gpg --import "$BACKUP/main-key.asc"
MAIN=$(gpg --list-keys --with-colons | awk -F: '$1 == "fpr" { print $10; exit }')
SIGN=$(gpg --list-keys --with-colons | awk -F: '$1 == "fpr" { key = $10 } END { print key }')
gpg --list-keys --with-subkey-fingerprint
```

`$SIGN` is the last key of the list, which is the newest signing key. Then do one of these two.

**Keep the same signing key for longer:**

```sh
gpg --quick-set-expire "$MAIN" 6m "$SIGN"
```

**Or change to a new one.** This also ends the use of a copy that somebody took without your notice, once the old key has ended.

```sh
gpg --quick-add-key "$MAIN" ed25519 sign 6m
SIGN=$(gpg --list-keys --with-colons | awk -F: '$1 == "fpr" { key = $10 } END { print key }')
```

After either of them, write the change to both backup sticks. The revocation certificate stays the same. Then [test each stick](#back-it-up) again.

```sh
gpg --armor --export-secret-keys "$MAIN" > "$BACKUP/main-key.asc"
sync
```

Bring the news to the build computer, on the build stick and never on a backup stick. A new signing key needs all commands of [Give the build computer only the signing key](#give-the-build-computer-only-the-signing-key). A later date needs only the public key:

```sh
BUILD=/run/media/you/build
gpg --armor --export "$MAIN" > "$BUILD/kazeni.asc"
sync
```

On the build computer, import it, raise `pkgrel` or `pkgver`, commit, and build a release. The release carries the new public key.

```sh
MAIN=THE-FINGERPRINT-FROM-YOUR-PAPER
gpg --import /run/media/you/build/kazeni.asc
scripts/build-repository --key "$MAIN" ~/kazeni-packages
```

If a new release cannot come in time, this puts the public key into the current one, without a new version and without a secret key:

```sh
python3 scripts/package_source.py publish-key /run/media/you/build/kazeni.asc ~/kazeni-packages
```

Upload `kazeni.asc` and then `release.json`. Computers see it at their next daily check and ask their users to install updates once.

## Revoke a signing key

Do this at once if the build computer was lost, or if somebody else may have used it. On the offline computer, with a backup stick:

```sh
export GNUPGHOME=$(mktemp -d)
BACKUP=/run/media/you/backup
gpg --import "$BACKUP/main-key.asc"
MAIN=$(gpg --list-keys --with-colons | awk -F: '$1 == "fpr" { print $10; exit }')
gpg --edit-key "$MAIN"
```

The lines that start with `ssb` are the signing keys. Type `key 1` for the first one, `key 2` for the second one, and so on. A `*` marks it. Then type `revkey`, answer the questions, and end with `save`. In the same Terminal, add a new signing key and write both backup sticks. A backup from before the revocation does not know about it.

```sh
gpg --quick-add-key "$MAIN" ed25519 sign 6m
SIGN=$(gpg --list-keys --with-colons | awk -F: '$1 == "fpr" { key = $10 } END { print key }')
gpg --armor --export-secret-keys "$MAIN" > "$BACKUP/main-key.asc"
sync
```

[Give the new signing key](#give-the-build-computer-only-the-signing-key) to a clean build computer, with an empty build stick.

1. Publish the news with `publish-key`, as after a renewal. From then on, computers that see it refuse every release and package that the revoked key signed. Their Store keeps working. Pacman itself learns of it with the next `sudo kazeni-update`, also if the release is refused.
2. Look at the source from outside. If its server was changed too, replace all of its files.
3. Raise `pkgrel` or `pkgver`, and build a new release with the new key. Until then, computers say that the newest release was refused, and install nothing.

## What a thief can do

**The key alone changes no computer.** Computers ask only the address of the source, and pacman installs only what the updater has fetched and checked. A thief also has to control the server, or the connection to it.

**With both, a thief can install any program as an administrator** on every computer that updates before it sees the revocation. No check on the computer can prevent that, because the thief's release is signed as well as yours.

- **They can hold back the revocation**, and serve their own release without it. The end date of the signing key is the limit, because only the main key can move it. A computer that has once seen the revocation never forgets it, whatever the source shows later, also after the source was removed and added again.
- **They can block your next releases.** A computer never goes back to an earlier version, publication time or day of Arch. After a stolen release with the version 9999.0.0, it refuses your real ones. The updater refuses a release that is dated more than a day ahead, or that names a day of Arch after its own date, so a false time blocks for a day at most. Apart from that, your next release needs a higher version than theirs and a day of Arch that is not earlier.
- **They can hold back updates**, as every server can. After 45 days, computers say how old the newest release is.

**A computer that installed a stolen release has to be installed again.** The thief's programs ran as an administrator there, so nothing on it can prove that it is clean. A [recovery entry](recovery.md#boot-the-previous-system) from before that update helps you to save your files, but it is on the same disk. Tell your users this, and which releases were not yours.

If you blocked your own computers by mistake, for example with a version that is too high, publish a higher one. On a single computer, a recovery entry goes back to the state before. `sudo kazeni-update source remove` and then `source add` forgets the time and the day, but not the installed version.

### A wrong clock

A computer judges the dates of keys and releases by its own clock.

- **Too far ahead**, a valid key looks ended. The updater refuses the release and names the end of the key and the clock as possible reasons.
- **Behind**, a new signing key or a new release looks as if it was made in the future. The updater refuses it and names the clock.
- **Behind, an ended key can also look valid, and nothing says so.** The computer has no other way to know the day.

## If the main key is lost or stolen

**Lost**, with all backups: releases go on until the signing key ends. Nobody can renew it or add another one. Make a new main key before that day, publish its fingerprint in a place that your users already trust, and move the source to it. Each user has to [add the source](package-source.md#add-the-source-to-an-installed-computer) again and type the new fingerprint. Images with the old key need a new build.

**Stolen**, or perhaps stolen: publish its revocation. **Do not bring a backup stick to the build computer**, because the secret main key is on it too. On the offline computer, copy only the revocation certificate to the build stick. GnuPG has put a colon before the first dashes, so that nobody imports it by mistake. This removes the colon:

```sh
BACKUP=/run/media/you/backup
BUILD=/run/media/you/build
sed 's/^:-----BEGIN/-----BEGIN/' "$BACKUP/main-key-revocation.txt" > "$BUILD/main-key-revocation.txt"
sync
```

The certificate is no secret any more now. On the build computer, with the build stick:

```sh
MAIN=THE-FINGERPRINT-FROM-YOUR-PAPER
gpg --import /run/media/you/build/main-key-revocation.txt
gpg --armor --export "$MAIN" > kazeni.asc
python3 scripts/package_source.py publish-key kazeni.asc ~/kazeni-packages
```

Computers that see it accept nothing from this source any more, and say that its owner revoked the key. The way on is the same as after a loss: a new main key, a new announcement, and `source add` on each computer. A handover from one main key to the next is not built.
