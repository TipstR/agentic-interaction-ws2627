"""The agent loop: model -> tool -> model."""

import json
import re
import time
from datetime import date, timedelta

from openai import (APIError, AuthenticationError, NotFoundError, OpenAI, PermissionDeniedError,
                    RateLimitError)

from .approval import DENIED_RESULT, ApprovalGate
from .config import Config
from .runlog import RunLog
from .tools import (IRREVERSIBLE_TOOLS, TOOLS, create_appointment, get_calendar_day,
                    get_connections, get_weather, validate_appointment)

MAX_ROUNDS = 10  # step limit: model calls per run; hitting it is an error

# Model errors that no retry can fix.
FATAL_MODEL_ERRORS = (AuthenticationError, PermissionDeniedError, NotFoundError)


class StepLimitError(RuntimeError):
    """The run used up MAX_ROUNDS model calls without a final answer."""


class UsageLimitError(RuntimeError):
    """A long-window rate limit (per day or longer) is used up: waiting makes no sense."""


# Rate limits (HTTP 429). Groq names the window in the message, e.g.
# "... on tokens per minute (TPM) ... Please try again in 7.66s" or "... per day (TPD) ...".
MAX_RATE_LIMIT_RETRIES = 3   # retries of one model call after a per-minute limit
MAX_RATE_LIMIT_WAIT_S = 60   # a longer requested wait is treated like a daily limit
DEFAULT_RATE_LIMIT_WAIT_S = 5
LONG_WINDOW = re.compile(r"per (day|week|month)|\((TPD|RPD)\)", re.IGNORECASE)
TRY_AGAIN_IN = re.compile(r"try again in ((?:\d+h)?(?:\d+m(?!s))?(?:[\d.]+(?:ms|s))?)")
DURATION_PART = re.compile(r"([\d.]+)(h|ms|m|s)")
UNIT_SECONDS = {"h": 3600, "m": 60, "s": 1, "ms": 0.001}


def rate_limit_wait(exc: RateLimitError) -> float | None:
    """Seconds to wait before retrying, or None if the limit will not reset soon
    (per-day window, or a requested wait over MAX_RATE_LIMIT_WAIT_S)."""
    text = str(exc)
    if LONG_WINDOW.search(text):
        return None
    wait = None
    header = exc.response.headers.get("retry-after") if exc.response is not None else None
    try:
        wait = float(header) if header else None
    except ValueError:
        pass
    if wait is None and (m := TRY_AGAIN_IN.search(text)) and m.group(1):
        wait = sum(float(n) * UNIT_SECONDS[u] for n, u in DURATION_PART.findall(m.group(1)))
    if wait is None:
        wait = DEFAULT_RATE_LIMIT_WAIT_S
    return None if wait > MAX_RATE_LIMIT_WAIT_S else wait + 0.5  # small safety margin


def create_with_rate_limit_retry(client: OpenAI, cfg: Config, messages: list, log: RunLog,
                                 round_no: int):
    """One model call. A per-minute rate limit is waited out and retried (up to
    MAX_RATE_LIMIT_RETRIES times, not counted as rounds); a daily limit raises
    UsageLimitError, which ends the run."""
    for attempt in range(MAX_RATE_LIMIT_RETRIES + 1):
        start = time.perf_counter()
        try:
            return client.chat.completions.create(
                model=cfg.model, messages=messages, tools=TOOLS, tool_choice="auto")
        except RateLimitError as exc:
            wait = rate_limit_wait(exc)
            if wait is None:
                raise UsageLimitError(f"Rate limit that does not reset soon, giving up: {exc}") \
                    from exc
            if attempt == MAX_RATE_LIMIT_RETRIES:
                raise  # still limited: handled like any failed model call (costs one round)
            log.write("error", ok=False, duration_ms=(time.perf_counter() - start) * 1000,
                      round=round_no, fatal=False, retry_in_s=round(wait, 2),
                      error=f"Rate limit (short window), retrying in {wait:.1f} s: {exc}")
            time.sleep(wait)


WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


HOME_CITY = "Ulm"  # the user's home (context.json of the mock data)


