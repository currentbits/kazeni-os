"""Behaviour of the display-local Quickshell dock model."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest


DOCK = Path(__file__).resolve().parents[1] / "desktop" / "quickshell"


def run_logic(expression):
    code = (DOCK / "DockLogic.js").read_text(encoding="utf-8")
    result = subprocess.check_output(
        ["node", "-e", code + f"\nprocess.stdout.write(JSON.stringify({expression}));"],
        text=True,
        timeout=10,
    )
    return json.loads(result)


@unittest.skipUnless(shutil.which("node"), "Requires Node.js")
class DockLogicTests(unittest.TestCase):
    def test_pins_are_unique_and_reordered_without_mutating_the_input(self):
        self.assertEqual(
            run_logic("""(() => {
                const order = pins(["files", null, 3, "browser", "files", "", "terminal"]);
                return [order, reorder(order, "files", "terminal"),
                        reorder(order, "terminal", "files"), reorder(order, "files", "missing")];
            })()"""),
            [
                ["files", "browser", "terminal"],
                ["browser", "terminal", "files"],
                ["terminal", "files", "browser"],
                ["files", "browser", "terminal"],
            ],
        )

    def test_displays_share_pins_and_show_only_local_unpinned_apps(self):
        self.assertEqual(
            run_logic("""(() => {
                const windows = [
                    {id: "files", screen: "DP-2"},
                    {id: "browser", screen: "DP-2"},
                    {id: "code", screen: "DP-1"},
                    {id: "files", screen: "DP-1"},
                    {id: "unknown-screen", screen: ""}
                ];
                return ["DP-1", "DP-2"].map(screen =>
                    groups(windows, ["terminal", "files"], screen).map(app =>
                        [app.id, app.local.length, app.remote.length]));
            })()"""),
            [
                [["terminal", 0, 0], ["files", 1, 1], ["code", 1, 0]],
                [["terminal", 0, 0], ["files", 1, 1], ["browser", 1, 0]],
            ],
        )

    def test_anonymous_windows_are_distinct_and_classes_are_case_insensitive(self):
        self.assertEqual(
            run_logic("""groups([
                {id: "", appId: "", address: "01", screen: "DP-1"},
                {id: "", appId: "", address: "02", screen: "DP-1"},
                {id: "", appId: "Player", screen: "DP-1"},
                {id: "", appId: "player", screen: "DP-1"}
            ], [], "DP-1").map(app => [app.key, app.local.length])"""),
            [["window:01", 1], ["window:02", 1], ["class:player", 2]],
        )

    def test_focus_prefers_local_then_recent_and_handles_closed_apps(self):
        self.assertEqual(
            run_logic("""(() => {
                const remote = [{address: "remote", focused: true, recency: 0}];
                const local = [{address: "older", recency: 3}, {address: "recent", recency: 1}];
                return [
                    focusTarget({local, remote}).address,
                    focusTarget({local: [], remote}).address,
                    focusTarget({local: [], remote: []}),
                    focusTarget({local: [...local, {address: "focused", focused: true, recency: 4}], remote}).address
                ];
            })()"""),
            ["recent", "remote", None, "focused"],
        )
