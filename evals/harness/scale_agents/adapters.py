"""Read-only CLI discovery and conservative, versioned provider event parsers.

This module does not execute model calls. ``build_command`` only returns argv;
its caller must supply cwd, an isolated environment, deadlines and raw logging.
Token fields preserve provider counters. Unknown overlap semantics never justify
adding cache/reasoning tokens to input/output or a provider-reported total.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any

PARSER_VERSION = "scale-agents-adapters/1"
TOKEN_FIELDS = ("input_tokens", "output_tokens", "reasoning_tokens",
                "cache_read_tokens", "cache_write_tokens", "total_tokens",
                "reported_total_tokens")
ADAPTERS = ("codex", "opencode", "antigravity")
# Whether a file read through the CLI's native tools leaves the file's content in the event stream,
# so the harness can prove a whole-file read. Antigravity's read_file/view_file events carry only a
# size summary ("Read N bytes"), so its reads cannot be verified in either arm.
READ_VERIFIABLE = {"codex": True, "opencode": True, "antigravity": False}
_BLOCKERS = re.compile(r"authentication required|not authenticated|unauthorized|invalid api.key|"
                       r"quota|rate.limit|insufficient.credits|usage.limit|permission.denied|"
                       r"tool.{0,60}denied|denied.{0,60}tool|waiting.for.input", re.I)
_DENIALS = re.compile(r"permission.denied|permission.{0,30}(?:required|rejected)|"
                      r"soft.denied|(?:tool|command|read_file|run_command).{0,80}denied|"
                      r"denied.{0,80}(?:tool|command|read_file|run_command)", re.I)


def _adapter(value: str) -> str:
    value = {"agy": "antigravity"}.get(value, value)
    if value not in ADAPTERS:
        raise ValueError("adapter must be codex, opencode, or antigravity")
    return value


def read_verifiable(adapter: str) -> bool:
    return READ_VERIFIABLE[_adapter(adapter)]


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _number(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _first(data: dict, *names: str) -> Any:
    for name in names:
        if name in data:
            return data[name]
    return None


def _message(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("message", "error", "data"):
            if key in value:
                message = _message(value[key])
                if message:
                    return message
        return json.dumps(value, sort_keys=True)
    return "" if value is None else str(value)


def _events(raw: str) -> tuple[list[tuple[int, dict]], list[str]]:
    # Also accept the single pretty-printed Antigravity JSON envelope.
    try:
        whole = json.loads(raw)
        if isinstance(whole, dict):
            return [(1, whole)], []
    except (ValueError, TypeError):
        pass
    events, errors = [], []
    for line_number, line in enumerate(raw.splitlines(), 1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError("event is not an object")
            events.append((line_number, event))
        except ValueError:
            errors.append(f"malformed JSON event at stdout line {line_number}")
    return events, errors


def _counter(adapter: str, payload: dict, line: int, scope: str) -> dict:
    cache = _dict(payload.get("cache"))
    counters = {field: None for field in TOKEN_FIELDS}
    counters.update({
        "input_tokens": _number(_first(payload, "input_tokens", "input", "inputTokens")),
        "output_tokens": _number(_first(payload, "output_tokens", "output", "outputTokens")),
        "reasoning_tokens": _number(_first(payload, "reasoning_tokens", "reasoning_output_tokens", "thinking_tokens", "reasoning")),
        "cache_read_tokens": _number(_first(payload, "cached_input_tokens", "cache_read_tokens", "cacheReadTokens")),
        "cache_write_tokens": _number(_first(payload, "cache_write_tokens", "cache_write_input_tokens", "cache_creation_input_tokens", "cacheWriteTokens")),
        "reported_total_tokens": _number(_first(payload, "total_tokens", "total", "totalTokens")),
    })
    if counters["cache_read_tokens"] is None:
        counters["cache_read_tokens"] = _number(cache.get("read"))
    if counters["cache_write_tokens"] is None:
        counters["cache_write_tokens"] = _number(cache.get("write"))
    # Codex's cached input is a subset of input. Reasoning is a subset of
    # output; neither is an extra term. Other adapters' unverified bucket
    # relationships stay unknown, even if their arithmetic looks plausible.
    if counters["reported_total_tokens"] is not None:
        counters["total_tokens"] = counters["reported_total_tokens"]
    elif adapter == "codex" and all(counters[k] is not None for k in ("input_tokens", "output_tokens")):
        counters["total_tokens"] = counters["input_tokens"] + counters["output_tokens"]
    return {"counters": counters, "source_line": line, "scope": scope, "raw": payload}


def _usage(adapter: str, selected: list[dict], children: list[str], terminal: bool,
           malformed: bool) -> dict:
    usage = {field: None for field in TOKEN_FIELDS}
    if selected:
        for field in TOKEN_FIELDS:
            values = [entry["counters"][field] for entry in selected]
            # Missing fields cannot become zero while summing known steps.
            usage[field] = sum(values) if all(value is not None for value in values) else None
    known_subtotals = {}
    for field in TOKEN_FIELDS:
        values = [entry["counters"][field] for entry in selected if entry["counters"][field] is not None]
        known_subtotals[field] = sum(values) if values else None
    complete = bool(selected) and terminal and not malformed and not children and usage["total_tokens"] is not None
    usage.update({
        "parser_version": PARSER_VERSION,
        "raw": [{"source_line": entry["source_line"], "scope": entry["scope"], "fields": entry["raw"]} for entry in selected],
        "source_events": [entry["source_line"] for entry in selected],
        "semantics": {
            "scope": selected[0]["scope"] if selected and len({entry["scope"] for entry in selected}) == 1 else "unknown",
            "cache_included_in_input": True if adapter == "codex" else None,
            "reasoning_included_in_output": True if adapter == "codex" else None,
            "total_basis": "provider_reported" if usage["reported_total_tokens"] is not None else
                           "input_plus_output" if usage["total_tokens"] is not None else "unknown",
            "disjoint_buckets_verified": adapter == "codex",
        },
        "complete": complete,
        "completeness": "complete_total" if complete else "known_subtotal" if selected else "missing",
        "known_subtotals": known_subtotals,
        "child_usage_inclusion": "unknown" if children else "no_child_observed",
        "child_session_ids": children,
    })
    # These are separately named disjoint buckets, not extra summands to total.
    # Keep unavailable values null even when a provider normally omits zeros.
    disjoint = {"uncached_input_tokens": None, "cached_input_tokens": None,
                "nonreasoning_output_tokens": None, "reasoning_tokens": None}
    if adapter == "codex":
        inp, cache = usage["input_tokens"], usage["cache_read_tokens"]
        out, reasoning = usage["output_tokens"], usage["reasoning_tokens"]
        if inp is not None and cache is not None and cache <= inp:
            disjoint["uncached_input_tokens"] = inp - cache
            disjoint["cached_input_tokens"] = cache
        if out is not None and reasoning is not None and reasoning <= out:
            disjoint["nonreasoning_output_tokens"] = out - reasoning
            disjoint["reasoning_tokens"] = reasoning
    usage["normalized_disjoint"] = disjoint
    return usage


def parse_output(adapter: str, raw: str, stderr: str = "", exit_code: int = 0) -> dict:
    """Parse retained native stdout; no agent-written usage claims are trusted.

    A terminal success event, nonempty response, clean stream, and process
    success are required. Artifact validation remains the caller's job. Raw
    provider totals are never combined with step totals for the same call.
    """
    adapter = _adapter(adapter)
    events, errors = _events(raw)
    result = {"status": "failed", "response": "", "model": None, "session_id": None,
              "errors": errors, "essential_tool_denials": [], "read_receipts": [],
              "skill_loaded": None, "parser_version": PARSER_VERSION,
              "terminal_status": None, "failure_category": None}
    terminal = False
    terminal_failure = False
    responses: dict[str, str] = {}
    steps: dict[str, dict] = {}
    cumulative: dict | None = None
    children: list[str] = []
    seen_events: set[str] = set()
    for line, event in events:
        event_type = str(event.get("type", event.get("event", "")))
        data = _dict(event.get("data"))
        # Identical durable event IDs are replay, not another charged call.
        event_id = event.get("id")
        if event_id is not None:
            identity = str(event_id)
            if identity in seen_events:
                continue
            seen_events.add(identity)
        sid = _first(event, "thread_id", "sessionID", "session_id", "conversation_id") or _first(data, "sessionID", "session_id")
        if sid:
            if result["session_id"] is None:
                result["session_id"] = str(sid)
            elif str(sid) != result["session_id"] and str(sid) not in children:
                children.append(str(sid))
            if str(sid) != result["session_id"]:
                # Nested streams must not replace or be added to parent usage.
                continue
        model = event.get("model") or data.get("model")
        if isinstance(model, str):
            result["model"] = model
        elif isinstance(model, dict):
            mid = model.get("modelID") or model.get("id")
            provider = model.get("providerID")
            if mid:
                result["model"] = f"{provider}/{mid}" if provider else mid
        if event_type in ("skill.activated", "session.skill.activated"):
            skill = _first(data, "skill", "name", "id") or event.get("name")
            if "system-design-from-code" in str(skill):
                result["skill_loaded"] = True
        if adapter == "codex":
            item = _dict(event.get("item"))
            if event_type == "item.completed" and item.get("type") == "agent_message":
                responses[str(item.get("id", line))] = str(item.get("text", ""))
            if event_type in ("thread.completed", "turn.completed"):
                terminal = True
                result["terminal_status"] = event_type
                payload = _dict(event.get("usage"))
                if payload:
                    # Fresh commands execute one turn. A thread terminal is
                    # authoritative over that turn's copy of the same usage.
                    if event_type == "thread.completed" or cumulative is None or cumulative["scope"] != "invocation":
                        cumulative = _counter(adapter, payload, line, "invocation" if event_type == "thread.completed" else "turn")
            if event_type in ("error", "turn.failed", "thread.failed"):
                terminal_failure = True
                result["terminal_status"] = event_type
                errors.append(_message(event.get("error") or event.get("message") or event_type))
                if _dict(event.get("usage")):
                    cumulative = _counter(adapter, event["usage"], line, "turn")
            if item.get("type") in ("collab_tool_call", "agent_spawn", "spawn_agent"):
                child_ids = item.get("receiver_thread_ids", [])
                children.extend(str(child) for child in child_ids if str(child) not in children)
                if not child_ids and "unknown" not in children:
                    children.append("unknown")
            tool_error = _message(item.get("error"))
            if tool_error and _DENIALS.search(tool_error):
                result["essential_tool_denials"].append({"source_line": line, "message": tool_error})
        elif adapter == "opencode":
            part = _dict(event.get("part"))
            part_type = part.get("type")
            if event_type == "text" or part_type == "text":
                responses[str(part.get("id", line))] = str(part.get("text", event.get("text", "")))
            if event_type == "session.text.delta":
                key = str(data.get("messageID", "v2"))
                responses[key] = responses.get(key, "") + str(data.get("delta", data.get("text", "")))
            if event_type == "session.text.ended" and isinstance(data.get("text"), str):
                responses[str(data.get("messageID", "v2"))] = data["text"]
            if event_type == "step_finish" or part_type in ("step-finish", "step_finish"):
                payload = _dict(part.get("tokens"))
                if payload:
                    key = str(part.get("id") or event_id or json.dumps(part, sort_keys=True))
                    steps[key] = _counter(adapter, payload, line, "per_step")
                reason = part.get("reason", event.get("reason"))
                if reason in ("stop", "end_turn", "finished"):
                    terminal = True
                    result["terminal_status"] = str(reason)
                elif reason in ("length", "max_tokens"):
                    terminal_failure = True
                    errors.append("model output reached its token limit")
            if event_type in ("session.usage.updated", "session.usage.recorded"):
                payload = _dict(data.get("usage") or data.get("tokens"))
                if payload:
                    if event_type == "session.usage.updated":
                        cumulative = _counter(adapter, payload, line, "session_cumulative")
                    else:
                        steps[str(data.get("id") or event_id or line)] = _counter(adapter, payload, line, "per_step")
            if event_type in ("session.execution.succeeded", "session.completed"):
                terminal = True
                result["terminal_status"] = event_type
                if isinstance(data.get("response"), str):
                    responses["final"] = data["response"]
            if event_type in ("error", "session.error", "session.execution.failed", "session.execution.interrupted"):
                terminal_failure = True
                result["terminal_status"] = event_type
                errors.append(_message(event.get("error") or data.get("error") or data.get("message") or event_type))
            state = _dict(part.get("state"))
            tool_error = _message(state.get("error"))
            if event_type == "session.tool.failed":
                tool_error = tool_error or _message(data.get("error"))
            if tool_error and _DENIALS.search(tool_error):
                result["essential_tool_denials"].append({"source_line": line, "message": tool_error})
            if part.get("tool") in ("task", "agent", "spawn_agent") and state.get("status") == "completed":
                children.append(str(_dict(state.get("metadata")).get("sessionId", "unknown")))
        else:
            payload = _dict(event.get("result")) if event_type == "result" else event if "status" in event and "response" in event else {}
            init = _dict(event.get("init"))
            if isinstance(init.get("model"), str):
                result["model"] = init["model"]
            step = _dict(event.get("step_update"))
            if _dict(step.get("usage")):
                # Updates for a step replace that step's counters. These are
                # retained only as a known subtotal if no terminal usage exists.
                steps[str(step.get("step_index", line))] = _counter(adapter, step["usage"], line, "per_step")
            if step.get("step_type") == "agent_response" and step.get("text_delta"):
                key = str(step.get("step_index", line))
                responses[key] = responses.get(key, "") + str(step["text_delta"])
            if payload:
                payload_sid = payload.get("conversation_id")
                if payload_sid and result["session_id"] and payload_sid != result["session_id"]:
                    if payload_sid not in children:
                        children.append(payload_sid)
                    continue
                terminal_status = str(payload.get("status", "UNKNOWN")).upper()
                result["terminal_status"] = terminal_status
                terminal = terminal_status == "SUCCESS"
                terminal_failure = not terminal
                result["session_id"] = payload.get("conversation_id", result["session_id"])
                result["response"] = str(payload.get("response", ""))
                if payload.get("error"):
                    errors.append(_message(payload["error"]))
                result["denied_actions"] = payload.get("denied_actions") or []
                if terminal_failure and not payload.get("error"):
                    errors.append(f"Antigravity terminal status {terminal_status}")
                if _dict(payload.get("usage")):
                    cumulative = _counter(adapter, payload["usage"], line, "session_cumulative")
            tool = _dict(step.get("tool_info"))
            tool_error = _message(tool.get("error"))
            output = tool.get("output", "")
            launch_denied = (step.get("tool_name") == "run_command" and isinstance(output, str)
                             and re.search(r"Command failed to run: fork/exec [^\n]+: operation not permitted", output))
            if launch_denied or (tool_error and _DENIALS.search(tool_error)):
                result["essential_tool_denials"].append({"source_line": line, "tool": step.get("tool_name"),
                                                       "parameters": tool.get("parameters"), "message": tool_error or output})
            for child in _dict(step.get("subagent_info")).get("subagents", []):
                children.append(str(_dict(child).get("conversation_id", "unknown")))
    if not result["response"]:
        result["response"] = "\n".join(responses.values())
    for line_number, line in enumerate(stderr.splitlines(), 1):
        if _DENIALS.search(line):
            result["essential_tool_denials"].append({"stderr_line": line_number, "message": line})
    # Tool errors outside terminal events still invalidate evidence acquisition.
    blocked_text = "\n".join(errors + [stderr])
    blocked = bool(_BLOCKERS.search(blocked_text)) or bool(result["essential_tool_denials"]) or result["terminal_status"] == "WAITING"
    if exit_code != 0:
        errors.append(f"process exited with code {exit_code}")
    if not terminal and not terminal_failure:
        errors.append("missing successful terminal event")
    if terminal and not result["response"].strip():
        errors.append("successful terminal event without response")
    malformed = any(error.startswith("malformed JSON") for error in errors)
    if blocked:
        result["status"] = "blocked"
        result["failure_category"] = "essential_tool_denial" if result["essential_tool_denials"] else "authentication_quota_or_input"
    elif terminal and not terminal_failure and exit_code == 0 and not errors and result["response"].strip():
        result["status"] = "completed"
    else:
        result["failure_category"] = "malformed_stream" if malformed else "provider_or_incomplete_output"
    result["usage"] = _usage(adapter, [cumulative] if cumulative else list(steps.values()),
                              sorted(set(children)), terminal or terminal_failure, malformed)
    return result


def build_command(adapter: str, model: str, prompt: str, workspace: str | Path,
                  output_file: str | Path | None = None, settings_file: str | Path | None = None,
                  agent_name: str | None = None,
                  disabled_skill_paths: list[str] | tuple[str, ...] = (),
                  writable: bool = False) -> list[str]:
    """Return a fresh-session command, requiring an explicit pinned model.

    OpenCode configuration uses OPENCODE_CONFIG in the caller's environment.
    Codex isolation additionally requires caller-verified skill/MCP/hook discovery
    (``codex debug prompt-input`` with the same overrides shows model-visible skills).
    Antigravity plan mode alone is not a read-only guarantee; use scoped settings.
    """
    adapter = _adapter(adapter)
    if not isinstance(model, str) or not model.strip() or model.startswith("-"):
        raise ValueError("an explicit pinned model is required")
    if adapter == "codex":
        command = ["codex", "exec", "--json", "--ignore-user-config", "--ignore-rules", "--ephemeral",
                   "--sandbox", "workspace-write" if writable else "read-only", "--model", model, "--cd", str(Path(workspace).resolve()),
                   "--skip-git-repo-check", "-c", "approval_policy=\"never\"", "-c", "features.multi_agent=false",
                   *codex_isolation_args(disabled_skill_paths)]
        if settings_file is not None:
            raise ValueError("Codex has no settings-file flag; use an isolated CODEX_HOME")
        if agent_name:
            raise ValueError("Codex exec does not support an agent-name flag")
        if output_file is not None:
            command.extend(["--output-last-message", str(output_file)])
        command.extend(["--", prompt])
        return command
    if adapter == "opencode":
        command = ["opencode", "--standalone", "run", "--format", "json", "--model", model]
        if agent_name:
            command.extend(["--agent", agent_name])
        # There is deliberately no invented --settings or --cwd flag.
        # The caller may pass settings_file through OPENCODE_CONFIG.
        command.extend(["--", prompt])
        return command
    # Plan mode never executes edits; authoring roles need accept-edits, scoped by the settings allow-list.
    command = ["agy", "--output-format", "stream-json", "--model", model,
               "--mode", "accept-edits" if writable else "plan", "--sandbox"]
    if settings_file is not None:
        command.extend(["--settings", str(settings_file)])
    if agent_name:
        command.extend(["--agent", agent_name])
    command.extend(["-p", prompt])
    return command


CODEX_DISABLED_FEATURES = ("memories", "hooks", "plugins", "apps")


def codex_isolation_args(disabled_skill_paths: list[str] | tuple[str, ...] = ()) -> list[str]:
    """Per-run Codex overrides: no memories/hooks/plugins/apps; named skills hidden."""
    args = [item for feature in CODEX_DISABLED_FEATURES for item in ("--disable", feature)]
    if disabled_skill_paths:
        entries = ", ".join(f"{{path={json.dumps(str(p))}, enabled=false}}" for p in disabled_skill_paths)
        args.extend(["-c", f"skills.config=[{entries}]"])
    return args


def _jsonc(text: str) -> dict:
    # Strip comments outside strings; preserve URL strings and escaped quotes.
    output, index, in_string = [], 0, False
    while index < len(text):
        char = text[index]
        if in_string:
            output.append(char)
            if char == "\\" and index + 1 < len(text):
                index += 1
                output.append(text[index])
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
            output.append(char)
        elif text.startswith("//", index):
            end = text.find("\n", index)
            index = len(text) if end < 0 else end
            continue
        elif text.startswith("/*", index):
            end = text.find("*/", index + 2)
            if end < 0:
                raise ValueError("unclosed JSONC comment")
            output.append(" ")
            index = end + 2
            continue
        else:
            output.append(char)
        index += 1
    # Remove trailing commas outside strings using a second stateful pass.
    value = "".join(output)
    output, index, in_string = [], 0, False
    while index < len(value):
        char = value[index]
        if in_string:
            output.append(char)
            if char == "\\" and index + 1 < len(value):
                index += 1
                output.append(value[index])
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
            output.append(char)
        elif char == "," and re.match(r"\s*[}\]]", value[index + 1:]):
            pass
        else:
            output.append(char)
        index += 1
    return _dict(json.loads("".join(output)))


def _configured_model(adapter: str) -> tuple[str | None, str | None, list[str]]:
    home = Path.home()
    warnings: list[str] = []
    candidates: list[Path] = []
    if adapter == "codex":
        candidates = [Path(os.environ.get("CODEX_HOME", str(home / ".codex"))) / "config.toml"]
    elif adapter == "opencode":
        config = Path(os.environ.get("XDG_CONFIG_HOME", str(home / ".config"))) / "opencode"
        candidates = [config / "opencode.json", config / "opencode.jsonc"]
        for root in reversed((Path.cwd(), *Path.cwd().parents)):
            candidates.extend([root / "opencode.json", root / "opencode.jsonc"])
        for root in reversed((Path.cwd(), *Path.cwd().parents)):
            candidates.extend([root / ".opencode/opencode.json", root / ".opencode/opencode.jsonc"])
        if os.environ.get("OPENCODE_CONFIG"):
            candidates.append(Path(os.environ["OPENCODE_CONFIG"]))
        warnings.append("Configured model is a declared value; managed/provider defaults and runtime fallback are not verified.")
    else:
        candidates = [home / ".gemini/antigravity-cli/settings.json"]
    model, source = None, None
    for path in candidates:
        if not path.is_file():
            continue
        try:
            if adapter == "codex":
                try:
                    import tomllib
                except ModuleNotFoundError:  # Python 3.9/3.10
                    import tomli as tomllib
                data = tomllib.loads(path.read_text())
                profile = data.get("profile")
                active = _dict(_dict(data.get("profiles")).get(profile)) if profile else {}
                value = active.get("model", data.get("model"))
            else:
                data = _jsonc(path.read_text())
                value = data.get("model")
            if isinstance(value, str) and value.strip():
                model, source = value, str(path)
        except (OSError, ValueError, ImportError):
            warnings.append(f"Could not parse model configuration: {path}")
            return None, None, warnings
    if adapter == "opencode" and os.environ.get("OPENCODE_CONFIG_CONTENT"):
        try:
            value = _jsonc(os.environ["OPENCODE_CONFIG_CONTENT"]).get("model")
            if isinstance(value, str) and value.strip():
                model, source = value, "OPENCODE_CONFIG_CONTENT:model"
        except ValueError:
            return None, None, warnings + ["Could not parse inline OpenCode model configuration."]
    if model is None:
        warnings.append("No explicit configured model found; do not choose a default or fallback automatically.")
    return model, source, warnings


def probe(adapter: str) -> dict:
    """Inspect executable/version and whitelisted model settings, never auth files.

    No model, server, /model session, registration, or configuration mutation is
    started. Capabilities indicate CLI switches, not proven effective isolation.
    """
    adapter = _adapter(adapter)
    executable = shutil.which("agy" if adapter == "antigravity" else adapter)
    model, source, warnings = _configured_model(adapter)
    result = {"adapter": adapter, "cli_path": executable, "version": None,
              "configured_model": model, "model_source": source,
              "model_resolution": "declared_config" if model else "unknown",
              "capabilities": {}, "warnings": warnings, "model_call_made": False}
    if executable is None:
        result["warnings"].append("CLI executable unavailable.")
        return result
    try:
        completed = subprocess.run([executable, "--version"], capture_output=True, text=True,
                                   timeout=10, check=False)
        if completed.returncode == 0:
            # Version command only; never return arbitrary stderr/config output.
            match = re.search(r"(?<![\w.])v?(\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?)\b", completed.stdout)
            result["version"] = match.group(1) if match else None
        if result["version"] is None:
            result["warnings"].append("CLI version could not be resolved without a model call.")
    except (OSError, subprocess.TimeoutExpired):
        result["warnings"].append("CLI version probe failed or timed out.")
    common = {"json_events": True, "fresh_session": True, "pin_model": True,
              "hard_token_cap_verified": False, "effective_isolation_verified": False,
              "usage_event_shape_live_verified": False}
    if adapter == "codex":
        common.update({"sandbox": "read-only", "ignore_user_config_flag": True,
                       "ignore_rules_flag": True, "settings_file_flag": False})
    elif adapter == "opencode":
        common.update({"private_server_flag": True, "per_run_config": "OPENCODE_CONFIG environment",
                       "os_sandbox_verified": False, "settings_file_flag": False})
    else:
        common.update({"sandbox_flag": True, "sandbox_read_only_guarantee": False,
                       "settings_file_flag": True, "plan_mode_read_only_guarantee": False})
    result["capabilities"] = common
    return result
