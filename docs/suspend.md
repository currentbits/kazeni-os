# Suspend and resume a coding desktop

Open a standalone manual or managed coding session in Mission Control. Choose **Desktop → Suspend VM** and review the storage notice. Wait for **Suspended** before shutting down the host. A managed agent can finish its current turn, including a guest command, before saving. A task that finishes first closes normally.

Reopen the same project on the same host and choose **Resume VM** before the original lease expires. A managed resume may send the saved conversation to the configured model and incur charges. The owner can decline and leave the session suspended. Kazeni checks VM capacity and the saved files, starts a new QEMU process, reconnects the original guest and checks its heartbeat. The guest keeps its boot identity, unsaved buffers and open applications. A detached agent continues with the next turn and the original limits.

The owner CLI also accepts `python3 -m kazeni suspend TASK_ID` and `python3 -m kazeni resume TASK_ID` in the project. Running the resume command authorizes the same model use. Both commands acknowledge the request. Check progress with `python3 -m kazeni status TASK_ID`.

## Recovery conditions

- **Time keeps counting down.** The lease includes time spent offline, waiting for capacity and loading the VM. Suspension frees the VM slot and guest RAM. While the sleeping supervisor lives it retains one admission slot. When the supervisor has exited, the next resume acquires a new slot and starts one replacement under the task lock. Expired and cancelled snapshots are removed by the supervisor or on the next task check if it is gone.
- **Keep the same environment.** Use a persistent project path and private state directory, the original guest ISO, firmware, compatible CPU and QEMU binary. The host needs Linux KVM, QEMU with migration over file descriptors, and the age CLI. Completed snapshots support recovery after supervisor loss. An interrupted save can still lose the guest.
- **Reconnect the model.** The agent saves its recent messages, endpoint, turn and retry position. It omits its API key. Hosted providers use the current [vault credential](vault.md) for that provider. A missing credential or an authenticated local endpoint leaves the VM available for manual work. Local servers must be running again at the saved address. [Spending limits](usage.md#set-a-project-spending-limit) still apply.
- **Resolve approvals first.** End remote control, clear any guest pause and resolve pending requests. Fleets, follow-up sessions, CI and Git reports are ineligible. Only the local owner can request suspension and resume. MCP clients must wait for the guest to return to the running state.

## If restoration stops

If the VM cannot start or import its encrypted files, check the original ISO, firmware, key and free space. Reopen the session in Mission Control. **Suspended** with a retry message means you can choose **Resume VM** again before expiry. The next status check after a supervisor interruption removes partially decrypted startup files and stale sockets. This retry preserves the saved agent turn.

Kazeni starts the destination VM paused. It retries timed-out status queries on a fresh monitor. It records that the snapshot can no longer be retried and syncs that record to disk before issuing the command to run the guest. If the command times out, Kazeni checks whether the guest is running and requires a heartbeat. If the supervisor disappears after marking the snapshot single-use, the session fails closed. Replaying a VM that might already have run could repeat a guest command or model request. A [checkout checkpoint](session-snapshots.md) may still be available.

A slow desktop capture leaves the last frame available and adds a note to the task status. Periodic capture attempts wait at least five seconds after a failure while there is capture demand. The note clears when a new frame is saved. The final coding desktop capture is best effort, so a failed screenshot still allows the patch export to complete.

If QEMU stays alive for 30 seconds after SIGKILL, task status shows that cleanup is waiting for QEMU to exit. The supervisor retains the VM directory and scheduler slot until it reaps the child. Cleanup then records the task's original result.

## What stays on disk

QEMU streams memory and device state through age. Kazeni also encrypts the startup archive, firmware variables and managed conversation before marking the session suspended. It checks ciphertext hashes on restore. These files are single-use and can contain secrets. Never import VM state from someone else.

Suspend requires free space for the configured guest RAM plus 1 GiB for device state and encryption overhead, the startup archive and firmware variables plus 1 MiB for their encryption, and another 1 GiB of headroom. The current 3 GiB desktop therefore needs just over 5 GiB. During the RAM transfer, Kazeni checks that space remains for the encrypted auxiliary files and headroom. If space runs short or sealing the files fails, Kazeni discards the incomplete save and resumes the original guest once it confirms the migration has stopped. Restore checks for enough free space to decrypt the archive and firmware variables, with another 64 MiB of headroom.

Transfers stop after three minutes without new ciphertext bytes, ten minutes total or lease expiry, whichever comes first.

The owner-only key lives in `suspend-identity.txt` under the Kazeni state directory, separate from the provider vault. Losing it prevents recovery. Anyone with access to that account or an unprotected copy of the state directory may be able to decrypt the files. Use encrypted host storage. Task history, prompt and event records, logs, desktop capture and the separate [checkout checkpoint](session-snapshots.md) remain ordinary private files. Checkout recovery after a failure or expiry can restore up to 512 KiB of changes, including ignored files.

## Verification

Run `make suspend-live-test` with the current ISO to verify the guest boot ID, temporary files, released slot, original deadline, guest user-service installation and removal, patch export and cleanup.

Run `make suspend-stall-live-test` to repeat that trial and freeze the restored QEMU process for 20 seconds. The session must stay open, report the delayed picture and then clear the report. The trial passed on 22 December 2026 inside a 6 GiB memory limit, using the 0.47.0 image.

Run `make managed-suspend-live-test` to suspend during a loopback model request, wait for the turn to finish, stop the test's sleeping supervisor and resume through a fresh Mission Control instance. The test attempts a restore with a different temporary key and verifies the sealed files and agent turn survive. It retries with the original identity. The check requires two model calls, one guest edit, the original deadline, correct budget accounting and removal of the VM state. It simulates supervisor loss without rebooting the host.

Run `make reboot-live-test` on a Linux host with nested KVM, four available CPU threads, QEMU, xorriso, e2fsprogs and 13 GiB free under `out/`. The rehearsal starts two separate offline VMs from the ISO in succession. A disposable ext4 image holds the project and suspended desktop. The second boot must have a new host boot ID, restore the original guest boot ID and guest-only file, keep the same expiry and finish the session. The test removes its VM memory and disk files and leaves serial logs in `out/reboot-*/`. It never reboots the machine running Make. The rehearsal passed on 22 December 2026 with the 0.47.0 application code on two boots of an outer Kazeni VM with 6.5 GiB of RAM. It has not been repeated on physical hardware.

To reduce staging space on a host with QEMU virtio-9p support, run `python3 scripts/reboot-test.py --output out/host-trial --share-iso`. Use a new directory on the same filesystem as a personal copy of the ISO that you can hard-link. This exports a read-only directory containing only the ISO to the outer test host. The inner coding desktop retains its usual isolated devices.

To place the temporary ext4 image on a second filesystem, add `--scratch-dir /path/to/scratch`. Kazeni creates a new temporary directory there and removes it when the rehearsal exits. The 9 GiB image is sparse. Use persistent test storage if the machine has limited available RAM. The outer host uses a 6.5 GiB memory file. If RAM is plentiful and disk space is not, place it in shared memory with `--memory-dir /dev/shm`.
