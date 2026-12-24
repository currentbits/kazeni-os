# Agent profiles

Save reusable instructions and model settings for a coding agent in the current project. A profile holds a name, instructions, a provider and model ID, a maximum of 1–40 model turns and an optional time limit of 1–60 minutes.

## Save a profile

Open **Studio → Home → Agent profiles…**, or choose **Use profile…** in an individual agent launch form. Select **New profile**, enter a name and instructions, then choose a provider, model and turn budget. Leave **Time limit** on **Use launch setting** to keep the deadline shown in the launch form.

Choose **Save** (Ctrl+S) to keep the profile in this project. To rename it, edit its name and save. Choose **Delete profile…** and confirm to remove a saved profile. If another window edited that profile, choose **Reload** to open its current version.

## Review a launch

Select a profile and choose **Review launch** (Ctrl+Return) to use the settings shown, including any unsaved edits. Choose **Save** separately to reuse those edits next time.

The launch form places the instructions above the **Task** line and keeps your existing task below it. Edit either part and check the provider, model, turn budget and deadline. Switching profiles replaces the previous instructions when they still match the inserted text. If you have edited those instructions, Kazeni keeps the edited text with your task so you can review it again.

Set the connection and any credentials through the normal launch controls or [vault](vault.md). Choose **Launch agent** to start a VM and send the combined instructions and task to the selected model. The combined task can be up to 16 KiB. For an on-device profile on a host without local inference, complete [model setup](first-agent.md) or choose a different provider in the profile editor. For a hosted or Local API profile, check the selected model ID and connection in the launch form.

## Storage

Kazeni stores up to 100 profiles per project in `agent-profiles` under its private project state directory, outside the Git checkout. Each profile is a private JSON file with a generated ID. Profile names are unique within a project, ignoring case. Kazeni rejects records with fields outside the profile schema and text matching common credential formats. The launch form handles access and sharing choices such as workspace memory.
