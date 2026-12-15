"""Run all manual test questions and write a Markdown report for review by hand.

    python -m manual_tests                 # all questions, today = 2026-10-28
    python -m manual_tests --only 1,5,7    # a subset
    python -m manual_tests --today 2026-11-01
    python -m manual_tests --trigger       # the trigger scenarios (exercise 6) instead
"""

import argparse
import json
import os
import sys
import time
from datetime import date, datetime

from agent.agent import UsageLimitError, run_agent
from agent.config import REPO_ROOT, load_config
from agent.runlog import RunLog
from agent.trigger import act_on_context, load_context

from .questions import QUESTIONS
from .trigger_scenarios import TRIGGER_SCENARIOS

REPORT_DIR = REPO_ROOT / "test_runs"
DEFAULT_TODAY = "2026-10-28"  # a Wednesday inside the mock calendar range


def summarize_result(result: dict) -> str:
    days = result.get("days")
    if isinstance(days, list):  # get_calendar_day: one entry per requested date
        return "; ".join(f"{d.get('date')}: {summarize_result(d)}" for d in days)
    if "error" in result:
        return f"error: {result['error']}"
    if result.get("approved") is False:
        return "not approved"
    if result.get("created"):
        return "created"
    if result.get("no_data"):
        return "no_data"
    events = result.get("events")
    if isinstance(events, list):
        return f"{len(events)} events"
    notes = result.get("notes")
    if isinstance(notes, list):
        return f"{len(notes)} notes"
    connections = result.get("connections")
    if isinstance(connections, list):
        return f"{len(connections)} connections"
    if "condition" in result:
        return f"{result['condition']}, {result.get('temp_c')} °C"
    return json.dumps(result, ensure_ascii=False)[:80]


def read_log(path) -> dict:
    """Pull tool calls, rounds and errors out of one run's JSONL log."""
    calls, errors, rounds, tokens = [], [], 0, 0
    if not path.exists():
        return {"calls": calls, "errors": errors, "rounds": rounds, "tokens": tokens}
    for line in path.read_text(encoding="utf-8").splitlines():
        rec = json.loads(line)
        rounds = max(rounds, rec.get("round") or 0)
        tokens += (rec.get("usage") or {}).get("total_tokens") or 0
        if rec.get("finish_reason") == "length":
            errors.append(f"Round {rec.get('round')}: reply cut off at the output token limit.")
        if rec["event"] == "tool_result":
            args = rec.get("args") or {}
            arg = ", ".join(" ".join(map(str, v)) if isinstance(v, list) else str(v)
                            for v in args.values())
            calls.append(f"{rec['tool']}({arg}) -> {summarize_result(rec.get('result') or {})}")
        elif rec["event"] in ("approval_granted", "approval_denied"):
            calls.append(f"{rec['event']} ({rec.get('tool')})")
        elif rec["event"] == "guard_block":
            calls.append(f"guard_block ({rec.get('tool')}): {rec.get('reason')}")
        elif rec["event"] == "error":
            errors.append(rec.get("error", ""))
    return {"calls": calls, "errors": errors, "rounds": rounds, "tokens": tokens}


