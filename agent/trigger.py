"""The context trigger: python -m agent --trigger.

A single run, as a cron entry would start it: no service, no loop. It reads context.json from
the mock data and the code, not the model, decides whether there is anything to do:

- within the quiet hours: nothing (the reason goes to standard output),
- without a signal: nothing (same),
- otherwise the signals become a task for the normal agent loop.

Whether the agent then asks before an irreversible action or executes it directly is still
decided by CONDITION (agent/approval.py), not by the trigger.
"""

import os
import sys
from dataclasses import dataclass
from datetime import datetime, time

from .agent import WEEKDAYS, run_agent
from .config import Config
from .runlog import RunLog
from .tools import fetch

TIME_FORMAT = "%Y-%m-%dT%H:%M"  # format of "now" in context.json and of the NOW variable
CLOCK_FORMAT = "%H:%M"          # format of the quiet hours in context.json

# What the agent should do with a signal of a given type. The rule "nothing feasible ->
# create nothing" is part of every task, because the model decides what is feasible.
SIGNAL_INSTRUCTIONS = {
    "travel_time": (
        "Look up the calendar for that day and the train connections between the two "
        "places. A connection fits only if it leaves after the earlier appointment ends and "
        "arrives before the later one begins; do not shorten, move or skip any existing "
        "appointment. If a connection fits, block the travel time with create_appointment "
        "(from departure to arrival, a title naming the trip, the train as location). If no "
        "connection fits, create nothing and say plainly that there is no feasible "
        "connection and why."
    ),
}

DEFAULT_INSTRUCTION = (
    "Use the tools to find out what this signal means for the user's day. If there is a "
    "feasible fix, carry it out; if there is none, create nothing and say so plainly."
)


class TriggerError(RuntimeError):
    """context.json or NOW cannot be read. The trigger then does nothing."""


@dataclass(frozen=True)
class TriggerDecision:
    now: datetime
    now_source: str               # "NOW" (environment variable) or "context"
    quiet_hours: tuple[str, str]  # as in context.json, e.g. ("22:00", "07:00")
    signals: list[dict]
    act: bool
    reason: str                   # why the agent acts, or why it does nothing


# --- Reading the context ---

def load_context(data_base_url: str) -> dict:
    """Fetch {DATA_BASE_URL}/context.json. Network failures raise (handled in __main__)."""
    context = fetch(f"{data_base_url}/context.json")
    if context is None:
        raise TriggerError("There is no context.json under DATA_BASE_URL (HTTP 404).")
    if not isinstance(context, dict):
        raise TriggerError("context.json is not a JSON object.")
    return context


def parse_now(value, source: str) -> datetime:
    try:
        return datetime.strptime(str(value).strip(), TIME_FORMAT)
    except ValueError:
        raise TriggerError(f"{source} is {value!r}, expected YYYY-MM-DDTHH:MM, "
                           "e.g. 2026-10-29T07:20.") from None


def current_time(context: dict) -> tuple[datetime, str]:
    """The NOW environment variable wins over "now" in the context."""
    override = os.environ.get("NOW", "").strip()
    if override:
        return parse_now(override, "NOW"), "NOW"
    return parse_now(context.get("now"), '"now" in context.json'), "context"


def quiet_hours_of(context: dict) -> tuple[str, str]:
    """The quiet hours as ("HH:MM", "HH:MM"). Unreadable quiet hours raise, so the agent
    never speaks up just because it could not tell whether it should stay silent."""
    value = context.get("quiet_hours")
    if not isinstance(value, list) or len(value) != 2:
        raise TriggerError(f'"quiet_hours" in context.json is {value!r}, '
                           'expected ["HH:MM", "HH:MM"].')
    return value[0], value[1]


def parse_clock(value) -> time:
    try:
        return datetime.strptime(str(value).strip(), CLOCK_FORMAT).time()
    except ValueError:
        raise TriggerError(f"Quiet hours contain {value!r}, expected HH:MM.") from None


def signals_of(context: dict) -> list[dict]:
    """The signals as a list of objects. A missing or empty list means no signal."""
    value = context.get("signals")
    if value is None:
        return []
    if not isinstance(value, list):
        raise TriggerError(f'"signals" in context.json is {value!r}, expected a list.')
    return [signal for signal in value if isinstance(signal, dict)]


# --- The rule ---

def in_quiet_hours(moment: time, start: time, end: time) -> bool:
    """Start is inside the quiet hours, end is not (22:00-07:00: 22:00 is quiet, 07:00 is
    not)."""
    if start <= end:
        return start <= moment < end
    # The quiet hours run over midnight.
    return moment >= start or moment < end


def decide(context: dict) -> TriggerDecision:
    now, now_source = current_time(context)
    quiet_hours = quiet_hours_of(context)
    signals = signals_of(context)

    start = parse_clock(quiet_hours[0])
    end = parse_clock(quiet_hours[1])
    clock = now.strftime(CLOCK_FORMAT)
    window = f"{quiet_hours[0]}-{quiet_hours[1]}"

    if in_quiet_hours(now.time(), start, end):
        act = False
        reason = (f"Nothing to do: it is {clock}, within the quiet hours ({window}), "
                  "so I stay silent.")
    elif not signals:
        act = False
        reason = f"Nothing to do: it is {clock} and there is no signal in the context."
    else:
        act = True
        types = ", ".join(str(signal.get("type", "unknown")) for signal in signals)
        reason = f"Signal ({types}) at {clock}, outside the quiet hours ({window})."

    return TriggerDecision(now, now_source, quiet_hours, signals, act, reason)


# --- Acting ---

def task_from_signals(signals: list[dict], now: datetime) -> str:
    """Turn the signals into a task for the agent loop, in place of a user's question."""
    weekday = WEEKDAYS[now.weekday()]
    lines = [
        "Nobody asked you this: the task comes from signals in the user's context. "
        f"It is now {weekday}, {now.date().isoformat()}, {now.strftime(CLOCK_FORMAT)}. "
        "A signal refers to today unless it says otherwise.",
    ]

    for signal in signals:
        signal_type = str(signal.get("type", "unknown"))
        note = signal.get("note", "")
        instruction = SIGNAL_INSTRUCTIONS.get(signal_type, DEFAULT_INSTRUCTION)
        lines.append(f"Signal ({signal_type}): {note}")
        lines.append(instruction)

    lines.append("Answer briefly: what you found, and what you did or why you did nothing.")
    return "\n".join(lines)


def run_trigger(cfg: Config, log: RunLog) -> str:
    """One triggered run. Returns what goes to standard output: the reason for doing
    nothing, or the agent's answer."""
    context = load_context(cfg.data_base_url)
    return act_on_context(context, cfg, log)


def act_on_context(context: dict, cfg: Config, log: RunLog) -> str:
    """Apply the rule to `context` and, if it says so, run the agent. Separate from
    run_trigger() so the manual tests can pass a changed context (other time, no signal)."""
    decision = decide(context)

    log.write("trigger", act=decision.act, reason=decision.reason,
              now=decision.now.strftime(TIME_FORMAT), now_source=decision.now_source,
              quiet_hours=list(decision.quiet_hours), signals=decision.signals)
    if not decision.act:
        return decision.reason

    print(f"Triggered: {decision.reason}", file=sys.stderr, flush=True)
    task = task_from_signals(decision.signals, decision.now)
    return run_agent(task, cfg, log, today=decision.now.date(), origin="trigger")
