"""The agent loop: model -> tool -> model."""

import json
import time
from datetime import date, timedelta

from openai import APIError, AuthenticationError, NotFoundError, OpenAI, PermissionDeniedError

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
        "To find the next appointment after a day, keep checking the following days one by "
        "one until you find one or reach a day with no data. "
        f"The user lives in {HOME_CITY}; if a trip has no starting point, assume {HOME_CITY} "
        "and say so.\n"
        "Tools: get_calendar_day for appointments, get_weather for the forecast of a city, "
        "get_connections for trains between two cities. A question may need several tools; "
        "call all that are needed before answering (e.g. for 'how do I get to X and do I need "
        "an umbrella', look up the connections to X and the weather in X on that day).\n"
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
    "get_calendar_day": lambda base, a: get_calendar_day(base, a.get("date")),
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
    client = OpenAI(base_url=cfg.base_url, api_key=cfg.api_key)
    gate = ApprovalGate(cfg.condition, log, cfg.auto_approve)
    today = today or date.today()
    log.write("user_task", task=task, today=today.isoformat())

    messages = [
        {"role": "system", "content": system_prompt(today)},
        {"role": "user", "content": task},
    ]

    for round_no in range(1, MAX_ROUNDS + 1):
        start = time.perf_counter()
        try:
            response = client.chat.completions.create(
                model=cfg.model,
                messages=messages,
                tools=TOOLS,
                tool_choice="auto",
            )
        except FATAL_MODEL_ERRORS:
            raise  # wrong key / wrong model: retrying cannot help
        except APIError as exc:
            # One failed model call (rate limit, malformed tool call, outage)
            # costs a round but does not end the run.
            model_ms = (time.perf_counter() - start) * 1000
            log.write("error", ok=False, duration_ms=model_ms, round=round_no, fatal=False,
                      error=f"Model call failed, continuing: {type(exc).__name__}: {exc}")
            continue
        model_ms = (time.perf_counter() - start) * 1000
        message = response.choices[0].message

        if not message.tool_calls:
            answer = (message.content or "").strip()
            if answer:
                log.write("final", ok=True, duration_ms=model_ms, round=round_no, answer=answer)
                return answer
            log.write("error", ok=False, duration_ms=model_ms, round=round_no, fatal=False,
                      error="Model returned neither an answer nor a tool call, continuing.")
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

        for call, name, args, error in calls:
            log.write("tool_call", tool=name, args=args, duration_ms=model_ms, round=round_no)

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
