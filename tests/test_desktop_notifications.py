"""Desktop notification rules, action lifetimes and private state storage."""

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest


SHELL = Path(__file__).resolve().parents[1] / "desktop/quickshell"


class NotificationStorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state_home = Path(temporary.name)
        self.state = self.state_home / "kazeni/notifications/note.txt"

    def run_helper(self, operation, payload=b""):
        return subprocess.run(
            [sys.executable, "-I", str(SHELL / "notification_state.py"), operation],
            input=payload, capture_output=True, timeout=10,
            env=dict(os.environ, XDG_STATE_HOME=str(self.state_home)),
        )

    def test_round_trip_preferences_and_pending_events(self):
        self.assertEqual(self.run_helper("read").stdout, b"{}")
        data = {
            "preferences": {"quiet": True, "muted": ["Mail"], "scheduled": True, "start": 1320, "end": 420},
            "events": [{"kind": "reminder", "title": "Résumé", "id": "test", "due": 1790000000000}],
        }
        self.run_helper("write", json.dumps(data).encode()).check_returncode()
        self.assertEqual(json.loads(self.run_helper("read").stdout), data)
        self.assertEqual(stat.S_IMODE(self.state.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o600)

    def test_invalid_write_keeps_previous_state(self):
        self.run_helper("write", b'{"events":[]}').check_returncode()
        for bad in (b"[]", b"{bad", b" " * (256 * 1024) + b"{}"):
            result = self.run_helper("write", bad)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (1, b"", b""))
            self.assertEqual(self.state.read_bytes(), b'{"events":[]}')

    def test_refuses_to_open_or_replace_link(self):
        self.run_helper("read").check_returncode()
        target = self.state_home / "elsewhere.json"
        target.write_text("{}")
        self.state.symlink_to(target)
        for operation, payload in (("read", b""), ("write", b'{"events":[]}')):
            result = self.run_helper(operation, payload)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (1, b"", b""))
        self.assertEqual(target.read_text(), "{}")


@unittest.skipUnless(shutil.which("node"), "Node.js is needed for notification rule checks")
class NotificationRuleTests(unittest.TestCase):
    def run_js(self, source, checks):
        subprocess.run(["node", "-"], input=source + checks, text=True, check=True,
                       env=dict(os.environ, TZ="America/New_York"), timeout=10)

    def test_groups_and_local_time_rules(self):
        self.run_js((SHELL / "notificationRules.js").read_text(), """
            const assert = require("node:assert/strict");
            const history = [{id: 3, app: "Mail"}, {id: 2, app: "__proto__"}, {id: 1, app: "Mail"}];
            const groups = groupEntries(history);
            assert.deepEqual(groups.map(group => group.app), ["Mail", "__proto__"]);
            assert.deepEqual(groups[0].entries.map(entry => entry.id), [3, 1]);
            assert.equal(appKey(" "), "Application");
            assert.equal(parseTime("24:00"), -1);
            assert.equal(parseTime("22:00"), 1320);

            const date = (hour, minute) => new Date(2026, 11, 30, hour, minute);
            assert.equal(inSchedule(date(21, 59), 1320, 420), false);
            assert.equal(inSchedule(date(22, 0), 1320, 420), true);
            assert.equal(inSchedule(date(6, 59), 1320, 420), true);
            assert.equal(inSchedule(date(7, 0), 1320, 420), false);
            assert.equal(inSchedule(date(9, 0), 480, 600), true);
            assert.equal(inSchedule(date(9, 0), 540, 540), false);

            const month = new Date(2026, 0, 1, 12);
            const grid = calendarDays(month, 1);
            assert.equal(grid.length, 42);
            assert.equal(grid[0].getDay(), 1);
            assert.equal(grid[0].getMonth(), 11);
            assert.equal(grid[0].getFullYear(), 2025);
            assert.equal(reminderTime(month, "08:30"), new Date(2026, 0, 1, 8, 30).getTime());
            assert(Number.isNaN(reminderTime(new Date(2026, 2, 8, 12), "02:30")));
        """)

    def test_closed_replaced_and_previous_generation_actions_are_rejected(self):
        qml = (SHELL / "Notifications.qml").read_text()
        functions = qml[qml.index("    function actionsFor("):qml.index("    function dismiss(")]
        update = qml[qml.index("            function refreshUpdated("):qml.index("            Component.onCompleted")]
        self.run_js(functions + update, """
            const assert = require("node:assert/strict");
            let calls = 0;
            const action = { text: "Review", invoke() { calls++; } };
            const old = { id: 8, generation: 1, actionable: true };
            const modelData = { id: 8, tracked: true, actions: [action] };
            let bannerId = 8;
            let generation = 1;
            const root = { invalidate };
            const Qt = { callLater() {} };
            const lifetime = { refresh() {} };
            let notification = modelData;
            let history = [old];
            function find() { return notification; }

            assert.equal(invoke(old, action, "Review"), true);
            action.text = "Approve";
            assert.equal(invoke(old, action, "Review"), false);
            refreshUpdated();
            assert.equal(bannerId, 0);
            assert.equal(invoke(old, action, "Review"), false);
            assert.equal(invoke(history[0], action, "Approve"), false);

            const replacement = { id: 8, generation: 3, actionable: true };
            history = [replacement];
            modelData.actions = [{ invoke() { calls++; } }];
            assert.equal(invoke(old, modelData.actions[0]), false);
            assert.equal(invoke(replacement, action, "Approve"), false);
            modelData.tracked = false;
            assert.equal(invoke(replacement, modelData.actions[0]), false);
            notification = undefined;
            assert.equal(invoke(replacement, modelData.actions[0]), false);
            assert.equal(calls, 1);
        """)


    def test_guest_cannot_manage_or_deliver_clock_events(self):
        qml = (SHELL / "NotificationState.qml").read_text()
        functions = qml[qml.index("    function addEvent("):qml.index("    SystemClock {")]
        self.run_js(functions, """
            const assert = require("node:assert/strict");
            const Host = { ownerDesktop: false };
            const ready = true;
            const now = Date.now();
            const overdue = { id: "overdue", due: now - 1 };
            const delivered = [];
            let writes = 0;
            let events = [overdue];
            function eventDue(event) { delivered.push(event); }
            function changed() { writes++; }

            assert.equal(addEvent("timer", "Test", now + 60000), false);
            cancel(overdue.id);
            deliverDue(now);
            assert.deepEqual(events, [overdue]);
            assert.equal(writes, 0);

            Host.ownerDesktop = true;
            assert.equal(addEvent("timer", "Test", now + 60000), true);
            assert.equal(addEvent("reminder", "Later", now + 120000), true);
            const timer = events[1];
            cancel(events[2].id);
            deliverDue(now);
            deliverDue(now);
            assert.deepEqual(delivered, [overdue]);
            assert.deepEqual(events, [timer]);
            deliverDue(now + 60000);
            assert.deepEqual(delivered, [overdue, timer]);
            assert.deepEqual(events, []);
            assert.equal(writes, 5);
        """)


if __name__ == "__main__":
    unittest.main()
