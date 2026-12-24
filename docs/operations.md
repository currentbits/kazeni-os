# Agent Operations

Open **Agent Operations** in Mission Control for the selected project. The dashboard puts pending package and follow-up approvals and agent questions first, then recent CI failures, waiting work, active sessions and fleet progress.

Choose a category count to filter the list. Choose the active count again to show all categories. Press **Ctrl+F** to search within the current filter, or choose **Clear filters** to reset both. Select a row to read its details. Press **Enter** from the list or choose the action beside the details to open it.

- **Review approvals** opens the approval inbox, where each request is reviewed individually.
- **Open question** opens the Studio conversation so you can reply to the agent.
- **Open CI run** opens the saved run with its job logs and failure review. A failed job opens directly in its run.
- **Open task graph** opens Mission Control's task graph for fleet dependencies.
- **Quotas** shows the local queue and lets you [change the project limits](scheduling.md).

The dashboard uses Mission Control's current project session snapshot and up to 12 recent local CI status records, refreshed every five seconds while open. VM slot counts describe the local host. The waiting detail shows the recorded reason when the scheduler supplies one. The quota summary includes the first queued job when available. The list shows up to 400 matching rows with the most urgent categories first.

Opening or refreshing the dashboard reads local status and never starts a guest or decides an approval.
