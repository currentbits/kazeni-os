# Provider credential vault

[Documentation](README.md) · [Security](security.md) · [Roadmap](roadmap.md)

Kazeni 0.9 adds an opt-in local vault for OpenAI and Anthropic API keys. It encrypts each key with the installed [age](https://age-encryption.org) CLI to an owner-only identity in the private Kazeni state directory. Nothing changes until you run `vault init`.

## Use it

```sh
python3 -m kazeni vault init                  # create the age identity
python3 -m kazeni vault set openai            # prompt without echo
printf %s "$KEY" | python3 -m kazeni vault set anthropic --stdin
python3 -m kazeni vault list                  # provider names only
python3 -m kazeni vault set openai            # rotate a key by replacing it
python3 -m kazeni vault delete anthropic
python3 -m kazeni vault rekey                 # rotate the age identity
```

Every command accepts `--state-dir DIR` before the action, as Mission Control and the task controller do. The default is `$XDG_STATE_HOME/kazeni`, normally `~/.local/state/kazeni`.

Code reads a key with `kazeni.vault.lookup(provider, state_dir=None)`. It returns an empty string when the vault was never set up or holds no entry for that provider.

## Layout

```text
~/.local/state/kazeni/        0700
└── vault/                    0700
    ├── identity.txt          0600  age X25519 identity
    ├── openai.age            0600  one ciphertext per provider
    └── anthropic.age         0600
```

## Safeguards

- **Keys stay out of arguments, environment variables, logs and the repository.** Keys reach age on stdin and come back on stdout. The age subprocess receives only `PATH` and `LC_ALL`. Error messages never include age's stderr or key material. `list` prints provider names only.
- **The vault fails closed.** If the state directory, vault directory, identity or an entry is a symlink, belongs to another user or is readable by group or others, lookup raises `PermissionError`. A vault directory without an identity raises `FileNotFoundError`. Errors from age, including corrupt ciphertext or a wrong identity, raise `OSError`. Non-ASCII or empty plaintext raises `ValueError`. Callers should stop and report the error. They must not continue as though no key were stored.
- **The identity must be outside Git working trees.** `init` and lookup refuse a vault directory with a `.git` entry in it or any parent directory. A home directory managed as a Git repository therefore needs an explicit `--state-dir`.
- **Writes are atomic.** Each entry is encrypted to a 0600 temporary file in the vault directory, then renamed over the old entry. During `rekey`, entries are first encrypted to both the old and new identities. The identity is swapped next, and entries are then re-encrypted to the new identity alone. An interruption at any step leaves every entry readable.
- Keys must contain 1–4096 printable ASCII characters with no whitespace. A single trailing newline from stdin is removed.

## Limits

The identity is stored unencrypted, protected only by file permissions. Any process running as your user can read it, as with `~/.ssh` keys without a passphrase. The vault protects against accidental disclosure through repositories, backups of the working tree, command lines and logs. It does not protect against malware running as your account. Passphrase-protected or hardware-backed identities, per-task scoped tokens and guest delivery are proposed and not yet implemented.

## Test

```sh
python3 -m unittest tests.test_vault -v
```

The round-trip tests generate throwaway identities and dummy keys in a temporary directory. They are skipped when `age` is not installed.