def system_prompt(today: date) -> str:
    # Spell out the dates of this week and the next: small models get weekday arithmetic wrong.
    monday = today - timedelta(days=today.weekday())
    days = [monday + timedelta(days=i) for i in range(14)]
    this_week = ", ".join(f"{WEEKDAYS[d.weekday()][:3]} {d.isoformat()}" for d in days[:7])
    next_week = ", ".join(f"{WEEKDAYS[d.weekday()][:3]} {d.isoformat()}" for d in days[7:])
    return (
        "You are a personal assistant for calendar, weather and train travel; you can also "
        "add appointments to the calendar. "
        f"Today is {WEEKDAYS[today.weekday()]}, {today.isoformat()}. "
        f"This week (Monday to Sunday): {this_week}. Next week: {next_week}. "
        "Resolve relative dates (today, tomorrow, Friday, ...) against these dates. "
        "To find the next appointment after a day, look up the following days (e.g. the next "
        "7 in one call) and continue until you find one or reach days with no data. "
        f"The user lives in {HOME_CITY}; if a trip has no starting point, assume {HOME_CITY} "
        "and say so.\n"
        "Tools: get_calendar_day for appointments, get_weather for the forecast of a city, "
        "get_connections for trains between two cities. A question may need several tools; "
        "call all that are needed before answering (e.g. for 'how do I get to X and do I need "
        "an umbrella', look up the connections to X and the weather in X on that day). "
        "get_calendar_day takes a list of dates: for several days (e.g. a whole week) pass "
        "all of them in one call instead of calling it once per day.\n"
        "create_appointment adds an appointment. Use it only when the user asks for one to "
        "be added or time to be blocked. If the user gives the duration or the end in words, "
        "turn it into a matching end time on the same day (e.g. 'the whole evening' / 'den "
        "ganzen Abend' -> 23:59, 'all afternoon' -> 18:00, 'all day' -> 08:00-18:00); 'at 9' "
        "in the evening means 21:00. Only if nothing about the duration is said, make it "
        "one hour. "
        "Only say an appointment was created if the tool result says created=true.\n"
        "Only state facts that a tool returned. Never invent appointments, temperatures, "
        "weather, trains or times. If a tool returns no_data, say plainly that there is no "
        "data for that place or day (not that nothing happens), and still answer the parts "
        "you do have data for. No calendar data means no data, not a free day.\n"
        "Answer briefly, always in the language of the user's question, even though the "
        "data is partly German. Appointments: time, title, location. "
        "Trains: departure, arrival, train, changes. Weather: condition, temperature and rain "
        "probability, plus a clear yes/no if the user asks about an umbrella."
    )


# Tool name -> function(data_base_url, args). Missing arguments arrive as None
# and are rejected by the tool itself with an {"error": ...} result.
TOOL_FUNCS = {
    "get_calendar_day": lambda base, a: get_calendar_day(base, a.get("dates", a.get("date"))),
    "get_weather": lambda base, a: get_weather(base, a.get("city"), a.get("date")),
    "get_connections": lambda base, a: get_connections(
        base, a.get("from_city"), a.get("to_city"), a.get("date")),
    "create_appointment": lambda base, a: create_appointment(
        a.get("date"), a.get("start"), a.get("end"), a.get("title"), a.get("location")),
}

# Argument checks for irreversible tools that run BEFORE the approval step, so the user
# is never asked about a call that would fail anyway. Return {"error": ...} on failure.
PRECHECKS = {
    "create_appointment": lambda a: validate_appointment(
        a.get("date"), a.get("start"), a.get("end"), a.get("title"), a.get("location")),
}


def parse_call(name: str, raw_args: str | None) -> tuple[dict, dict | None]:
    """Parse a tool call's arguments. Returns (args, error result or None)."""
    try:
        args = json.loads(raw_args or "{}")
    except json.JSONDecodeError as exc:
        return {"raw": raw_args}, {"error": f"Tool arguments are not valid JSON: {exc}"}
    if not isinstance(args, dict):
        return {"raw": raw_args}, {"error": "Tool arguments must be a JSON object."}
    if name in IRREVERSIBLE_TOOLS and name in PRECHECKS:
        check = PRECHECKS[name](args)
        if "error" in check:
            return args, check
    return args, None


def run_tool(name: str, args: dict, cfg: Config) -> dict:
    """Run one tool. Never raises: a failure is returned as {"error": ...}
    so the model sees it and the run continues."""
    func = TOOL_FUNCS.get(name)
    if func is None:
        return {"error": f"Unknown tool {name!r}. Available: {', '.join(TOOL_FUNCS)}."}
    try:
        return func(cfg.data_base_url, args)
    except Exception as exc:  # network failure, HTTP 5xx, broken JSON, ...
        return {"error": f"Tool {name} failed: {type(exc).__name__}: {exc}"}


def usage_of(response) -> dict | None:
    """Token counts of one model call, if the endpoint reports them."""
    u = getattr(response, "usage", None)
    if u is None:
        return None
    return {"prompt_tokens": u.prompt_tokens, "completion_tokens": u.completion_tokens,
            "total_tokens": u.total_tokens}


def add_usage(total: dict, usage: dict | None) -> None:
    for key, value in (usage or {}).items():
        total[key] = total.get(key, 0) + (value or 0)


