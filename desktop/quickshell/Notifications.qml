pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Services.Notifications
import "notificationRules.js" as Rules

Singleton {
    id: root

    property var history: []
    property bool presenting: false
    readonly property bool quiet: NotificationState.preferences.quiet
        || NotificationState.scheduledQuiet || presenting
    readonly property bool manualQuiet: NotificationState.preferences.quiet
    readonly property var groups: Rules.groupEntries(history)
    property int generation: 0
    property int clockId: 0
    property int bannerId: 0
    readonly property int unread: history.filter(entry => entry.unread).length
    readonly property var live: server.trackedNotifications.values

    function receive(notification, announce) {
        const entry = {
            id: notification.id,
            app: Rules.appKey(notification.appName),
            generation: ++generation,
            summary: notification.summary.slice(0, 240),
            body: notification.body.slice(0, 4000),
            time: new Date(),
            // Kazeni's own tools set this to show their title and buttons in the banner.
            open: notification.hints["x-kazeni-banner"] === true,
            actionable: !notification.lastGeneration,
            unread: announce && Kazeni.panel !== "notifications"
        };
        add(entry, !entry.open ? 4500 : notification.expireTimeout === 0 ? 30000 : 8000);
    }

    function add(entry, duration) {
        const previous = history.filter(item => item.id !== entry.id);
        const evicted = previous.length >= 50 ? previous.pop() : null;
        history = [entry, ...previous];
        // Wait for the tracked model to finish inserting the new notification.
        if (evicted) {
            Qt.callLater(() => {
                if (!root.history.some(entry => entry.id === evicted.id))
                    root.dismiss(evicted.id);
            });
        }
        if (entry.unread && !quiet && !NotificationState.muted(entry.app)
                && (Host.agentGuest || NotificationState.ready)) {
            bannerId = entry.id;
            bannerTimer.interval = duration;
            bannerTimer.restart();
        }
    }

    function find(id) {
        return Array.from(live).find(notification => notification.id === id);
    }

    function setQuiet(checked) {
        NotificationState.setPreferences({ quiet: checked });
    }

    function actionsFor(entry) {
        if (!entry || !entry.actionable)
            return [];
        const notification = find(entry.id);
        return notification && notification.tracked ? Array.from(notification.actions) : [];
    }

    function invoke(entry, action, label) {
        // A button can outlive a close, an in-place replacement, or a panel switch.
        if (!entry || !history.some(item => item.id === entry.id && item.generation === entry.generation)
                || !action || !actionsFor(entry).includes(action) || action.text !== label)
            return false;
        action.invoke();
        return true;
    }

    function invalidate(id) {
        history = history.map(entry => entry.id === id && entry.actionable
            ? Object.assign({}, entry, { generation: ++generation, actionable: false }) : entry);
        if (bannerId === id)
            bannerId = 0;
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
        target: NotificationState
        function onPreferencesChanged() {
            const entry = root.history.find(item => item.id === root.bannerId);
            if (entry && NotificationState.muted(entry.app))
                root.bannerId = 0;
        }
        function onEventDue(event) {
            root.add({
                id: --root.clockId,
                generation: ++root.generation,
                app: "Clock",
                summary: event.kind === "timer" ? "Timer finished" : "Reminder due",
                body: event.title,
                time: new Date(),
                open: false,
                actionable: false,
                unread: Kazeni.panel !== "notifications"
            }, 4500);
        }
    }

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
                root.invalidate(modelData.id);
                Qt.callLater(lifetime.refresh, true);
            }

            Component.onCompleted: refresh(!modelData.lastGeneration)
            Timer {
                id: expiry
                onTriggered: lifetime.modelData.expire()
            }

            Instantiator {
                // In 0.3.2 action objects are reused when only their label changes.
                model: lifetime.modelData ? Array.from(lifetime.modelData.actions) : []
                delegate: Connections {
                    required property var modelData
                    target: modelData
                    function onTextChanged() { lifetime.refreshUpdated(); }
                }
            }

            Connections {
                target: lifetime.modelData
                function onAppNameChanged() { lifetime.refreshUpdated(); }
                function onSummaryChanged() { lifetime.refreshUpdated(); }
                function onBodyChanged() { lifetime.refreshUpdated(); }
                function onActionsChanged() { lifetime.refreshUpdated(); }
                function onHintsChanged() { lifetime.refreshUpdated(); }
                function onExpireTimeoutChanged() { lifetime.refreshUpdated(); }
                function onTransientChanged() { lifetime.refreshUpdated(); }
                function onClosed() {
                    expiry.stop();
                    const id = lifetime.modelData.id;
                    root.invalidate(id);
                    if (lifetime.modelData.transient) {
                        root.history = root.history.filter(entry => entry.id !== id);
                    }
                }
            }
        }
    }
}