def md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def write_report(results: list[dict], model: str, condition: str, today: date | None,
                 started: datetime) -> str:
    """today=None means a trigger run: every scenario sets its own time."""
    if today is None:
        title = "# Manual test run: trigger scenarios"
        today_line = "- **Time:** set by each scenario's `now`"
    else:
        title = "# Manual test run"
        today_line = f"- **Pinned today:** {today.isoformat()} ({today.strftime('%A')})"

    lines = [
        title,
        "",
        f"- **Model:** `{model}`",
        f"- **Condition:** `{condition}`",
        today_line,
        f"- **Started:** {started.isoformat(timespec='seconds')}",
        "",
        "## Summary",
        "",
        "| # | Category | Question | Status | Rounds | Tool calls | Tokens | Errors |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        lines.append(f"| {r['id']} | {r['category']} | {md_cell(r['question'])} | {r['status']} "
                     f"| {r['rounds']} | {len(r['calls'])} | {r['tokens']} | {len(r['errors'])} |")

    for r in results:
        lines += [
            "",
            f"## {r['id']}. {r['category']}",
            "",
            f"**Question:** {r['question']}",
            "",
        ]
        if "context" in r:
            changes = json.dumps(r["context"], ensure_ascii=False) if r["context"] else "none"
            lines += [f"**Context changes:** `{changes}`", ""]
        lines += [
            f"**Check:** {r['expect']}",
            "",
            "**Answer:**",
            "",
        ]
        lines += [f"> {l}" if l else ">" for l in (r["answer"] or "(no answer)").splitlines()]
        lines += ["", "**Tool calls:**", ""]
        lines += [f"- `{c}`" for c in r["calls"]] or ["- (none)"]
        if r["errors"]:
            lines += ["", "**Errors:**", ""]
            lines += [f"- {md_cell(e)}" for e in r["errors"]]
        lines += [
            "",
            f"Status: {r['status']} · Rounds: {r['rounds']} · Tokens: {r['tokens']} · "
            f"{r['duration_s']:.1f} s · "
            f"Log: `{r['log']}`",
            "",
            "**Verdict:** ☐ pass ☐ fail · **Notes:**",
        ]

    REPORT_DIR.mkdir(exist_ok=True)
    path = REPORT_DIR / f"{started.strftime('%Y%m%d-%H%M%S')}.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


def parse_options() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m manual_tests")
    parser.add_argument("--today", default=DEFAULT_TODAY,
                        help=f"date relative questions resolve against (default {DEFAULT_TODAY})")
    parser.add_argument("--only", help="comma-separated question ids, e.g. 1,5,7")
    parser.add_argument("--trigger", action="store_true",
                        help="run the trigger scenarios (exercise 6) instead of the questions")
    return parser.parse_args()


def scenario_context(base_context: dict, scenario: dict) -> dict:
    """The published context with the scenario's keys replaced."""
    context = dict(base_context)
    context.update(scenario["context"])
    return context


def run_item(item: dict, cfg, log: RunLog, today: date, base_context: dict | None) -> str:
    """One run: a trigger scenario if base_context is given, otherwise a question."""
    if base_context is not None:
        return act_on_context(scenario_context(base_context, item), cfg, log)
    return run_agent(item["question"], cfg, log, today)


def run_all(items: list[dict], cfg, today: date, base_context: dict | None) -> list[dict]:
    """Run every item, one log each. Stops early if the daily rate limit is used up."""
    results = []
    for i, item in enumerate(items, 1):
        log = RunLog(cfg.model, cfg.condition)
        t0 = time.perf_counter()
        limit_hit = False
        try:
            answer, status = run_item(item, cfg, log, today, base_context), "ok"
        except Exception as exc:  # record and carry on with the next item
            answer, status = f"{type(exc).__name__}: {exc}", "error"
            log.write("error", ok=False, error=answer)
            limit_hit = isinstance(exc, UsageLimitError)

        info = read_log(log.path)
        results.append({**item, **info, "answer": answer, "status": status,
                        "duration_s": time.perf_counter() - t0,
                        "log": log.path.relative_to(REPO_ROOT).as_posix()})
        print(f"[{i:02d}/{len(items)}] {status:5} {info['rounds']} rounds "
              f"{info['tokens']:>6} tok  {len(info['errors'])} err  {item['question']}")

        if limit_hit:  # every further item would fail the same way
            print(f"\nDaily rate limit reached, skipping the remaining "
                  f"{len(items) - i} items.")
            break
    return results


def main() -> int:
    opts = parse_options()

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    try:
        today = date.fromisoformat(opts.today)
        wanted = {int(x) for x in opts.only.split(",")} if opts.only else None
        cfg = load_config()
    except (ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    base_context = None
    items = QUESTIONS
    if opts.trigger:
        # Every scenario sets its own "now"; a NOW left in the shell would override it.
        os.environ.pop("NOW", None)
        items = TRIGGER_SCENARIOS
        try:
            base_context = load_context(cfg.data_base_url)
        except Exception as exc:  # TriggerError, network failure
            print(f"Error: cannot read context.json: {exc}", file=sys.stderr)
            return 2

    items = [item for item in items if wanted is None or item["id"] in wanted]
    started = datetime.now()
    results = run_all(items, cfg, today, base_context)

    report_today = None if opts.trigger else today
    path = write_report(results, cfg.model, cfg.condition, report_today, started)
    print(f"\nReport: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