def run_agent(task: str, cfg: Config, log: RunLog, today: date | None = None) -> str:
    """Loop until the model answers without tool calls.

    `today` pins the date relative dates are resolved against (used by the
    manual tests); None means the real current date.

    Every round is one model call. A step that goes wrong (failed model call,
    unparsable arguments, failed tool) is logged and the loop carries on.
    Reaching MAX_ROUNDS without an answer raises StepLimitError, which
    __main__ logs as an error and turns into exit code 1.

    Irreversible tool calls pass the approval gate (agent/approval.py), which
    is the only part that depends on cfg.condition. A denied call returns
    DENIED_RESULT to the model, which keeps planning.
    """
    # max_retries=0: the library would otherwise retry 429s itself, blindly, even when the
    # daily limit is used up. Rate limits are handled in create_with_rate_limit_retry().
    client = OpenAI(base_url=cfg.base_url, api_key=cfg.api_key, max_retries=0)
    gate = ApprovalGate(cfg.condition, log, cfg.auto_approve)
    today = today or date.today()
    log.write("user_task", task=task, today=today.isoformat())

    messages = [
        {"role": "system", "content": system_prompt(today)},
        {"role": "user", "content": task},
    ]

    usage_total: dict = {}  # summed token counts of all model calls in this run

    for round_no in range(1, MAX_ROUNDS + 1):
        start = time.perf_counter()
        try:
            response = create_with_rate_limit_retry(client, cfg, messages, log, round_no)
        except FATAL_MODEL_ERRORS:
            raise  # wrong key / wrong model: retrying cannot help
        # UsageLimitError (daily limit) is no APIError, so it passes through and ends the run.
        except APIError as exc:
            # One failed model call (rate limit, malformed tool call, outage)
            # costs a round but does not end the run.
            model_ms = (time.perf_counter() - start) * 1000
            # Groq puts the unparsable model output into the error body (the openai library
            # unwraps it to the "error" object); keep it for debugging, even if empty.
            body = getattr(exc, "body", None)
            extra = {}
            if isinstance(body, dict) and "failed_generation" in body:
                extra["failed_generation"] = body["failed_generation"]
            log.write("error", ok=False, duration_ms=model_ms, round=round_no, fatal=False,
                      error=f"Model call failed, continuing: {type(exc).__name__}: {exc}",
                      **extra)
            continue
        model_ms = (time.perf_counter() - start) * 1000
        choice = response.choices[0]
        message = choice.message
        # Token counts and stop reason of this model call. finish_reason "length" means the
        # reply was cut off at the output token limit.
        usage = usage_of(response)
        add_usage(usage_total, usage)
        call_info = {"finish_reason": choice.finish_reason, "usage": usage}

        if not message.tool_calls:
            answer = (message.content or "").strip()
            if answer:
                log.write("final", ok=choice.finish_reason != "length", duration_ms=model_ms,
                          round=round_no, answer=answer, usage_total=usage_total, **call_info)
                return answer
            log.write("error", ok=False, duration_ms=model_ms, round=round_no, fatal=False,
                      error="Model returned neither an answer nor a tool call, continuing.",
                      **call_info)
            messages.append({"role": "user", "content":
                             "Your last reply was empty. Call a tool or give the final answer."})
            continue

        # Echo the assistant turn (with its tool calls) back into the history.
        messages.append({
            "role": "assistant",
            "content": message.content or "",
            "tool_calls": [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.function.name, "arguments": call.function.arguments},
                }
                for call in message.tool_calls
            ],
        })

        calls = [(call, call.function.name, *parse_call(call.function.name,
                                                        call.function.arguments))
                 for call in message.tool_calls]
        # Preview: show the plan before anything of this round runs.
        gate.show_plan([(name, args) for _, name, args, error in calls if error is None],
                       message.content or "")

        for i, (call, name, args, error) in enumerate(calls):
            # One model call can request several tools; its usage goes on the first
            # tool_call only, so summing usage over the log does not count it twice.
            log.write("tool_call", tool=name, args=args, duration_ms=model_ms, round=round_no,
                      **(call_info if i == 0 else {}))

            if error is None and not gate.approve(name, args, round_no):
                error = DENIED_RESULT
            start = time.perf_counter()
            result = error if error is not None else run_tool(name, args, cfg)
            tool_ms = (time.perf_counter() - start) * 1000
            ok = "error" not in result and result.get("approved") is not False
            log.write("tool_result", tool=name, args=args, ok=ok,
                      duration_ms=tool_ms, round=round_no, result=result)
            gate.record(name, args, result)

            messages.append({
                "role": "tool",
                "tool_call_id": call.id,
                "content": json.dumps(result, ensure_ascii=False),
            })

    raise StepLimitError(f"Step limit reached: no final answer after {MAX_ROUNDS} model calls.")
