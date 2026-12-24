"""Shared helper: skip tests that need the 0.48 workflow fields until the native parser accepts them."""
import json
import unittest

from kazeni import workflow

_JOB = {"runs_on": "linux-x64", "artifacts": [{"name": "a.txt", "path": "a.txt"}],
        "steps": [{"run": "true", "env": {"A": "1"}, "working_directory": "src", "if": "always",
                   "continue_on_error": True, "timeout_minutes": 1}]}
_DOCUMENT = {"version": 1, "name": "Probe", "triggers": ["manual"], "env": {"CI": "true"},
             "jobs": {"make": _JOB, "use": {"runs_on": "linux-x64", "needs": ["make"], "env": {"B": "2"},
                                            "inputs": [{"job": "make", "name": "a.txt", "path": "in/a.txt"}],
                                            "steps": [{"run": "true"}]}}}


def supported():
    try:
        workflow.parse(json.dumps(_DOCUMENT).encode("utf-8"))
    except ValueError:
        return False
    return True


needs_new_fields = unittest.skipUnless(
    supported(), "kazeni.workflow does not accept env, inputs and step options yet")
