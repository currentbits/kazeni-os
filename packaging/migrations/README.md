# Migrations

A migration changes something that a package update cannot change, such as a setting in a home directory. Prefer a design that needs none.

- `system/` runs as root after a package update. `user/` runs without root at the next sign-in, before the desktop starts, for at most 20 seconds.
- Name an executable file after the version that needs it, for example `0.52.0-01-move-settings`. The version may not be higher than `pkgver`. Add new numbers only for the version in development, because a system that is past a number never runs it.
- A migration can be interrupted and start again. Check what is already done, and replace files in one step.
- End with a status other than 0 if something failed. The last line of output is shown to the user. Later migrations wait.
- After a rollback, the older system uses the same home directories. A user migration must leave settings that the version before can still read.

There are no migrations yet.
