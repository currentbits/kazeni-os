"""Studio model selection and reviewed launches without provider requests."""
import unittest
from unittest.mock import Mock, patch

from kazeni import providers, remote_models
from tests.test_studio_patch import PatchRepo


class RemoteModels(PatchRepo):
    def setUp(self):
        super().setUp()
        self.options = dict(provider="anthropic", model="selected", endpoint=None,
                            prompt="Review this project. ", title="", turns=2, minutes=5)

    def test_validate_endpoints(self):
        self.assertEqual(remote_models.validate("local", "selected"), providers.DEFAULT_ENDPOINT)
        self.assertEqual(remote_models.validate("local", "selected", "http://localhost:9000/v1/"),
                         "http://127.0.0.1:9000/v1")
        self.assertIsNone(remote_models.validate("openai", "selected"))
        for provider, endpoint in (("local", "https://example.org/v1"), ("anthropic", ""),
                                   ("openai", providers.DEFAULT_ENDPOINT), ("peer", None)):
            with self.subTest(provider=provider, endpoint=endpoint), self.assertRaises(ValueError):
                remote_models.validate(provider, "selected", endpoint)

    def test_hosted_launch_looks_up_key_after_review_and_filters_output(self):
        launch = Mock(return_value=dict(id="task", key="secret", internal="private"))
        with patch.object(self.mission, "launch_agent", launch), \
                patch("kazeni.remote_models.vault.lookup", return_value="secret") as lookup:
            review = remote_models.plan(self.mission, **self.options)
            lookup.assert_not_called()
            self.assertEqual(set(review), {"commit", "provider", "model", "token"})
            for changes in (dict(provider="openai"), dict(model="other"), dict(prompt="Review this project."),
                            dict(title="New title"), dict(turns=3), dict(minutes=6)):
                with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "Review it again"):
                    remote_models.launch(self.mission, **dict(self.options, **changes), reviewed=review["token"])
            lookup.assert_not_called()
            self.assertEqual(remote_models.launch(self.mission, **self.options, reviewed=review["token"]),
                             {"id": "task"})
            lookup.assert_called_once_with("anthropic", self.mission.state_dir)
            launch.assert_called_once_with(provider="anthropic", model="selected",
                                           prompt=self.options["prompt"], title="", limit=2, lease=300,
                                           expected_commit=review["commit"], chat=True, key="secret")

    def test_changed_commit_and_missing_key_block_launch(self):
        review = remote_models.plan(self.mission, **self.options)
        with patch.object(self.mission, "launch_agent") as launch, \
                patch("kazeni.remote_models.vault.lookup", return_value="") as lookup:
            with patch("kazeni.remote_models.ci.revision", return_value="a" * 40):
                with self.assertRaisesRegex(ValueError, "Review it again"):
                    remote_models.launch(self.mission, **self.options, reviewed=review["token"])
            lookup.assert_not_called()
            with self.assertRaisesRegex(ValueError, "owner vault"):
                remote_models.launch(self.mission, **self.options, reviewed=review["token"])
            launch.assert_not_called()

    def test_local_launch_preserves_studio_settings_and_bypasses_vault(self):
        options = dict(self.options, provider="local", endpoint="http://localhost:9000/v1/")
        with patch.object(self.mission, "launch_agent", return_value={"id": "task"}) as launch, \
                patch("kazeni.remote_models.vault.lookup") as lookup:
            review = remote_models.plan(self.mission, **options)
            self.assertEqual(remote_models.launch(self.mission, **options, reviewed=review["token"]),
                             {"id": "task"})
            self.assertEqual(launch.call_args.kwargs["endpoint"], "http://127.0.0.1:9000/v1")
            self.assertEqual(launch.call_args.kwargs["prompt"], self.options["prompt"].strip())
            self.assertIs(launch.call_args.kwargs["stream"], True)
            lookup.assert_not_called()

    def test_hosted_plan_requires_owner_and_valid_limits(self):
        for changes in (dict(turns=True), dict(minutes=61), dict(title="\0"), dict(prompt=" ")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                remote_models.plan(self.mission, **dict(self.options, **changes))
        with patch.object(self.mission._owner, "task_id", "guest"):
            with self.assertRaises(PermissionError):
                remote_models.plan(self.mission, **self.options)


if __name__ == "__main__":
    unittest.main()
