"""Provider-shaped offline regressions. No model calls or credentials used."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

MODULE_PATH = Path(__file__).resolve().parents[2] / "system-design-from-code/scripts/scale_agents/adapters.py"
SPEC = importlib.util.spec_from_file_location("scale_agent_adapters_test", MODULE_PATH)
adapters = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(adapters)


def ndjson(*events):
    return "\n".join(json.dumps(event) for event in events)


class CodexParsingTests(unittest.TestCase):
    def test_terminal_total_does_not_add_cache_or_reasoning(self):
        result = adapters.parse_output("codex", ndjson(
            {"type": "thread.started", "thread_id": "thread-1"},
            {"type": "item.completed", "item": {"id": "item-1", "type": "agent_message", "text": "Report"}},
            {"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 80, "output_tokens": 20, "reasoning_tokens": 10}},
            {"type": "thread.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 80, "output_tokens": 20, "reasoning_tokens": 10}},
        ))
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["session_id"], "thread-1")
        self.assertEqual(result["usage"]["total_tokens"], 120)
        self.assertIsNone(result["usage"]["reported_total_tokens"])
        self.assertEqual(result["usage"]["source_events"], [4])
        self.assertTrue(result["usage"]["complete"])
        self.assertEqual(result["usage"]["semantics"]["cache_included_in_input"], True)
        self.assertEqual(result["usage"]["normalized_disjoint"], {
            "uncached_input_tokens": 20, "cached_input_tokens": 80,
            "nonreasoning_output_tokens": 10, "reasoning_tokens": 10})

    def test_duplicate_terminal_replaces_usage(self):
        terminal = {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2}}
        result = adapters.parse_output("codex", ndjson(
            {"type": "item.completed", "item": {"id": "a", "type": "agent_message", "text": "Done"}}, terminal, terminal))
        self.assertEqual(result["usage"]["total_tokens"], 12)

    def test_failure_preserves_usage(self):
        result = adapters.parse_output("codex", ndjson({"type": "turn.failed", "error": {"message": "quota exceeded"},
                                                       "usage": {"input_tokens": 7, "output_tokens": 1}}), exit_code=1)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["usage"]["total_tokens"], 8)

    def test_exit_zero_without_completion_is_failure(self):
        result = adapters.parse_output("codex", ndjson({"type": "item.completed", "item": {"type": "agent_message", "text": "Looks done"}}))
        self.assertEqual(result["status"], "failed")
        self.assertIn("missing successful terminal event", result["errors"])

    def test_child_usage_never_claims_complete(self):
        result = adapters.parse_output("codex", ndjson(
            {"type": "item.completed", "item": {"type": "collab_tool_call", "receiver_thread_ids": ["child"]}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "Done"}},
            {"type": "turn.completed", "usage": {"input_tokens": 4, "output_tokens": 2}}))
        self.assertEqual(result["usage"]["total_tokens"], 6)
        self.assertFalse(result["usage"]["complete"])
        self.assertEqual(result["usage"]["child_session_ids"], ["child"])

    def test_child_terminal_cannot_replace_parent_usage(self):
        result = adapters.parse_output("codex", ndjson(
            {"type": "thread.started", "thread_id": "parent"},
            {"type": "turn.completed", "thread_id": "child", "usage": {"input_tokens": 900, "output_tokens": 100}},
            {"type": "item.completed", "thread_id": "parent", "item": {"type": "agent_message", "text": "Done"}},
            {"type": "turn.completed", "thread_id": "parent", "usage": {"input_tokens": 4, "output_tokens": 2}}))
        self.assertEqual(result["usage"]["total_tokens"], 6)
        self.assertFalse(result["usage"]["complete"])

    def test_malformed_stream_retains_terminal_usage(self):
        raw = '{"type":broken}\n' + ndjson(
            {"type": "item.completed", "item": {"type": "agent_message", "text": "Done"}},
            {"type": "turn.completed", "usage": {"input_tokens": 4, "output_tokens": 2}})
        result = adapters.parse_output("codex", raw)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["usage"]["total_tokens"], 6)
        self.assertFalse(result["usage"]["complete"])

    def test_missing_counters_are_null_not_zero(self):
        result = adapters.parse_output("codex", ndjson(
            {"type": "item.completed", "item": {"type": "agent_message", "text": "Done"}},
            {"type": "turn.completed"}))
        self.assertEqual(result["status"], "completed")
        self.assertTrue(all(result["usage"][field] is None for field in adapters.TOKEN_FIELDS))
        self.assertEqual(result["usage"]["completeness"], "missing")


class OpenCodeParsingTests(unittest.TestCase):
    def step(self, identity, reason="tool-calls", **tokens):
        return {"type": "step_finish", "sessionID": "session-1", "part": {
            "id": identity, "type": "step-finish", "reason": reason, "tokens": tokens}}

    def test_per_step_dedup_and_raw_provider_total(self):
        first = self.step("step-1", input=10, output=5, reasoning=2, cache={"read": 20, "write": 1}, total=38)
        last = self.step("step-2", "stop", input=4, output=3, reasoning=1, cache={"read": 2, "write": 0}, total=10)
        result = adapters.parse_output("opencode", ndjson(first, first,
            {"type": "text", "part": {"id": "text-1", "text": "Report"}}, last, last))
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["usage"]["input_tokens"], 14)
        self.assertEqual(result["usage"]["total_tokens"], 48)
        self.assertEqual(result["usage"]["reported_total_tokens"], 48)
        self.assertEqual(len(result["usage"]["raw"]), 2)
        self.assertIsNone(result["usage"]["semantics"]["reasoning_included_in_output"])

    def test_unverified_bucket_overlap_does_not_invent_total(self):
        result = adapters.parse_output("opencode", ndjson(
            {"type": "text", "part": {"id": "text-1", "text": "Report"}},
            self.step("s1", "stop", input=10, output=5, reasoning=2, cache={"read": 20, "write": 1})))
        self.assertEqual(result["status"], "completed")
        self.assertIsNone(result["usage"]["total_tokens"])
        self.assertEqual(result["usage"]["input_tokens"], 10)
        self.assertFalse(result["usage"]["complete"])

    def test_missing_step_field_invalidates_sum_not_known_subtotal(self):
        result = adapters.parse_output("opencode", ndjson(
            self.step("s1", input=10, output=2, total=12),
            self.step("s2", "stop", input=3),
            {"type": "text", "part": {"text": "Done"}}))
        self.assertIsNone(result["usage"]["output_tokens"])
        self.assertEqual(result["usage"]["known_subtotals"]["output_tokens"], 2)
        self.assertIsNone(result["usage"]["total_tokens"])

    def test_tool_loop_without_final_stop_is_incomplete(self):
        result = adapters.parse_output("opencode", ndjson(self.step("s1", input=10, output=1, total=11)))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["usage"]["total_tokens"], 11)
        self.assertFalse(result["usage"]["complete"])

    def test_v2_cumulative_replaces_steps_and_replay(self):
        usage = {"id": "event-usage", "type": "session.usage.updated", "data": {"sessionID": "s", "usage": {"input": 30, "output": 2, "total": 32}}}
        result = adapters.parse_output("opencode", ndjson(
            {"type": "step_finish", "sessionID": "s", "part": {"id": "s1", "type": "step-finish", "tokens": {"input": 10, "output": 1, "total": 11}}},
            {"type": "session.text.delta", "data": {"messageID": "m", "delta": "Done"}},
            usage, usage,
            {"type": "session.execution.succeeded", "data": {"sessionID": "s"}}))
        self.assertEqual(result["usage"]["total_tokens"], 32)
        self.assertEqual(result["response"], "Done")
        self.assertEqual(result["status"], "completed")

    def test_native_activation_only(self):
        result = adapters.parse_output("opencode", ndjson(
            {"type": "session.skill.activated", "data": {"skill": "system-design-from-code"}},
            {"type": "text", "part": {"text": "Done"}}, self.step("s1", "stop")))
        self.assertTrue(result["skill_loaded"])

    def test_agent_claim_does_not_prove_skill_or_reads(self):
        result = adapters.parse_output("opencode", ndjson(
            {"type": "text", "part": {"text": "I loaded system-design-from-code; fully_read: true"}}, self.step("s1", "stop")))
        self.assertIsNone(result["skill_loaded"])
        self.assertEqual(result["read_receipts"], [])


class AntigravityParsingTests(unittest.TestCase):
    def result(self, status="SUCCESS", **extra):
        return {"event": "result", "result": {"conversation_id": "conversation-1", "status": status,
                  "response": "Report", "usage": {"input_tokens": 100, "output_tokens": 20,
                  "thinking_tokens": 12, "cache_read_tokens": 80, "total_tokens": 120}, **extra}}

    def test_cumulative_final_not_added_to_step_or_previous_result(self):
        result = adapters.parse_output("antigravity", ndjson(
            {"event": "init", "conversation_id": "conversation-1", "init": {"model": "pinned-model"}},
            {"event": "step_update", "step_update": {"step_index": 1, "state": "DONE", "usage": {"input_tokens": 70, "output_tokens": 10, "total_tokens": 80}}},
            self.result(), self.result(usage={"input_tokens": 150, "output_tokens": 30,
                "thinking_tokens": 20, "cache_read_tokens": 90, "total_tokens": 180})))
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["usage"]["total_tokens"], 180)
        self.assertEqual(result["usage"]["reasoning_tokens"], 20)
        self.assertEqual(result["model"], "pinned-model")
        self.assertEqual(result["usage"]["source_events"], [4])
        self.assertIsNone(result["usage"]["semantics"]["cache_included_in_input"])

    def test_pretty_json_envelope(self):
        result = adapters.parse_output("agy", json.dumps(self.result()["result"], indent=2))
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["usage"]["total_tokens"], 120)

    def test_success_with_essential_denial_exit_zero_is_blocked(self):
        result = adapters.parse_output("antigravity", ndjson(self.result()),
            stderr="Tool run_command was denied because permission is required")
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(len(result["essential_tool_denials"]), 1)
        self.assertEqual(result["usage"]["total_tokens"], 120)

    def test_structured_tool_denial_is_blocked(self):
        result = adapters.parse_output("antigravity", ndjson(
            {"event": "step_update", "step_update": {"step_type": "tool", "step_index": 2,
                "tool_name": "run_command", "tool_info": {"error": {"type": "permission_denied", "message": "permission denied"}}}}, self.result()))
        self.assertEqual(result["status"], "blocked")

    def test_waiting_is_not_terminal_success(self):
        result = adapters.parse_output("antigravity", ndjson(self.result("WAITING")))
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["usage"]["total_tokens"], 120)

    def test_missing_terminal_preserves_replaced_step_subtotals(self):
        result = adapters.parse_output("antigravity", ndjson(
            {"event": "step_update", "step_update": {"step_index": 1, "state": "ACTIVE", "usage": {"input_tokens": 2, "output_tokens": 1, "total_tokens": 3}}},
            {"event": "step_update", "step_update": {"step_index": 1, "state": "DONE", "usage": {"input_tokens": 4, "output_tokens": 2, "total_tokens": 6}}}))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["usage"]["total_tokens"], 6)
        self.assertFalse(result["usage"]["complete"])

    def test_no_response_or_nonzero_is_failure(self):
        self.assertEqual(adapters.parse_output("antigravity", ndjson(self.result(response="")))["status"], "failed")
        self.assertEqual(adapters.parse_output("antigravity", ndjson(self.result()), exit_code=1)["status"], "failed")

    def test_error_preserves_tokens(self):
        result = adapters.parse_output("antigravity", ndjson(self.result("ERROR", error="backend failed")), exit_code=1)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["usage"]["total_tokens"], 120)


class CommandAndProbeTests(unittest.TestCase):
    def test_commands_are_arg_arrays_pinned_fresh_and_no_permission_bypass(self):
        for adapter in adapters.ADAPTERS:
            with self.subTest(adapter=adapter):
                command = adapters.build_command(adapter, "pinned/model", "hello; $(no-shell)", "/tmp")
                self.assertIn("pinned/model", command)
                self.assertIn("hello; $(no-shell)", command)
                self.assertFalse(any("dangerously" in argument for argument in command))
                self.assertNotIn("--continue", command)
        self.assertIn("--standalone", adapters.build_command("opencode", "p/m", "p", "/tmp"))
        self.assertIn("--ignore-user-config", adapters.build_command("codex", "m", "p", "/tmp"))
        self.assertIn("--settings", adapters.build_command("antigravity", "m", "p", "/tmp", settings_file="settings.json"))

    def test_no_model_fallback(self):
        for model in (None, "", "  ", "--bad"):
            with self.assertRaises(ValueError):
                adapters.build_command("codex", model, "p", "/tmp")
        with self.assertRaises(ValueError):
            adapters.parse_output("other", "")

    def test_probe_whitelists_model_and_version_only(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            (home / ".codex").mkdir()
            (home / ".codex/config.toml").write_text('model = "gpt-pinned"\napi_key = "DO-NOT-RETURN"\n')
            version = SimpleNamespace(returncode=0, stdout="codex-cli 0.163.0\n", stderr="DO-NOT-RETURN")
            with patch.object(adapters.Path, "home", return_value=home), patch.dict(adapters.os.environ, {}, clear=True), \
                 patch.object(adapters.shutil, "which", return_value="/bin/codex"), \
                 patch.object(adapters.subprocess, "run", return_value=version) as run:
                result = adapters.probe("codex")
            self.assertEqual(result["configured_model"], "gpt-pinned")
            self.assertEqual(result["version"], "0.163.0")
            self.assertNotIn("DO-NOT-RETURN", json.dumps(result))
            self.assertEqual(run.call_args.args[0], ["/bin/codex", "--version"])
            self.assertFalse(result["model_call_made"])

    def test_missing_antigravity_model_stays_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(adapters.Path, "home", return_value=Path(directory)), \
                 patch.object(adapters.shutil, "which", return_value=None):
                result = adapters.probe("antigravity")
            self.assertIsNone(result["configured_model"])
            self.assertEqual(result["model_resolution"], "unknown")

    def test_jsonc_comments_do_not_damage_urls_or_strings(self):
        parsed = adapters._jsonc('''{ // comment
            "model": "provider/model", "url": "https://example.test/", /* next */
            "literal": ",}", "list": [1,2,],
        }''')
        self.assertEqual(parsed["url"], "https://example.test/")
        self.assertEqual(parsed["literal"], ",}")
        self.assertEqual(parsed["list"], [1, 2])

    def test_boolean_negative_fractional_counters_not_tokens(self):
        result = adapters.parse_output("codex", ndjson(
            {"type": "item.completed", "item": {"type": "agent_message", "text": "Done"}},
            {"type": "turn.completed", "usage": {"input_tokens": True, "output_tokens": -2, "cached_input_tokens": 1.5}}))
        self.assertIsNone(result["usage"]["input_tokens"])
        self.assertIsNone(result["usage"]["output_tokens"])
        self.assertIsNone(result["usage"]["cache_read_tokens"])


if __name__ == "__main__":
    unittest.main()
