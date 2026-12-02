# Notes for coding agents

What the project does and which file holds what: see `README.md`.

## Code style

The goal is code that reads top to bottom without decoding. `agent/agent.py` is the
reference for this style.

- **One job per function.** If a function grows past ~40 lines or mixes several steps,
  split it into named helpers (see `_AgentRun` in `agent/agent.py`).
- **Blank line between logical steps** inside a function.
- **Name things instead of being clever:** no walrus (`:=`), no `*unpacking` inside
  comprehensions, no lambdas in dispatch tables, no nested ternaries in dict literals.
  A plain loop or a local variable is fine.
- **Comments say why, not what.** Keep the existing docstrings up to date when behavior
  changes.
- **Lines at most 100 characters.** Exception: the question strings in
  `manual_tests/questions.py` stay on one line each.

## Do not change by accident

- **The system prompt (`system_prompt()` in `agent/agent.py`) and the tool JSON schemas
  (`agent/tools.py`) stay written out in full.** Do not abstract them with helpers. Any change
  to their text changes how the model behaves in the study, so make it only on purpose and
  say so in the commit message.
- **The condition (`preview` / `direct`) is only seen by `agent/approval.py` and the log.**
  The model gets the same prompt and tools in both conditions.
- **Tools never raise on bad input or missing data.** They return `{"error": ...}` or a
  `no_data` result so the model sees it and the run continues.
- **Log events and their fields (`agent/runlog.py`) are read by `manual_tests`.** Keep them
  stable or update the reader too.
