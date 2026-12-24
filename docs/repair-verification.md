# Verify a CI repair

In Mission Control, open a failed local CI job and choose **Review failure**,
then **Review agent task**. While reviewing the coding agent task, select
**Verify the exported patch in a fresh VM** to authorize one automatic
rerun. The checkbox starts clear.

After the agent successfully exports a supported patch and its coding VM
shuts down, Kazeni queues the selected CI job under the project's usual
resource limits. It starts a fresh offline VM of the job's platform with the
original run's commit and the patch, and runs the steps from the original
committed workflow. A Linux VM applies the patch itself. For a Windows job
the host [builds the patched source](windows.md#check-a-patch) without using
your checkout. It runs only the selected job. Where the
workflow declares prerequisites, the original run must have recorded their
success. The verification run has its own job timeout.

The original run must have a saved workflow digest and an available
committed workflow. Remote jobs, verification runs themselves, jobs with
secret or dependency inputs, and jobs that use
[files from other jobs](workflows.md#pass-files-between-jobs) are ineligible. A Windows job needs a
[usable Windows image](windows.md#manage-images). If it is missing, changed
or expired, the checkbox is unavailable and explains why. Kazeni checks the
image again before the VM starts. Verification
accepts complete Git text patches up to 512 KiB. It rejects changes to
workflow or runner-input paths, binary patches, and patches that fail to
apply to the original snapshot.

The repair session shows verification status. Open the verification run in
Pipeline for logs and the original job, run, agent session, commit and patch
digest. A pass records the selected check's result. If the step that had
failed is skipped this time, the verification fails. The patch remains
available for owner review, and applying it to the host or publishing it
requires a separate decision.

On a Linux KVM host with the current ISO, run `make mission-setup` and then
`make verification-live-test`
to exercise the review form and the CI, repair and verification guests with
a disposable repository and a loopback test model. The Windows version is
`python3 scripts/windows-verify-test.py IMAGE.qcow2 repair`, which has not
been run on a real image yet.
