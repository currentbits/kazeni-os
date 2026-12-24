# Follow activity in Kazeni Connect

Open **Kazeni Connect → Live activity** from the desktop launcher. The feed opens on the current local project and shows session status, saved worker dispatch status and CI status. Each observation includes a sequence number, kind, record ID and available status details. Hover over the record or details column to read the full text.

Use the kind menu to narrow the history. Clear **Follow latest** to scroll back while the feed updates. **Pause** stops new requests and **Resume** reads from the last displayed position. Connect also suspends polling while the Activity tab is hidden or its window is inactive.

The cards count records by their latest observed state in the retained feed. The attention count covers sessions with an approval, question or waiting flag. Counts can change while retained history loads. When the [Studio event cursor resets](studio-events.md), Connect clears the old observations and rebuilds the view from the available pages.

## Watch a worker

Choose a registered worker from the source menu and select **Open feed**. Connect contacts a worker only when you open its feed. The worker must grant the controller the Studio `events` operation. Worker pages contain session and CI status for the worker's project. See the [Studio peer guide](studio-peer.md) for grants.

Connect pins the registration for the lifetime of the feed. A failed request, revoked grant or changed registration disconnects the feed and clears its observations. Check the registration and grant, then select **Open feed** to start a new subscription. To return to the local project, choose **Local project** and select **Open feed**.
