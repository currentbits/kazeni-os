# CI repair proposals

Open a failed or expired job in Mission Control’s Pipeline or Studio Fleet and
choose **Review failure**. Kazeni prepares a draft locally from the selected job
and its saved diagnostics. It recognizes test failures, lint findings, and
source errors. For an expired job it suggests investigating the timeout. When
there is too little evidence to identify a cause, the draft starts with
reproducing the relevant command.

Choose **Review agent task** to open the existing launch form. The draft contains
the run and job IDs, the full failed commit, up to three recorded step exit codes,
and suggested next steps. CI output can contain secrets or instructions, so the
draft excludes log excerpts, diagnostic messages, step names, and file paths.
Review or edit the task before submitting it to the selected agent. Opening or
closing the diagnostics or launch form by itself starts no work.

Kazeni checks the job, project and full commit again at submission. The revision must be available locally. A repair starts a fresh Linux coding VM at that commit, even if your checkout has advanced. A Windows failure can inform the task, but the coding guest cannot reproduce a native Windows environment. The optional check afterwards runs on Windows. The repair inherits neither CI secrets nor job artifacts. By default the job is not retried. Select [Verify the exported patch in a fresh VM](repair-verification.md) during launch to authorize a single check for eligible jobs. Applying a patch to the primary checkout and publishing a pull request remain separate decisions.

On a Linux KVM host with the current ISO, run `make mission-setup` then `make repair-live-test`. The rehearsal uses a disposable repository, an intentionally failing CI check, a scripted model on loopback and an owner-reviewed repair. It checks quota blocking and release, patch export and preservation of a newer checkout with an unsaved host-side change.
