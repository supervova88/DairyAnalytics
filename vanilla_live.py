"""Native MCP connection and shared infrastructure guards for Vanilla."""
import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time

ROOT = Path(__file__).resolve().parent
INFRA = ROOT.parent / "DairyAnalytics" / "experiments" / "deepagents"
sys.path.insert(0, str(INFRA))

from ugk_source_load import SourceLoadPolicy
from vanilla_ugk_profile import load_work_profile

TOOLS = {"get_metadata", "execute_query"}
PRIVATE = re.compile(r"https?://|\bsk-[a-zA-Z0-9_-]+|\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)
MODEL_DIAGNOSTIC_SCHEMA = 2
SPEND_LIMIT_USD = 10.0
SPEND_LIMIT_NANO = 10_000_000_000
MODEL_MAX_OUTPUT_TOKENS = 65_536
MODEL_TIMEOUT_SECONDS = 90
HTTP_TIMEOUT_SECONDS = 95
MODEL_RATES_NANO_PER_TOKEN = {
    "peak": {"uncached_input": 1320, "cache_hit_input": 44, "output": 3960},
    "off_peak": {"uncached_input": 660, "cache_hit_input": 22, "output": 1980},
}


class SpendLimitReached(RuntimeError):
    """Stop before another model call after usage reaches the run-level ceiling."""


def _rate_band(at):
    if isinstance(at, str):
        at = datetime.fromisoformat(at.replace("Z", "+00:00"))
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    at = at.astimezone(timezone.utc)
    peak_window = (1 <= at.hour < 4) or (6 <= at.hour < 10)
    return "peak" if at.weekday() < 5 and peak_window else "off_peak"


def _read_provider_usage(raw):
    if not isinstance(raw, dict):
        return None
    counts = {}
    for field in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens"):
        value = raw.get(field, 0)
        if value is None and field == "cache_creation_input_tokens":
            value = 0
        if type(value) is not int or value < 0:
            return None
        counts[field] = value
    if "input_tokens" not in raw or "output_tokens" not in raw:
        return None
    return counts


def _cost_nano(usage, at):
    band = _rate_band(at)
    rates = MODEL_RATES_NANO_PER_TOKEN[band]
    uncached = usage["input_tokens"] + usage["cache_creation_input_tokens"]
    cost = (uncached * rates["uncached_input"]
            + usage["cache_read_input_tokens"] * rates["cache_hit_input"]
            + usage["output_tokens"] * rates["output"])
    return band, cost


def _account_usage(accounting, usage, at):
    band, cost = _cost_nano(usage, at)
    accounting["uncached_input_tokens"] += usage["input_tokens"] + usage["cache_creation_input_tokens"]
    accounting["cache_creation_input_tokens"] += usage["cache_creation_input_tokens"]
    accounting["cache_read_input_tokens"] += usage["cache_read_input_tokens"]
    accounting["input_tokens"] += (usage["input_tokens"] + usage["cache_creation_input_tokens"]
                                    + usage["cache_read_input_tokens"])
    accounting["output_tokens"] += usage["output_tokens"]
    accounting["cost_nano"] += cost
    accounting["provider_responses"] += 1
    accounting["pricing_bands"][band] = accounting["pricing_bands"].get(band, 0) + 1
    return band, cost


def _seed_checkpoint_usage(accounting, messages, created_at):
    from langchain_core.messages import AIMessage, HumanMessage
    last_user = max((i for i, item in enumerate(messages) if isinstance(item, HumanMessage)), default=-1)
    turn = messages[last_user + 1:]
    restored = 0
    for item in turn:
        if not isinstance(item, AIMessage):
            continue
        raw_usage = (item.response_metadata or {}).get("usage")
        usage = _read_provider_usage(raw_usage)
        if usage is None:
            if item.usage_metadata:
                accounting["unknown_cost_calls"] += 1
            continue
        _account_usage(accounting, usage, created_at)
        restored += 1
    accounting["restored_provider_responses"] += restored
    return turn, restored


def _exception_chain(error):
    """Return exception class names only; messages can contain request data."""
    names = []
    pending = [error]
    seen = set()
    while pending and len(names) < 10:
        item = pending.pop(0)
        if id(item) in seen:
            continue
        seen.add(id(item))
        names.append(type(item).__name__)
        pending.extend(getattr(item, "exceptions", ()) or ())
        cause = getattr(item, "__cause__", None) or getattr(item, "__context__", None)
        if cause is not None:
            pending.append(cause)
    return names


def _mcp_fingerprint(name, args):
    """Hash a canonical tool call for duplicate accounting without retaining its contents."""
    try:
        canonical = json.dumps({"name": name, "args": args}, ensure_ascii=False,
                               sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _successful_mcp_fingerprints(messages):
    from langchain_core.messages import AIMessage, ToolMessage
    calls = {}
    successful = []
    for item in messages:
        if isinstance(item, AIMessage):
            for call in item.tool_calls:
                if call.get("name") in TOOLS and call.get("id"):
                    calls[call["id"]] = _mcp_fingerprint(call["name"], call.get("args", {}))
        elif isinstance(item, ToolMessage) and item.name in TOOLS and item.status == "success":
            fingerprint = calls.get(item.tool_call_id)
            if fingerprint:
                successful.append(fingerprint)
    return successful


def _request_id(headers):
    for name in ("request-id", "x-request-id", "x-ds-trace-id", "x-amzn-requestid"):
        value = headers.get(name)
        if isinstance(value, str) and value and len(value) <= 200:
            return value
    return None


def _append_model_diagnostic(path, row):
    """Append one redacted JSONL event. Logging failure must not break analysis."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(row, ensure_ascii=True, separators=(",", ":")) + "\n"
        fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
        try:
            os.write(fd, payload.encode("utf-8"))
        finally:
            os.close(fd)
        return True
    except OSError:
        return False


def safe_projection(value):
    if isinstance(value, dict):
        return {key: safe_projection(item) for key, item in value.items()}
    if isinstance(value, list):
        return [safe_projection(item) for item in value]
    return PRIVATE.sub("[скрыто]", value) if isinstance(value, str) else value


async def investigate(question, thread, graph, key, trace, accounting, diagnostics=None,
                      resume_checkpoint_id=None, continue_checkpoint_id=None):
    import httpx2
    from deepagents import HarnessProfile, GeneralPurposeSubagentProfile, register_harness_profile
    from langchain_anthropic import ChatAnthropic
    from langchain_anthropic.chat_models import AnthropicConnectionError, AnthropicTimeoutError
    from langchain.agents.middleware import ModelRetryMiddleware
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from langchain_mcp_adapters.client import MultiServerMCPClient
    from langchain_mcp_adapters.tools import load_mcp_tools
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    from mcp.types import CallToolResult, TextContent

    state = ROOT / "state"
    workspace = state / "workspace"
    preferences = workspace / "preferences"
    preferences.mkdir(parents=True, exist_ok=True)
    (preferences / "AGENTS.md").touch(exist_ok=True)
    (workspace / "skills").mkdir(parents=True, exist_ok=True)
    (workspace / "AGENTS.md").touch(exist_ok=True)
    profile = load_work_profile()
    pace = SourceLoadPolicy(Path.home() / "AppData" / "Local" / "DairyAnalytics")
    deadline = time.monotonic() + 540
    serial = asyncio.Lock()

    def rejected(reason):
        return CallToolResult(isError=True, content=[TextContent(type="text", text=reason)])

    async def transport(request, handler):
        if request.name not in TOOLS:
            return rejected("Инструмент недоступен.")
        limit = request.args.get("limit", 100)
        if type(limit) is not int or not 1 <= limit <= 1000:
            return rejected("limit должен быть целым числом от 1 до 1000.")
        async with serial:
            await asyncio.to_thread(pace.before, deadline)
            started = time.monotonic()
            fingerprint = _mcp_fingerprint(request.name, request.args)
            if fingerprint:
                diagnostics["new_mcp_fingerprints"].append(fingerprint)
            repeated = bool(fingerprint and fingerprint in diagnostics["successful_mcp_fingerprints_seen"])
            if repeated:
                diagnostics["repeated_successful_mcp_calls"] += 1
            emit("mcp_request_started", tool=request.name, matches_prior_success=repeated)
            step = {"tool": request.name, "args": safe_projection(request.args)}
            trace.append(step)
            try:
                result = await handler(request.override(args={**request.args, "limit": limit}))
                step["status"] = "error" if result.isError else "ok"
                body = result.structuredContent
                if body is None and len(result.content) == 1 and isinstance(result.content[0], TextContent):
                    try:
                        body = json.loads(result.content[0].text)
                    except (TypeError, ValueError):
                        pass
                if isinstance(body, dict):
                    data = body.get("data")
                    if isinstance(data, list):
                        step["rows"] = len(data)
                        if len(data) > limit:
                            step["status"] = "limit_exceeded"
                            return rejected("MCP превысил лимит строк.")
                    if isinstance(body.get("success"), bool):
                        step["success"] = body["success"]
                    if request.name == "execute_query" and not result.isError and isinstance(data, list):
                        step["result_columns"] = sorted({col for row in data if isinstance(row, dict) for col in row})
                return result
            except Exception:
                step["status"] = "transport_error"
                await asyncio.to_thread(pace.observe, "network", elapsed=time.monotonic()-started)
                raise
            finally:
                step["seconds"] = round(time.monotonic()-started, 3)
                succeeded = step.get("status") == "ok" and step.get("success") is not False
                if succeeded and fingerprint:
                    diagnostics["successful_mcp_fingerprints_seen"].add(fingerprint)
                emit("mcp_request_completed", tool=request.name,
                     matches_prior_success=repeated, status=step.get("status"),
                     success=succeeded, rows=step.get("rows"), seconds=step["seconds"])
                if succeeded:
                    await asyncio.to_thread(pace.observe, "ok", elapsed=step["seconds"])

    diagnostic_path = state / "traces" / f"model-http-{datetime.now(timezone.utc):%Y%m%d}.jsonl"
    thread_hash = hashlib.sha256(thread.encode("utf-8")).hexdigest()[:16]
    model_attempts = []
    model_calls = {}
    active_model_attempt = None
    active_model_call = None
    retry_events = 0
    if diagnostics is None:
        diagnostics = {}
    diagnostics["attempts"] = model_attempts
    diagnostics["new_mcp_fingerprints"] = []
    diagnostics["previous_successful_mcp_fingerprints"] = []
    diagnostics["successful_mcp_fingerprints_seen"] = set()
    diagnostics["repeated_successful_mcp_calls"] = 0
    diagnostics["retry_events"] = 0
    diagnostics["log_path"] = str(diagnostic_path.relative_to(ROOT)).replace("\\", "/")
    diagnostics["log_path_absolute"] = str(diagnostic_path)

    def emit(event, **fields):
        row = {"schema": MODEL_DIAGNOSTIC_SCHEMA,
               "timestamp_utc": datetime.now(timezone.utc).isoformat(),
               "thread_hash": thread_hash, "event": event, **fields}
        return _append_model_diagnostic(diagnostic_path, row)

    def exception_request_details(exc):
        response = getattr(exc, "response", None)
        request = getattr(exc, "request", None)
        status = getattr(exc, "status_code", None)
        if status is None and response is not None:
            status = getattr(response, "status_code", None)
        headers = getattr(response, "headers", {}) if response is not None else {}
        request_id = _request_id(headers) if headers else None
        if request_id is None and request is not None:
            request_id = getattr(request, "extensions", {}).get("request_id")
        return status, request_id

    async def before_model_request(request):
        nonlocal active_model_attempt, active_model_call
        if accounting["cost_nano"] >= SPEND_LIMIT_NANO:
            accounting["limit_reached"] = True
            emit("spend_limit_reached", cost_usd=round(accounting["cost_nano"] / 1_000_000_000, 9),
                 limit_usd=SPEND_LIMIT_USD, next_request_sent=False)
            raise SpendLimitReached("VANILLA_SPEND_LIMIT_REACHED")
        if active_model_call is None or active_model_call.get("retry_pending") is not True:
            active_model_call = {"call": len(model_calls) + 1, "attempt": 0,
                                 "retry_errors": 0, "retry_pending": False}
            model_calls[active_model_call["call"]] = active_model_call
        active_model_call["attempt"] += 1
        active_model_call["retry_pending"] = False
        attempt = {"call": active_model_call["call"], "attempt": active_model_call["attempt"],
                   "started_monotonic": time.monotonic(),
                   "started_utc": datetime.now(timezone.utc).isoformat(),
                   "price_band": _rate_band(datetime.now(timezone.utc)),
                   "status": None, "request_id": None, "usage_available": False}
        model_attempts.append(attempt)
        active_model_attempt = attempt
        request.extensions["vanilla_model_attempt"] = attempt
        emit("request_started", model_call=attempt["call"], attempt=attempt["attempt"],
             body_bytes=len(request.content), price_band=attempt["price_band"],
             calculated_cost_usd=round(accounting["cost_nano"] / 1_000_000_000, 9),
             spend_limit_usd=SPEND_LIMIT_USD)

    async def record_response(response):
        nonlocal active_model_attempt, active_model_call
        attempt = response.request.extensions.get("vanilla_model_attempt")
        if attempt is None:
            attempt = active_model_attempt
        await response.aread()
        usage = None
        if 200 <= response.status_code < 300:
            try:
                payload = response.json()
                usage = _read_provider_usage(payload.get("usage") if isinstance(payload, dict) else None)
            except (ValueError, TypeError):
                usage = None
        cost_delta = 0
        if attempt is not None:
            request_id = _request_id(response.headers)
            attempt["status"] = response.status_code
            attempt["request_id"] = request_id
            attempt["seconds"] = round(time.monotonic() - attempt["started_monotonic"], 3)
            attempt["usage_available"] = usage is not None
            if usage is not None:
                band, cost_delta = _account_usage(accounting, usage, attempt["started_utc"])
                attempt["price_band"] = band
                attempt["provider_usage"] = usage
                attempt["cost_usd"] = round(cost_delta / 1_000_000_000, 9)
                if accounting["cost_nano"] >= SPEND_LIMIT_NANO:
                    accounting["limit_reached"] = True
                    emit("spend_limit_threshold_reached",
                         calculated_cost_usd=round(accounting["cost_nano"] / 1_000_000_000, 9),
                         limit_usd=SPEND_LIMIT_USD,
                         overshoot_usd=round(max(accounting["cost_nano"] - SPEND_LIMIT_NANO, 0)
                                             / 1_000_000_000, 9),
                         current_request_completed=True)
            else:
                accounting["unknown_cost_calls"] += 1
                accounting["unpriced_provider_responses"] += 1
                attempt["unknown_cost"] = True
            attempt["calculated_cost_usd"] = round(accounting["cost_nano"] / 1_000_000_000, 9)
            emit("http_response", model_call=attempt["call"], attempt=attempt["attempt"],
                 seconds=attempt["seconds"], http_status=response.status_code,
                 request_id=request_id, usage_available=attempt["usage_available"],
                 provider_usage=usage, price_band=attempt["price_band"],
                 cost_delta_usd=round(cost_delta / 1_000_000_000, 9),
                 calculated_cost_usd=attempt["calculated_cost_usd"],
                 spend_limit_usd=SPEND_LIMIT_USD)
        if active_model_call is not None:
            active_model_call["retry_pending"] = False
        active_model_attempt = None
        active_model_call = None

    def retry_model_exception(exc):
        nonlocal retry_events
        retryable = isinstance(exc, (AnthropicConnectionError, AnthropicTimeoutError))
        status, request_id = exception_request_details(exc)
        if active_model_attempt is not None:
            duration = round(time.monotonic() - active_model_attempt["started_monotonic"], 3) \
                if "started_monotonic" in active_model_attempt else active_model_attempt.get("seconds")
            active_model_attempt["seconds"] = duration
            active_model_attempt["error_chain"] = _exception_chain(exc)
            if retryable:
                accounting["unknown_cost_calls"] += 1
                active_model_attempt["unknown_cost"] = True
            if status is not None:
                active_model_attempt["status"] = status
            if request_id:
                active_model_attempt["request_id"] = request_id
        else:
            duration = None
        call = active_model_call
        if call is not None:
            call["retry_errors"] += 1
            will_retry = retryable and call["retry_errors"] <= 2
            call["retry_pending"] = will_retry
            model_call = call["call"]
            attempt_number = call["attempt"]
        else:
            will_retry = False
            model_call = None
            attempt_number = None
        if retryable and will_retry:
            retry_events += 1
            diagnostics["retry_events"] = retry_events
        emit("model_exception", model_call=model_call, attempt=attempt_number,
             retryable=retryable, retry_scheduled=will_retry, seconds=duration,
             http_status=status, request_id=request_id, cost_unknown=retryable,
             error_chain=_exception_chain(exc))
        return retryable

    model_name = "deepseek-v4-pro"
    register_harness_profile("anthropic:" + model_name, HarnessProfile(
        excluded_tools=frozenset({"execute", "task"}),
        general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False),
    ))
    client = MultiServerMCPClient({"ugk": {
        "transport": "streamable_http", "url": profile.url,
        "headers": {"Authorization": profile.authorization},
    }})
    async with httpx2.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS, follow_redirects=False,
                                  event_hooks={"request": [before_model_request],
                                               "response": [record_response]}) as provider:
        model = ChatAnthropic(model=model_name, api_key=key,
                              base_url="https://api.deepseek.com/anthropic",
                              disable_streaming=True, max_tokens=MODEL_MAX_OUTPUT_TOKENS, max_retries=0,
                              timeout=MODEL_TIMEOUT_SECONDS, http_async_client=provider,
                              thinking={"type": "enabled"}, output_config={"effort": "low"})
        retry_middleware = ModelRetryMiddleware(
            max_retries=2, retry_on=retry_model_exception, on_failure="error",
            initial_delay=1, backoff_factor=2, max_delay=4, jitter=True)
        await asyncio.to_thread(pace.before, deadline)
        async with client.session("ugk") as session:
            await asyncio.to_thread(pace.before, deadline)
            tools = [tool for tool in await load_mcp_tools(session, tool_interceptors=[transport], server_name="ugk")
                     if tool.name in TOOLS]
            if {tool.name for tool in tools} != TOOLS:
                raise RuntimeError("MCP_REQUIRED_TOOLS_MISSING")
            async with AsyncSqliteSaver.from_conn_string(str(state / "checkpoints.sqlite")) as checkpoint:
                agent = graph(model, tools, checkpoint, workspace, middleware=[retry_middleware])
                today = datetime.now(timezone(timedelta(hours=3))).date().isoformat()
                configurable = {"thread_id": thread}
                checkpoint_id = resume_checkpoint_id or continue_checkpoint_id
                if checkpoint_id is not None:
                    if not isinstance(checkpoint_id, str) or not re.fullmatch(
                            r"[0-9a-fA-F-]{36}", checkpoint_id):
                        raise ValueError("INVALID_RESUME_CHECKPOINT_ID")
                    configurable["checkpoint_id"] = checkpoint_id
                config = {"configurable": configurable, "recursion_limit": 512}
                previous = await agent.aget_state(config)
                if previous.values.get("messages"):
                    diagnostics["previous_successful_mcp_fingerprints"] = _successful_mcp_fingerprints(
                        previous.values.get("messages", []))
                    diagnostics["successful_mcp_fingerprints_seen"] = set(
                        diagnostics["previous_successful_mcp_fingerprints"])
                if resume_checkpoint_id is not None or continue_checkpoint_id is not None:
                    if not previous.values:
                        raise ValueError("CHECKPOINT_NOT_FOUND")
                    if resume_checkpoint_id is not None and not any(
                            node in previous.next for node in ("model", "tools")):
                        raise ValueError("CHECKPOINT_NOT_RESUMABLE")
                    if continue_checkpoint_id is not None and previous.next:
                        raise ValueError("CHECKPOINT_NOT_COMPLETE")
                    pending_models = sum(1 for task in previous.tasks if task.name == "model")
                    turn, restored = _seed_checkpoint_usage(
                        accounting, previous.values.get("messages", []), previous.created_at)
                    if resume_checkpoint_id is not None and pending_models:
                        accounting["unknown_cost_calls"] += pending_models
                    diagnostics["restored_mcp_results"] = sum(
                        1 for item in turn if isinstance(item, ToolMessage)
                        and item.name in TOOLS and item.status == "success")
                    accounting["resumed_checkpoint"] = resume_checkpoint_id is not None
                    emit("checkpoint_usage_restored", restored_provider_responses=restored,
                         pending_model_tasks=pending_models,
                         saved_mcp_results=diagnostics["restored_mcp_results"],
                         continuation=continue_checkpoint_id is not None,
                         historical_calculated_cost_usd=round(accounting["cost_nano"] / 1_000_000_000, 9),
                         unknown_cost_calls=accounting["unknown_cost_calls"],
                         pricing_timestamp=previous.created_at,
                         price_band=_rate_band(previous.created_at))
                try:
                    if resume_checkpoint_id is not None:
                        result = await agent.ainvoke(None, config)
                    else:
                        result = await agent.ainvoke({"messages": [HumanMessage(
                            content=question + f"\nДата запроса: {today}.")]}, config)
                except Exception:
                    try:
                        failed_state = await agent.aget_state({"configurable": {"thread_id": thread}})
                        failed_messages = failed_state.values.get("messages", [])
                        last_user = max((i for i, item in enumerate(failed_messages)
                                         if isinstance(item, HumanMessage)), default=-1)
                        failed_turn = failed_messages[last_user + 1:]
                        diagnostics["input_tokens"] = sum(
                            (item.usage_metadata or {}).get("input_tokens", 0)
                            for item in failed_turn if isinstance(item, AIMessage))
                        diagnostics["output_tokens"] = sum(
                            (item.usage_metadata or {}).get("output_tokens", 0)
                            for item in failed_turn if isinstance(item, AIMessage))
                        diagnostics["saved_mcp_results"] = sum(
                            1 for item in failed_turn
                            if isinstance(item, ToolMessage) and item.name in TOOLS
                            and item.status == "success")
                    except Exception:
                        pass
                    raise
                state_values = (await agent.aget_state({"configurable": {"thread_id": thread}})).values
    current_turn = []
    for item in result["messages"]:
        if isinstance(item, HumanMessage):
            current_turn.clear()
        else:
            current_turn.append(item)
    messages = [item for item in current_turn if isinstance(item, AIMessage)]
    last = messages[-1]
    answer = last.content if isinstance(last.content, str) else "\n".join(
        block.get("text", "") for block in last.content if isinstance(block, dict) and block.get("type") == "text")
    diagnostics["final_stop_reason"] = (last.response_metadata or {}).get("stop_reason")
    diagnostics["final_answer_empty"] = not bool(answer.strip())
    tokens = {field: sum((item.usage_metadata or {}).get(field, 0) for item in messages)
              for field in ("input_tokens", "output_tokens")}
    reads = {
        call["id"]: call["args"].get("file_path")
        for item in messages
        for call in item.tool_calls
        if call["name"] == "read_file" and call.get("id")
    }
    files_read = sorted({
        path
        for item in current_turn
        if isinstance(item, ToolMessage) and item.status == "success"
        and isinstance(path := reads.get(item.tool_call_id), str)
        and path.startswith(("/skills/", "/reference/"))
        and re.fullmatch(r"/[a-zA-Z0-9_./-]+", path)
        and ".." not in path.split("/")
    })
    knowledge = {
        "restored_messages": len(previous.values.get("messages", [])),
        "memory_loaded": "/AGENTS.md" in (state_values.get("memory_contents") or {}),
        "memory_sources_loaded": sorted((state_values.get("memory_contents") or {}).keys()),
        "skills_discovered": sorted(item["name"] for item in (state_values.get("skills_metadata") or [])),
        "files_read": files_read,
        "saved_mcp_results": sum(1 for item in current_turn
                                  if isinstance(item, ToolMessage) and item.name in TOOLS),
        "restored_mcp_results": diagnostics.get("restored_mcp_results", 0),
    }
    return safe_projection(answer), tokens, knowledge


def run(payload, graph):
    started = time.monotonic()
    key = os.environ.pop("DEEPSEEK_API_KEY", "")
    if not key:
        return {"status": "blocked", "answer": "Ключ DeepSeek недоступен. Запустите Vanilla штатным скриптом."}
    import uuid
    thread = payload.get("thread_id") or uuid.uuid4().hex
    if not isinstance(thread, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", thread):
        return {"status": "invalid", "answer": "Некорректная сессия."}
    resume_checkpoint_id = payload.get("resume_checkpoint_id")
    if resume_checkpoint_id is not None and not re.fullmatch(r"[0-9a-fA-F-]{36}", str(resume_checkpoint_id)):
        return {"status": "invalid", "answer": "Некорректный идентификатор checkpoint."}
    continue_checkpoint_id = payload.get("continue_checkpoint_id")
    if continue_checkpoint_id is not None and not re.fullmatch(
            r"[0-9a-fA-F-]{36}", str(continue_checkpoint_id)):
        return {"status": "invalid", "answer": "Некорректный идентификатор checkpoint."}
    if resume_checkpoint_id is not None and continue_checkpoint_id is not None:
        return {"status": "invalid", "answer": "Укажите только один способ продолжения checkpoint."}
    trace = []
    accounting = {
        "input_tokens": 0, "uncached_input_tokens": 0, "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0, "output_tokens": 0, "cost_nano": 0,
        "provider_responses": 0, "unknown_cost_calls": 0,
        "unpriced_provider_responses": 0, "restored_provider_responses": 0,
        "pricing_bands": {}, "limit_reached": False, "resumed_checkpoint": False,
    }
    knowledge = {}
    diagnostics = {"attempts": [], "retry_events": 0, "log_path": None,
                   "log_path_absolute": None}
    try:
        async def task():
            async with asyncio.timeout(540):
                return await investigate(payload["question"], thread, graph, key, trace, accounting,
                                         diagnostics=diagnostics,
                                         resume_checkpoint_id=resume_checkpoint_id,
                                         continue_checkpoint_id=continue_checkpoint_id)
        answer, tokens, knowledge = asyncio.run(task())
        accounting["input_tokens"] = max(accounting["input_tokens"], tokens.get("input_tokens", 0))
        accounting["output_tokens"] = max(accounting["output_tokens"], tokens.get("output_tokens", 0))
        has_source_data = (any(item["tool"] == "execute_query" and item.get("success") is not False
                               and item.get("status") == "ok" for item in trace)
                           or knowledge.get("saved_mcp_results", 0) > 0
                           or knowledge.get("restored_mcp_results", 0) > 0)
        status = "answer" if answer.strip() and has_source_data else (
            "unverified" if answer.strip() else "incomplete")
        if not answer.strip():
            reason = diagnostics.get("final_stop_reason") or "неизвестная причина"
            answer = f"Ответ не сформирован: модель завершила ход без текста (причина: {reason}). Данные MCP сохранены в checkpoint."
    except Exception as exc:
        status = "blocked"
        accounting["input_tokens"] = max(accounting["input_tokens"], diagnostics.get("input_tokens", 0))
        accounting["output_tokens"] = max(accounting["output_tokens"], diagnostics.get("output_tokens", 0))
        details = []
        pending = [exc]
        while pending and len(details) < 10:
            error = pending.pop()
            reason = str(error) if type(error).__name__ == "GuardError" else ""
            details.append(reason if re.fullmatch(r"[A-Z][A-Z0-9_]{2,79}", reason) else type(error).__name__)
            pending.extend(getattr(error, "exceptions", ()))
            if error.__cause__ is not None:
                pending.append(error.__cause__)
        if isinstance(exc, SpendLimitReached):
            answer = (f"Достигнут общий предохранительный лимит расходов ${SPEND_LIMIT_USD:.2f} за этот запуск. "
                      "Следующий вызов модели остановлен; уже полученные данные сохранены.")
        else:
            answer = "Расчёт не завершён: " + ", ".join(details)
    cost_usd = round(accounting["cost_nano"] / 1_000_000_000, 9)
    metrics = {
        "cost_usd": cost_usd,
        "estimated_cost_usd": cost_usd,
        "spend_limit_usd": SPEND_LIMIT_USD,
        "spend_limit_reached": accounting["limit_reached"],
        "spend_limit_scope": "one agent run; checked before the next provider request",
        "input_tokens": accounting["input_tokens"],
        "uncached_input_tokens": accounting["uncached_input_tokens"],
        "cache_read_input_tokens": accounting["cache_read_input_tokens"],
        "cache_creation_input_tokens": accounting["cache_creation_input_tokens"],
        "output_tokens": accounting["output_tokens"],
        "provider_responses": accounting["provider_responses"],
        "unknown_cost_calls": accounting["unknown_cost_calls"],
        "unpriced_provider_responses": accounting["unpriced_provider_responses"],
        "restored_provider_responses": accounting["restored_provider_responses"],
        "pricing_bands": accounting["pricing_bands"],
        "pricing_basis": "DeepSeek V4-Pro published UTC peak/off-peak rate card; Chinese public-holiday override is not modeled",
        "model_max_output_tokens": MODEL_MAX_OUTPUT_TOKENS,
        "model_timeout_seconds": MODEL_TIMEOUT_SECONDS,
        "http_timeout_seconds": HTTP_TIMEOUT_SECONDS,
        "final_stop_reason": diagnostics.get("final_stop_reason"),
        "final_answer_empty": diagnostics.get("final_answer_empty", False),
        "restored_mcp_results": diagnostics.get("restored_mcp_results",
                                                knowledge.get("restored_mcp_results", 0)),
        "saved_mcp_results": diagnostics.get("saved_mcp_results",
                                             knowledge.get("saved_mcp_results", 0)),
        "previous_successful_mcp_calls": len(diagnostics.get("previous_successful_mcp_fingerprints", [])),
        "repeated_successful_mcp_calls": diagnostics.get("repeated_successful_mcp_calls", 0),
    }
    metrics["model_http_attempts"] = [{key: value for key, value in attempt.items()
                                       if key != "started_monotonic"} for attempt in diagnostics["attempts"]]
    metrics["model_retry_events"] = diagnostics["retry_events"]
    metrics["model_diagnostic_log"] = diagnostics["log_path"]
    metrics["model_diagnostic_log_absolute"] = diagnostics["log_path_absolute"]
    return {"status": status, "answer": answer, "trace": trace, "knowledge": knowledge,
            "metrics": {**metrics, "seconds": round(time.monotonic()-started, 3),
                        "mcp_calls": len(trace)}}
