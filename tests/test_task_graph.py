"""Task graph dependencies and offscreen Mission Control navigation."""
import unittest

from kazeni.task_graph import TaskGraph, task_graphs

try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QSignalSpy, QTest
    from kazeni.fleet_panel import FleetPanel
    from kazeni.mission_ui import application
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    FleetPanel = None


def project(strategy="parallel"):
    return {
        "lead": dict(id="lead", title="Verify the changes", state="queued",
                     children=["first", "second", "third"], strategy=strategy),
        "first": dict(id="first", title="Update the schema", state="closed", outcome="success",
                      parent_id="lead", agent=dict(provider="openai", model="selected-source-model")),
        "second": dict(id="second", title="Migrate records", state="running", parent_id="lead",
                       agent=dict(provider="anthropic", model="selected-worker-model", state="working")),
        "third": dict(id="third", title="Write the guide", state="queued", parent_id="lead"),
        "solo": dict(id="solo", title="Standalone check", state="running"),
    }


class TaskGraphTests(unittest.TestCase):
    def test_workflow_graph_shows_only_actual_patch_handoffs(self):
        tasks = project("workflow")
        tasks["lead"]["needs"] = [[], [], [0, 1]]
        graph, _ = task_graphs(tasks)
        self.assertEqual(graph.layers, (("first", "second"), ("third",), ("lead",)))
        self.assertEqual(graph.edges, (("first", "third"), ("second", "third"), ("third", "lead")))
        tasks["lead"]["needs"] = [[], [], [0]]
        graph, _ = task_graphs(tasks)
        self.assertEqual(set(graph.edges), {("first", "third"), ("second", "lead"), ("third", "lead")})
        tasks["lead"]["needs"] = [[-1]]
        self.assertFalse(any(g.edges for g in task_graphs(tasks)))

    def test_parallel_and_sequence_dependency_direction(self):
        parallel, solo = task_graphs(project())
        self.assertEqual(parallel, TaskGraph("lead", (("first", "second", "third"), ("lead",)),
                                            (("first", "lead"), ("second", "lead"), ("third", "lead"))))
        self.assertEqual(solo, TaskGraph("solo", (("solo",),), ()))
        sequence, _ = task_graphs(project("sequence"))
        self.assertEqual(sequence, TaskGraph("lead", (("first",), ("second",), ("third",), ("lead",)),
                                            (("first", "second"), ("second", "third"), ("third", "lead"))))

    def test_delegation_follows_its_source_inside_or_outside_fleet(self):
        tasks = project("sequence")
        tasks["followup"] = dict(id="followup", delegated_from="second", state="queued")
        tasks["solo-child"] = dict(id="solo-child", delegated_from="solo", state="queued")
        fleet, solo = task_graphs(tasks)
        self.assertIn(("second", "followup"), fleet.edges)
        self.assertEqual(solo, TaskGraph("solo", (("solo",), ("solo-child",)), (("solo", "solo-child"),)))

    def test_missing_and_circular_dependencies_do_not_invent_edges(self):
        tasks = project("sequence")
        del tasks["second"]
        graphs = list(task_graphs(tasks))
        self.assertEqual(graphs[0].edges, (("third", "lead"),))
        self.assertIn(TaskGraph("first", (("first",),), ()), graphs)
        tasks = {"a": dict(delegated_from="b"), "b": dict(delegated_from="a")}
        self.assertEqual(list(task_graphs(tasks)), [TaskGraph("a", (("a", "b"),), ())])


