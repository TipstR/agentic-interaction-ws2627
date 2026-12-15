"""Tests for the rule of the context trigger (agent/trigger.py). No model, no network.

    python -m unittest              # from the repository root

What the model does with a signal is checked by hand: python -m manual_tests --trigger.
"""

import os
import unittest
from datetime import datetime, time
from unittest.mock import patch

from agent.trigger import (DEFAULT_INSTRUCTION, SIGNAL_INSTRUCTIONS, TriggerError,
                           act_on_context, decide, in_quiet_hours, task_from_signals)

TRAVEL_SIGNAL = {
    "type": "travel_time",
    "note": "Zwischen Standup in Ulm (bis 10:00) und Werkstattbesuch in München (ab 11:00) "
            "liegt keine Reisezeit im Kalender.",
}


def make_context(now="2026-10-29T07:20", quiet_hours=("22:00", "07:00"), signals=None) -> dict:
    """A context like the published context.json, with one travel_time signal by default."""
    if signals is None:
        signals = [TRAVEL_SIGNAL]
    return {"now": now, "quiet_hours": list(quiet_hours), "home": "Ulm", "signals": signals}


class FakeLog:
    """Collects log events instead of writing a file."""

    def __init__(self):
        self.events = []

    def write(self, event: str, **fields) -> None:
        self.events.append({"event": event, **fields})


class InQuietHoursTest(unittest.TestCase):
    def test_over_midnight(self):
        start, end = time(22, 0), time(7, 0)
        self.assertTrue(in_quiet_hours(time(23, 10), start, end))
        self.assertTrue(in_quiet_hours(time(0, 0), start, end))
        self.assertTrue(in_quiet_hours(time(6, 59), start, end))
        self.assertFalse(in_quiet_hours(time(7, 20), start, end))
        self.assertFalse(in_quiet_hours(time(21, 59), start, end))

    def test_start_is_quiet_end_is_not(self):
        start, end = time(22, 0), time(7, 0)
        self.assertTrue(in_quiet_hours(time(22, 0), start, end))
        self.assertFalse(in_quiet_hours(time(7, 0), start, end))

    def test_within_one_day(self):
        start, end = time(13, 0), time(15, 0)
        self.assertTrue(in_quiet_hours(time(13, 0), start, end))
        self.assertTrue(in_quiet_hours(time(14, 59), start, end))
        self.assertFalse(in_quiet_hours(time(15, 0), start, end))
        self.assertFalse(in_quiet_hours(time(12, 59), start, end))


@patch.dict(os.environ, {"NOW": ""})  # an empty NOW counts as not set
class DecideTest(unittest.TestCase):
    def test_signal_outside_quiet_hours_acts(self):
        decision = decide(make_context())
        self.assertTrue(decision.act)
        self.assertEqual(decision.now, datetime(2026, 10, 29, 7, 20))
        self.assertEqual(decision.now_source, "context")
        self.assertIn("travel_time", decision.reason)

    def test_quiet_hours_win_over_a_signal(self):
        decision = decide(make_context(now="2026-10-29T23:10"))
        self.assertFalse(decision.act)
        self.assertIn("within the quiet hours (22:00-07:00)", decision.reason)

    def test_no_signal_does_nothing(self):
        decision = decide(make_context(signals=[]))
        self.assertFalse(decision.act)
        self.assertIn("no signal", decision.reason)

    def test_missing_signals_means_no_signal(self):
        context = make_context()
        del context["signals"]
        self.assertFalse(decide(context).act)

    def test_signals_that_are_no_objects_are_ignored(self):
        decision = decide(make_context(signals=["travel_time", 42]))
        self.assertFalse(decision.act)
        self.assertEqual(decision.signals, [])

    def test_now_variable_wins_over_context(self):
        with patch.dict(os.environ, {"NOW": "2026-10-29T23:10"}):
            decision = decide(make_context())
        self.assertEqual(decision.now_source, "NOW")
        self.assertFalse(decision.act)

    def test_unreadable_now_raises(self):
        with self.assertRaises(TriggerError):
            decide(make_context(now="29.10.2026 07:20"))

    def test_unreadable_now_variable_raises(self):
        with patch.dict(os.environ, {"NOW": "morgen"}):
            with self.assertRaises(TriggerError):
                decide(make_context())

    def test_quiet_hours_must_be_two_times(self):
        context = make_context()
        context["quiet_hours"] = ["22:00"]
        with self.assertRaises(TriggerError):
            decide(context)

    def test_unreadable_quiet_hours_raise(self):
        with self.assertRaises(TriggerError):
            decide(make_context(quiet_hours=("22 Uhr", "07:00")))

    def test_signals_must_be_a_list(self):
        context = make_context()
        context["signals"] = {"type": "travel_time"}
        with self.assertRaises(TriggerError):
            decide(context)


class TaskFromSignalsTest(unittest.TestCase):
    def test_travel_time_gets_its_instruction(self):
        task = task_from_signals([TRAVEL_SIGNAL], datetime(2026, 10, 29, 7, 20))
        self.assertIn("Thursday, 2026-10-29, 07:20", task)
        self.assertIn(TRAVEL_SIGNAL["note"], task)
        self.assertIn(SIGNAL_INSTRUCTIONS["travel_time"], task)
        self.assertNotIn(DEFAULT_INSTRUCTION, task)

    def test_unknown_type_gets_the_default_instruction(self):
        signal = {"type": "weather_warning", "note": "Morgen Starkregen in München."}
        task = task_from_signals([signal], datetime(2026, 10, 28, 18, 0))
        self.assertIn("Signal (weather_warning): Morgen Starkregen in München.", task)
        self.assertIn(DEFAULT_INSTRUCTION, task)

    def test_every_signal_is_listed(self):
        other = {"type": "weather_warning", "note": "Regen."}
        task = task_from_signals([TRAVEL_SIGNAL, other], datetime(2026, 10, 29, 7, 20))
        self.assertIn("Signal (travel_time)", task)
        self.assertIn("Signal (weather_warning)", task)


@patch.dict(os.environ, {"NOW": ""})
class ActOnContextTest(unittest.TestCase):
    def test_doing_nothing_skips_the_agent_and_logs_why(self):
        log = FakeLog()
        with patch("agent.trigger.run_agent") as run_agent:
            output = act_on_context(make_context(signals=[]), cfg=None, log=log)

        run_agent.assert_not_called()
        self.assertIn("no signal", output)
        self.assertEqual(log.events[0]["event"], "trigger")
        self.assertFalse(log.events[0]["act"])

    def test_signal_starts_the_agent_for_the_day_of_now(self):
        log = FakeLog()
        with patch("agent.trigger.run_agent", return_value="answer") as run_agent:
            with patch("sys.stderr"):  # silence the "Triggered: ..." line
                output = act_on_context(make_context(), cfg="cfg", log=log)

        self.assertEqual(output, "answer")
        task, cfg, passed_log = run_agent.call_args.args
        self.assertIn(TRAVEL_SIGNAL["note"], task)
        self.assertEqual(cfg, "cfg")
        self.assertIs(passed_log, log)
        self.assertEqual(run_agent.call_args.kwargs["today"].isoformat(), "2026-10-29")
        self.assertEqual(run_agent.call_args.kwargs["origin"], "trigger")
        self.assertTrue(log.events[0]["act"])


if __name__ == "__main__":
    unittest.main()
