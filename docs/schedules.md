# Schedule an agent workflow

Open the repository in [Mission Control](mission.md), then open **Schedules**. Mission Control checks schedules every 15 seconds while this project is open. An already started fleet continues with its original deadline if you close Mission Control or switch projects.

## Create and review a schedule

1. Save a template in [Agent workflows](agent-workflows.md). In **Schedules**, choose **New schedule** and select that template. Review the full assignments, dependency order, lead prompt, shared deadline and total model turns.
2. Enter a schedule name and set the first run in local time. Choose **Run once** or **Repeat at a fixed interval**. The first run must be within 366 days. Repeat intervals range from one hour to 30 days and use elapsed time, so local clock times may shift at daylight saving transitions.
3. Choose the installed **On device** model or enter a **Local API** model ID and HTTP loopback URL. Every assignment and the lead use this connection. The loopback server receives prompts and guest output and can forward them. Schedules omit API keys, vault lookup and workspace notes.
4. Select **Authorize unattended launches**, then **Create schedule**. Each run takes a fresh snapshot of the latest committed HEAD in the project checkout, including HEAD on a branch you have switched to. The pinned workflow stays the same if you edit, rename or delete its template. To change the assignments, model or cadence, create a schedule with the updated settings and delete the old schedule.

## Run while Mission Control is closed

Select **Enable background scheduling** in **Schedules** and confirm. Kazeni starts a systemd user service and registers this checkout. Repeat for each project you want the service to check. The service uses the same schedule authorizations, guest image and private state as Mission Control. The configured local model must be available to the service when a run starts.

The service runs while the systemd user manager is active. To start it on boot and keep it running after the last logout, explicitly enable linger for your account. The service can resume after the machine wakes or boots, subject to the five-minute grace period.

```sh
loginctl enable-linger
loginctl show-user "$USER" --property=Linger
```

You can register a project and inspect the background service from the Kazeni checkout. Pass `--state-dir` or `--image` to `enable` if you use custom paths in Mission Control.

```sh
python3 -m kazeni.background install
python3 -m kazeni.background enable --repo /path/to/project
python3 -m kazeni.background status
systemctl --user status kazeni-schedules.service
journalctl --user -u kazeni-schedules.service
```

Choose **Disable background scheduling** to remove a project registration. Mission Control can still check its schedules while the project is open, and previously dispatched fleets retain their deadlines. If a checkout disappears or is replaced, the background service skips it and writes the reason to the journal. Remove an old registration by ID, as listed by `status`.

```sh
python3 -m kazeni.background disable --repo /path/to/project
python3 -m kazeni.background disable --id PROJECT_ID
```

To remove the service, disable each registered project and allow dispatched fleets to finish. Then run `python3 -m kazeni.background uninstall`. You can reverse the account-wide linger setting separately with `loginctl disable-linger` if you no longer need it for any user service.

## Manage runs

Select a schedule to inspect its pinned workflow, next occurrence and latest launch decision. A queued fleet appears in Mission Control like a manually launched fleet. Use the normal session controls to inspect the outcome, respond to pending package approval or cancel it.

**Pause** suspends scheduling and **Resume** uses the original cadence. **Delete** removes future occurrences and the saved schedule. Use the fleet's cancellation control to stop sessions already dispatched.

An occurrence may start up to five minutes late. After a longer absence, a one-shot occurrence is marked **Skipped**. A recurring schedule advances to the next time on its original cadence and considers at most the latest due occurrence. A run is skipped when the prior fleet still has active sessions, when their status cannot be verified or when there are too few task slots. Scheduled launch attempts are consumed once. If a desktop window or the background service stops during dispatch, the next scheduler check records the attempt as interrupted. Any fleet that started still counts toward overlap checks.

## Local storage

Mission Control stores up to 32 schedules per project in its private state directory, in `agent-schedules` beside `workspaces` and `agent-workflows`. Records use mode `0600` in a `0700` directory. Schedule records and authorizations remain outside the checkout. Before launch, a durable reservation records the occurrence and planned fleet ID so all Mission Control windows and the user service share one dispatch per occurrence. The schedule lock is released before calling the fleet launcher. Background project registrations are stored separately under `$XDG_CONFIG_HOME/kazeni/background`, with `~/.config` as the default configuration home.

## Verification

Run `make background-live-test` after building the ISO and setting up Mission Control. The test uses an isolated registry, starts a scheduled workflow from a separate process with no window open, checks for duplicate dispatch after opening Mission Control, verifies usage reported by a scripted local model and exercises a Kitsu package denial after checkout recovery.
