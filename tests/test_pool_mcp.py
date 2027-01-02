"""Tests for the project-bound MCP connection with stub preview and tasks."""
import hashlib
import io
import json
import sys
import types
import unittest
from unittest import mock

from kazeni import pool_mcp


TOOL = "kazeni_pool_preview"


def request(method, **params):
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}


class PoolMcpTests(unittest.TestCase):
    def setUp(self):
        self.mission = object()
        self.preview = mock.Mock(return_value={
            "decision": "remote", "worker": "worker-1", "reason": "https://private.example",
            "commit": "a" * 40, "dirty": True, "repo": "/private/repo", "model": "private-model",
            "local": {"available": 0, "reason": "/private/state"},
            "workers": [
                {"worker": "worker-1", "available": 2, "eligible": True, "age_s": 1.5,
                 "reason": "Worker capacity available", "pin": "private-pin"},
                {"worker": "worker-2", "available": 0, "eligible": False, "age_s": 3,
                 "reason": "arbitrary private worker error", "endpoint": "https://private.example"},
                {"worker": "/private/worker", "available": "/private/count", "eligible": False,
                 "age_s": float("inf"), "reason": "Worker capacity is stale"},
            ],
        })
        stub = types.ModuleType("kazeni.compute_pool")
        stub.preview = self.preview
        patch = mock.patch.dict(sys.modules, {"kazeni.compute_pool": stub})
        patch.start()
        self.addCleanup(patch.stop)

    def serve(self, *messages, tasks=False):
        stream = io.BytesIO(b"".join(
            (message if isinstance(message, bytes) else json.dumps(message).encode()) + b"\n"
            for message in messages
        ))
        output = io.BytesIO()
        pool_mcp.serve_stdio(self.mission, stream, output, tasks=tasks)
        return [json.loads(line) for line in output.getvalue().splitlines()]

    def test_discovery_only_advertises_read_only_preview(self):
        init, listed = self.serve(request("initialize"), request("tools/list"))
        self.assertIn("tools", init["result"]["capabilities"])
        tool, = listed["result"]["tools"]
        self.assertEqual(tool["name"], TOOL)
        self.assertTrue(tool["annotations"]["readOnlyHint"])
        self.assertEqual(tool["inputSchema"]["properties"], {})
        self.assertFalse(tool["inputSchema"]["additionalProperties"])
        self.preview.assert_not_called()

    def test_preview_uses_bound_mission_and_returns_only_safe_fields(self):
        response, = self.serve(request("tools/call", name=TOOL, arguments={}))
        self.preview.assert_called_once_with(self.mission)
        result = response["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"], {
            "decision": "remote", "worker": "worker-1", "reason": "Worker capacity available",
            "commit": "a" * 40, "dirty": True, "local": {"available": 0},
            "workers": [
                {"worker": "worker-1", "available": 2, "eligible": True, "age_s": 1.5,
                 "reason": "Worker capacity available"},
                {"worker": "worker-2", "available": 0, "eligible": False, "age_s": 3,
                 "reason": "Worker is ineligible"},
                {"worker": None, "available": None, "eligible": False, "age_s": None,
                 "reason": "Worker capacity is stale"},
            ],
        })
        self.assertEqual(json.loads(result["content"][0]["text"]), result["structuredContent"])

    def test_arguments_and_other_operations_are_rejected(self):
        for arguments in ({"repo": "/elsewhere"}, {"peer": "worker-2"}, {"state": "/elsewhere"},
                          {"allow_dirty": True}, {"policy": "changed"}, [], "", 0, False, None):
            with self.subTest(arguments=arguments):
                response, = self.serve(request("tools/call", name=TOOL, arguments=arguments))
                self.assertTrue(response["result"]["isError"])
        response, = self.serve(request("tools/call", name=TOOL, repo="/elsewhere"))
        self.assertTrue(response["result"]["isError"])
        for name in ("submit_task", "kazeni_pool_submit", "kazeni_pool_cancel", []):
            response, = self.serve(request("tools/call", name=name))
            self.assertEqual(response["error"]["code"], -32602)
        self.preview.assert_not_called()

    def test_malformed_messages_leave_the_connection_usable(self):
        invalid_params = dict(request("tools/call"), params=[])
        invalid_id = dict(request("tools/call", name=TOOL), id=True)
        notification = {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": TOOL}}
        responses = self.serve(b"{", b"\xff", [], invalid_params, invalid_id, notification,
                               request("ping"))
        self.assertEqual([r["error"]["code"] for r in responses[:-1]],
                         [-32700, -32700, -32600, -32602, -32600])
        self.assertEqual(responses[-1]["result"], {})
        self.preview.assert_not_called()

    def test_errors_are_generic(self):
        self.preview.side_effect = PermissionError("/private/state https://private.example")
        with self.assertNoLogs("kazeni.mcp"):
            response, = self.serve(request("tools/call", name=TOOL))
        self.assertEqual(response["result"], {
            "isError": True, "content": [{"type": "text", "text": "Pool preview unavailable"}],
        })

    def task_backend(self):
        backend = mock.Mock()
        patch = mock.patch("kazeni.pool_jobs", backend, create=True)
        patch.start()
        self.addCleanup(patch.stop)
        return backend

    def test_explicit_task_tools_use_only_the_bound_mission(self):
        backend = self.task_backend()
        request_id, commit = "1" * 32, "a" * 40
        record = dict(id=request_id, commit=commit, state="queued", worker="worker-1",
                      reason="https://private.example", local_reason="Local scheduler state unavailable",
                      title="Review files", created_at=100.25, deadline=200, position=1, task=None,
                      prompt="private prompt", credential="private key")
        backend.submit.return_value = backend.status.return_value = backend.cancel.return_value = record
        backend.records.return_value = [record]
        listed, submitted, status, records, cancelled = self.serve(
            request("tools/list"),
            request("tools/call", name="kazeni_pool_submit", arguments=dict(
                request_id=request_id, commit=commit, prompt="Review ‘files’", title="Review files",
                local_only=True, gpu_policy="require", min_vram_mib=1024, timeout=300)),
            request("tools/call", name="kazeni_pool_status", arguments=dict(request_id=request_id)),
            request("tools/call", name="kazeni_pool_list"),
            request("tools/call", name="kazeni_pool_cancel", arguments=dict(request_id=request_id)),
            tasks=True,
        )
        tools = {tool["name"]: tool for tool in listed["result"]["tools"]}
        self.assertEqual(set(tools), {TOOL, "kazeni_pool_submit", "kazeni_pool_status", "kazeni_pool_list",
                                      "kazeni_pool_cancel", "kazeni_pool_patch"})
        submit_schema = tools["kazeni_pool_submit"]["inputSchema"]
        self.assertEqual(set(submit_schema["required"]), {"request_id", "commit", "prompt"})
        self.assertFalse(submit_schema["properties"]["committed_only"]["default"])
        backend.submit.assert_called_once_with(self.mission, request_id, "Review ‘files’", commit=commit,
                                               title="Review files", local_only=True, gpu_policy="require",
                                               min_vram_mib=1024, timeout=300)
        backend.status.assert_called_once_with(self.mission, request_id)
        backend.records.assert_called_once_with(self.mission)
        backend.cancel.assert_called_once_with(self.mission, request_id)
        expected = {key: value for key, value in record.items() if key not in {"prompt", "credential"}}
        expected["reason"] = "Waiting for pool capacity"
        for reply in (submitted, status, cancelled):
            self.assertEqual(reply["result"]["structuredContent"], expected)
        self.assertEqual(records["result"]["structuredContent"], {"tasks": [expected]})

    def test_only_valid_contact_times_cross_the_connection(self):
        record = dict(id="1" * 32, commit="a" * 40, state="checking", worker="builder")
        self.assertEqual(pool_mcp._record(dict(record, last_worker_reply_at=123.5))["last_worker_reply_at"], 123.5)
        for value in (None, float("inf"), -1, True, "private text"):
            self.assertNotIn("last_worker_reply_at", pool_mcp._record(dict(record, last_worker_reply_at=value)))

    def test_task_arguments_cannot_select_project_worker_or_configuration(self):
        backend = self.task_backend()
        base = dict(request_id="1" * 32, commit="a" * 40, prompt="Review files")
        malformed = ({"repo": "/other"}, {"worker": "other"}, {"model": "other"}, {"allow_dirty": True},
                     {"request_id": "F" * 32}, {"commit": "HEAD"}, {"prompt": "\ud800"},
                     {"prompt": "é" * 8193}, {"committed_only": "true"}, {"local_only": 1},
                     {"timeout": True}, {"gpu_policy": "any", "min_vram_mib": 1024})
        for bad in malformed:
            with self.subTest(field=next(iter(bad))):
                response, = self.serve(request("tools/call", name="kazeni_pool_submit", arguments=base | bad),
                                       tasks=True)
                self.assertTrue(response["result"]["isError"])
        response, = self.serve(request("tools/call", name="kazeni_pool_submit", arguments={}), tasks=True)
        self.assertTrue(response["result"]["isError"])
        backend.submit.assert_not_called()

    def test_patch_returns_verified_fields_with_stale_flag(self):
        backend = self.task_backend()
        request_id = "1" * 32
        patch = "+line\n+" + "\t" * (512 * 1024 - 8) + "\n"
        expected = dict(id=request_id, commit="a" * 40, worker="local", patch=patch, stale=True,
                        size=len(patch.encode()), sha256=hashlib.sha256(patch.encode()).hexdigest())
        backend.patch.return_value = dict(expected, path="/private/patch")
        response, = self.serve(request("tools/call", name="kazeni_pool_patch", arguments=dict(request_id=request_id)),
                               tasks=True)
        backend.patch.assert_called_once_with(self.mission, request_id)
        result = response["result"]
        self.assertEqual(result["structuredContent"], expected)
        self.assertEqual(json.loads(result["content"][0]["text"]), expected)

    def test_task_errors_do_not_echo_internal_or_peer_errors(self):
        backend = self.task_backend()
        backend.status.side_effect = ValueError("worker error with key=private")
        with self.assertNoLogs("kazeni.mcp"):
            response, = self.serve(request("tools/call", name="kazeni_pool_status",
                                           arguments=dict(request_id="1" * 32)), tasks=True)
        self.assertEqual(response["result"], {
            "isError": True, "content": [{"type": "text", "text": "Pool task operation unavailable"}],
        })

    def test_submit_relays_dirty_checkout_acknowledgement_only_when_supplied(self):
        backend = self.task_backend()
        args = dict(request_id="1" * 32, commit="a" * 40, prompt="Review files")
        reason = "Review uncommitted changes before submitting a task"
        backend.submit.side_effect = [ValueError(reason), dict(id=args["request_id"], commit=args["commit"],
                                                                state="queued", reason="Waiting for placement")]
        blocked, accepted = self.serve(
            request("tools/call", name="kazeni_pool_submit", arguments=args),
            request("tools/call", name="kazeni_pool_submit", arguments=args | {"committed_only": True}),
            tasks=True,
        )
        self.assertEqual(blocked["result"]["content"][0]["text"], reason)
        self.assertEqual(accepted["result"]["structuredContent"]["reason"], "Waiting for placement")
        self.assertEqual(backend.submit.call_args_list, [
            mock.call(self.mission, args["request_id"], args["prompt"], commit=args["commit"]),
            mock.call(self.mission, args["request_id"], args["prompt"], commit=args["commit"], committed_only=True),
        ])
