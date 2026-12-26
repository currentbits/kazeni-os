pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Services.Notifications

Singleton {
    id: root

    property var history: []
    property bool quiet: false
    property int bannerId: 0
    readonly property int unread: history.filter(entry => entry.unread).length
    readonly property var live: server.trackedNotifications.values

    function receive(notification, announce) {
        const previous = history.filter(entry => entry.id !== notification.id);
        const entry = {
            id: notification.id,
            app: notification.appName.slice(0, 100),
            summary: notification.summary.slice(0, 240),
            body: notification.body.slice(0, 4000),
            time: new Date(),
            // Kazeni's own tools set this to show their title and buttons in the banner.
            open: notification.hints["x-kazeni-banner"] === true,
            unread: announce && Kazeni.panel !== "notifications"
        };
        const evicted = previous.length >= 50 ? previous.pop() : null;
        history = [entry, ...previous];
        // Wait for the tracked model to finish inserting the new notification.
        if (evicted) {
            Qt.callLater(() => {
                if (!root.history.some(entry => entry.id === evicted.id))
                    root.dismiss(evicted.id);
            });
        }
        if (entry.unread && !quiet) {
            bannerId = entry.id;
            bannerTimer.interval = !entry.open ? 4500 : notification.expireTimeout === 0 ? 30000 : 8000;
            bannerTimer.restart();
        }
    }

    function find(id) {
        return Array.from(live).find(notification => notification.id === id);
    }

    function dismiss(id) {
        history = history.filter(entry => entry.id !== id);
        if (bannerId === id)
            bannerId = 0;
        const notification = find(id);
        if (notification)
            notification.dismiss();
    }

    function clear() {
        history = [];
        bannerId = 0;
        for (const notification of Array.from(live))
            notification.dismiss();
    }

    function markRead() {
        bannerId = 0;
        history = history.map(entry => Object.assign({}, entry, { unread: false }));
    }

    onQuietChanged: if (quiet) bannerId = 0

    Connections {
        target: Kazeni
        function onPanelChanged() {
            if (Kazeni.panel === "notifications")
                root.markRead();
        }
    }

    Timer {
        id: bannerTimer
        onTriggered: root.bannerId = 0
    }

    NotificationServer {
        id: server
        actionsSupported: true
        bodyMarkupSupported: false
        persistenceSupported: true

        onNotification: notification => notification.tracked = true
    }

    Instantiator {
        model: server.trackedNotifications

        delegate: Item {
            id: lifetime
            required property Notification modelData

            // Quickshell updates replacements in place without re-emitting notification.
            function refresh(announce) {
                if (!modelData || !modelData.tracked)
                    return;
                root.receive(modelData, announce);
                expiry.stop();
                // Quickshell 0.3.2 exposes the raw D-Bus value in milliseconds.
                if (modelData.expireTimeout !== 0) {
                    expiry.interval = modelData.expireTimeout > 0
                        ? modelData.expireTimeout
                        : 10000;
                    expiry.start();
                }
            }

            function refreshUpdated() {
                Qt.callLater(lifetime.refresh, true);
            }

            Component.onCompleted: refresh(!modelData.lastGeneration)
            Timer {
                id: expiry
                onTriggered: lifetime.modelData.expire()
            }

            Connections {
                target: lifetime.modelData
                function onAppNameChanged() { lifetime.refreshUpdated(); }
                function onSummaryChanged() { lifetime.refreshUpdated(); }
                function onBodyChanged() { lifetime.refreshUpdated(); }
                function onActionsChanged() { lifetime.refreshUpdated(); }
                function onExpireTimeoutChanged() { lifetime.refreshUpdated(); }
                function onTransientChanged() { lifetime.refreshUpdated(); }
                function onClosed() {
                    expiry.stop();
                    if (lifetime.modelData.transient) {
                        const id = lifetime.modelData.id;
                        root.history = root.history.filter(entry => entry.id !== id);
                    }
                }
            }
        }
    }
}
