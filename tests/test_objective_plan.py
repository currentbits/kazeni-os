"""Objective planning and reviewed launch through the local fleet interface."""
import unittest
from unittest.mock import patch

from kazeni import fleet, objective_plan
from tests.test_studio_patch import PatchRepo


class ObjectivePlan(PatchRepo):
    def setUp(self):
        super().setUp()
        self.options = dict(title="Improve parsing", goal="Handle empty inputs.", assignments=[],
                            strategy="parallel", turns=3, minutes=5, provider="local", model="selected")
        self.session = "1" * 24

    def test_goal_only_launch_shares_objective_with_every_agent(self):
        options = dict(self.options, goal="é" * 2048, strategy="sequence")
        with patch.object(self.mission, "launch_fleet", return_value={"id": self.session}) as launch, \
                patch("kazeni.objective_plan.vault.lookup") as lookup:
            review = objective_plan.plan(self.mission, **options)
            self.assertEqual(len(review["assignments"]), 2)
            self.assertNotEqual(*review["assignments"])
            self.assertNotIn("endpoint", review)
            # The normalized assignments can be replayed from the saved plan.
            result = objective_plan.launch(self.mission, self.session, review["token"],
                                           **dict(options, assignments=review["assignments"]))
            self.assertEqual(result, {"id": self.session})
            title, lease, children = launch.call_args.args
            self.assertEqual((title, lease, children), (options["title"], 300, review["assignments"]))
            settings = dict(launch.call_args.kwargs)
            self.assertEqual(settings.pop("fleet_id"), self.session)
            self.assertEqual(settings.pop("expected_commit"), review["commit"])
            self.assertIs(settings.pop("team_chat"), False)
            for prompt, turns in fleet.plan(children=children, **settings):
                self.assertIn(options["goal"], prompt)
                self.assertEqual(turns, 1)
            lookup.assert_not_called()

    def test_launch_binds_commit_and_endpoint(self):
        options = dict(self.options, endpoint="http://localhost:9000/v1/")
        review = objective_plan.plan(self.mission, **options)
        with patch.object(self.mission, "launch_fleet") as launch:
            with self.assertRaisesRegex(ValueError, "Review it again"):
                objective_plan.launch(self.mission, self.session, review["token"],
                                      **dict(options, endpoint="http://localhost:9001/v1/"))
            with patch("kazeni.objective_plan.ci.revision", return_value="a" * 40):
                with self.assertRaisesRegex(ValueError, "Review it again"):
                    objective_plan.launch(self.mission, self.session, review["token"], **options)
            launch.assert_not_called()

    def test_hosted_launch_loads_key_only_after_review(self):
        options = dict(self.options, provider="anthropic")
        with patch.object(self.mission, "launch_fleet", return_value={"id": self.session}) as launch, \
                patch("kazeni.objective_plan.vault.lookup", return_value="") as lookup:
            review = objective_plan.plan(self.mission, **options)
            with self.assertRaisesRegex(ValueError, "Review it again"):
                objective_plan.launch(self.mission, self.session, review["token"],
                                      **dict(options, goal="Another goal."))
            lookup.assert_not_called()
            with self.assertRaisesRegex(ValueError, "owner vault"):
                objective_plan.launch(self.mission, self.session, review["token"], **options)
            launch.assert_not_called()
            lookup.return_value = "hosted-secret"
            result = objective_plan.launch(self.mission, self.session, review["token"], **options)
            lookup.assert_called_with("anthropic", self.mission.state_dir)
            self.assertEqual(launch.call_args.kwargs["key"], "hosted-secret")
            self.assertEqual(result, {"id": self.session})

    def test_invalid_inputs(self):
        for changes in (dict(title=" "), dict(title="x" * 121), dict(goal="é" * 2049),
                        dict(assignments=["One"]), dict(assignments=["One", " one "]),
                        dict(assignments=["One", "é" * 769]), dict(strategy="workflow"),
                        dict(turns=2), dict(turns=41), dict(minutes=True), dict(minutes=61)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                objective_plan.plan(self.mission, **dict(self.options, **changes))

    def test_maximum_sized_plan(self):
        assignments = [str(index) + "x" * 1535 for index in range(4)]
        review = objective_plan.plan(
            self.mission, **dict(self.options, goal="g" * 4096, assignments=assignments, turns=40, minutes=60)
        )
        self.assertEqual(review["assignments"], assignments)
