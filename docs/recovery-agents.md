# Recovering a managed coding agent

## Unexpected VM exit

In Studio, select **Restart once if the VM exits before the first action** when launching a standalone coding agent or handing off a reviewed patch. Kazeni can boot a fresh private guest once if it confirms that QEMU exited while the original managed agent is still running. In Studio, the same session shows the restart and returns to the running state when the new desktop is ready. The original source revision, deadline, model connection, turn count and project spending limit still apply.

Automatic recovery is available before guest commands, desktop input, package decisions, export, owner conversation, delegation or suspension. Kazeni stops when an operation may already have taken effect. The replacement boots from the original source snapshot and reapplies the exact owner-reviewed patch for a handoff if one was provided. Unreviewed checkpoint edits still require **Review snapshot**. Provider requests already in progress remain part of the original agent run.

Use **Cancel** to cancel the whole session or **Stop agent** to stop its managed agent. Recovery requires the original host supervisor and model process, and closes on a failed replacement boot.

### Rehearse a restart

On a Linux KVM host with the current ISO, run `make mission-setup` and `make agent-recovery-live-test`. A local scripted model holds the first reply while the trial stops its own guest. The test checks the selected memory, session ID, original deadline, turn count, exported patch, unsaved host work and VM cleanup. It needs no external model account.

## Model provider interruptions

Mission Control can retry a coding agent’s model request after HTTP 429 or 503, or when the provider refuses the connection. Look for **Retrying provider** and **RETRY** entries in the agent’s activity timeline. This applies to standalone agents, fleet assignments and follow-ups.

A failed inference uses one of the model attempts selected at launch. Mission Control retries up to twice in a row, with delays of one and two seconds. A numeric or HTTP-date `Retry-After` header can extend either delay to at most ten seconds. A longer requested wait, insufficient time before the VM deadline or an exhausted model budget ends automatic recovery. The **Step** counter includes failed attempts.

Mission Control retries the pending inference before dispatching its tool call. Earlier guest commands, package requests and follow-up approvals retain their existing outcomes. Authentication errors, malformed replies, timeouts and connections that drop after sending stop the agent. The activity timeline gives the reason.

Pausing the VM holds the next inference until you resume. **Stop agent** cancels the retry while keeping the VM available to inspect. If recovery ends without a reply, you can inspect the files and use **Finish** to export or **Cancel** to discard changes before the original deadline.
