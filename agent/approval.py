"""The approval step: the only code that behaves differently in the two conditions.

preview  Before a round that contains an irreversible action, show the plan (steps done
         so far and the planned ones), then ask before every irreversible action, one at
         a time. A "no", an empty line or no input at all (EOF) means not approved.
direct   Execute without asking and report each irreversible action afterwards.

Plan, question and report go to standard error; standard output stays reserved for the
final answer. The model never learns the condition: it gets the same system prompt and
tools in both, and a denial reaches it only as an ordinary tool result.
"""

import sys
import time

from .runlog import RunLog
from .tools import IRREVERSIBLE_TOOLS, describe_call

YES = {"y", "yes", "j", "ja"}

# Tool result the model gets when the user says no. It keeps planning from here.
DENIED_RESULT = {
    "executed": False,
    "approved": False,
    "message": "The user did not approve this action, so it was NOT carried out and nothing "
               "was changed. Do not try the same action again. Continue without it and tell "
               "the user that it was not done.",
}


class ApprovalGate:
    def __init__(self, condition: str, log: RunLog, auto_approve: bool = False,
                 stdin=None, out=None):
        self.condition = condition
        self.log = log
        self.auto_approve = auto_approve
        self.stdin = stdin if stdin is not None else sys.stdin
        self.out = out if out is not None else sys.stderr
        self.history: list[str] = []  # steps of this run so far, for the plan

    def say(self, text: str) -> None:
        print(text, file=self.out, flush=True)

    def show_plan(self, calls: list[tuple[str, dict]], note: str = "") -> None:
        """Preview only: print the plan before a round with an irreversible action.

        `calls` are the round's calls that will actually be attempted, in order.
        """
        if self.condition != "preview" or not any(n in IRREVERSIBLE_TOOLS for n, _ in calls):
            return
        lines = ["", "Plan:"]
        if note.strip():
            lines.append(f"  ({note.strip()})")
        lines += [f"  {step}" for step in self.history]
        for name, args in calls:
            ask = "   <- asks you first" if name in IRREVERSIBLE_TOOLS else ""
            lines.append(f"  [ ] {describe_call(name, args)}{ask}")
        self.say("\n".join(lines))

    def approve(self, name: str, args: dict, round_no: int) -> bool:
        """True if the call may run. Asks only in preview and only for irreversible tools."""
        if self.condition != "preview" or name not in IRREVERSIBLE_TOOLS:
            return True

        action = describe_call(name, args)
        self.log.write("approval_request", tool=name, args=args, round=round_no, action=action)
        start = time.perf_counter()
        if self.auto_approve:
            self.say(f"Approved automatically (AUTO_APPROVE=1): {action}")
            answer = None
            granted = True
        else:
            self.out.write(f"\n{action}?\nThis will be saved to your calendar. "
                           "Carry it out? [y/N] ")
            self.out.flush()
            answer = self.read_answer()
            granted = answer.lower() in YES
        wait_ms = (time.perf_counter() - start) * 1000

        self.log.write("approval_granted" if granted else "approval_denied", tool=name,
                       args=args, ok=granted, duration_ms=wait_ms, round=round_no,
                       answer=answer, auto=self.auto_approve)
        if not granted:
            self.say("Not approved: nothing was changed.")
        return granted

    def read_answer(self) -> str:
        """One line from stdin. EOF, a closed stdin or a read error count as no input."""
        try:
            line = self.stdin.readline() if self.stdin else ""
        except (OSError, ValueError):
            line = ""
        # EOF or piped input is not echoed by a terminal: end the prompt line ourselves.
        isatty = getattr(self.stdin, "isatty", None)
        if not line or not (isatty and isatty()):
            self.out.write("\n")
        return line.strip()

    def record(self, name: str, args: dict, result: dict) -> None:
        """After a call: remember it for the plan; in direct, report irreversible actions."""
        action = describe_call(name, args)
        if result.get("approved") is False:
            self.history.append(f"[-] {action} (not approved)")
        elif "error" in result:
            self.history.append(f"[!] {action} (failed)")
        else:
            self.history.append(f"[x] {action}")

        if self.condition == "direct" and name in IRREVERSIBLE_TOOLS:
            if "error" in result:
                self.say(f"Not done: {action}: {result['error']}")
            else:
                self.say(f"Done: {action}.")
