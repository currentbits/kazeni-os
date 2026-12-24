# Recover an interrupted coding session

To preserve a running desktop and its agent, use [Suspend VM](suspend.md) before the lease ends.

Kazeni keeps a rolling snapshot of the coding VM's checkout. If the VM or its supervisor fails, or the lease expires, select the session in Mission Control. **Review snapshot** shows the last saved changes, the time they were saved and the original commit. Review the patch as untrusted code.

Choose **Restore in new VM** to apply that exact patch to the original Git revision in a fresh 15-minute manual session. The owner checkout stays untouched, even if HEAD has moved. The original commit must still exist. You can inspect files, run tests, connect a new client or **Finish** to export. The recovered session is independent of the original fleet. Failed workflows do not restart.

Choose **Delete** on the interrupted session to remove its saved changes. The recovery point remains available until deleted, even after a successful restore.

## What survives

- The guest captures a binary Git diff against its initial checkout after shell commands, after inheriting a patch and roughly once a minute while active. This includes new and ignored files. Keep secrets outside the checkout. The guest uses a temporary index and leaves the working index intact.
- A diff can be at most 512 KiB. A failed capture leaves the last successful snapshot available. Check the timestamp before relying on it. A clean checkout clears any earlier changes. Paused sessions skip captures until resumed.
- Each task has one snapshot in its private, unencrypted host state. Successful completion replaces the need for a checkpoint with the normal exported patch. Explicit cancellation discards unfinished changes, including the snapshot.
- Snapshots cover files in the checkout. VM RAM, unsaved editor buffers, files elsewhere, the Git staging area, installed packages, model conversations, provider credentials and pending approvals are outside the restore process. A secret written to a checkout file can appear in the patch.
- Only the owner can initiate recovery. CI jobs and report VMs do not participate. For installed-system rollback see [bootable recovery checkpoints](recovery.md).

## Exercise recovery

Run `make recovery-live-test` after building the ISO and setting up Mission Control on a Linux KVM host. A temporary project schedules a workflow against a scripted loopback provider. The test stops its disposable guest through QEMU while a package request is pending, moves the project's HEAD, restores the reviewed changes into a fresh VM and checks the exported patch, permissions and cleanup.