@unittest.skipIf(FleetPanel is None, "Install the Mission Control environment for Qt tests")
class TaskGraphPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = application()

    def setUp(self):
        self.tasks = project()
        self.panel = FleetPanel()
        self.panel.resize(920, 680)
        self.panel.show()
        self.graph = self.panel.graph
        self.refresh()

    def tearDown(self):
        self.panel.close()
        self.panel.deleteLater()
        self.app.processEvents()

    def refresh(self):
        self.panel.set_fleet(self.tasks.values(), {}, {})
        self.app.processEvents()

    def test_graph_navigation_layout_and_session_actions(self):
        self.panel.graph_button.click()
        self.app.processEvents()
        self.assertTrue(self.graph.isVisible())
        self.assertEqual(self.graph.selector.currentData(), "lead")
        self.assertEqual(len(self.graph.canvas.edge_paths), 3)
        first, second = (self.graph.canvas.nodes[key] for key in ("first", "second"))
        self.assertEqual(first.y(), second.y())
        self.assertLess(first.geometry().right(), second.x())
        opened = QSignalSpy(self.panel.open_task)
        QTest.mouseClick(first, Qt.LeftButton)
        second.setFocus()
        QTest.keyClick(second, Qt.Key_Return)
        self.assertEqual([opened.at(i)[0] for i in range(opened.count())], ["first", "second"])

        self.panel.resize(380, 520)
        self.app.processEvents()
        self.assertEqual(self.panel.width(), 380)
        self.assertLess(first.geometry().bottom(), second.y())
        self.assertLessEqual(self.graph.canvas.width(), self.graph.scroll.viewport().width())
        self.assertEqual(len(self.graph.canvas.edge_paths), 3)
        self.graph.back.click()
        self.assertTrue(self.panel.overview.isVisible())
        self.assertIs(self.panel.focusWidget(), self.panel.graph_button)

    def test_each_branch_is_a_stroke_even_after_drawing_an_arrowhead(self):
        self.tasks["lead"]["children"].remove("third")
        del self.tasks["third"]
        self.panel.show_graph()
        self.refresh()
        canvas = self.graph.canvas
        image = canvas.grab().toImage()
        scale = image.devicePixelRatio()
        lead = canvas.nodes["lead"].geometry()
        for key in ("first", "second"):
            child = canvas.nodes[key].geometry()
            # Sample the horizontal part of the curve, clear of the vertical ends.
            x = round((child.center().x() * .75 + lead.center().x() * .25) * scale)
            rows = range(round((child.bottom() + 2) * scale), round((lead.top() - 2) * scale))
            pixels = sum(image.pixelColor(x, y).green() > 80 for y in rows)
            self.assertGreater(pixels, 0)
            self.assertLessEqual(pixels, 4 * scale)

    def test_live_updates_keep_focus_and_display_approval_and_model(self):
        self.panel.show_graph()
        self.app.processEvents()
        node = self.graph.canvas.nodes["second"]
        node.setFocus()
        self.tasks["second"].update(delegation=dict(id="request", prompt="Review <b>migration</b>"),
                                    pending_package="postgresql")
        self.tasks = dict(reversed(list(self.tasks.items())))
        self.refresh()
        self.assertIs(node, self.graph.canvas.nodes["second"])
        self.assertIs(node, self.panel.focusWidget())
        self.assertEqual(node.model.full, "Anthropic · selected-worker-model")
        self.assertEqual(node.state.full, "Approval needed")
        self.assertIn("Package request · postgresql", node.toolTip())
        self.assertIn("Review &lt;b&gt;migration&lt;/b&gt;", node.toolTip())

        self.tasks["second"].pop("delegation")
        self.tasks["second"].pop("pending_package")
        self.tasks["followup"] = dict(id="followup", state="queued", delegated_from="second")
        self.refresh()
        self.assertEqual(node.state.full, "Working")
        self.assertIn(("second", "followup"), self.graph.canvas.graph.edges)
        self.assertIn("Depends on Migrate records", self.graph.canvas.nodes["followup"].accessibleDescription())

    def test_scope_and_project_reset_clear_stale_actions(self):
        self.panel.show_graph()
        self.app.processEvents()
        node = self.graph.canvas.nodes["lead"]
        self.graph.selector.setCurrentIndex(self.graph.selector.findData("solo"))
        opened = QSignalSpy(self.panel.open_task)
        node.click()
        self.assertEqual(opened.count(), 0)
        self.assertEqual(list(self.graph.canvas.nodes), ["solo"])
        self.tasks.clear()
        self.refresh()
        self.assertEqual(self.graph.selector.count(), 0)
        self.assertEqual(self.graph.canvas.nodes, {})
        self.assertTrue(self.graph.empty.isVisible())


if __name__ == "__main__":
    unittest.main()
