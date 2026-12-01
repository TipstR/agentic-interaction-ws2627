# agentic-interaction-ws2627

Agentic Interaction, WS 2026/27, Ulm University.

An agent that answers questions about the
[mock data](https://github.com/jhbelz/agentic-interaction-data) (calendar, weather, train
connections) and can add appointments to the calendar. It calls the model in a loop, runs the
requested tool calls and stops by itself as soon as the model answers without asking for
another tool.

## Tools

| Tool | Arguments | Data |
|---|---|---|
| `get_calendar_day` | `date` | `calendar/{date}.json` under `DATA_BASE_URL` |
| `get_weather` | `city`, `date` | `weather/{city}/{date}.json` under `DATA_BASE_URL` |
| `get_connections` | `from_city`, `to_city`, `date` | `transit/{from}/{to}/{date}.json` under `DATA_BASE_URL` |
| `create_appointment` | `date`, `start`, `end`, `title`, `location` (optional) | appends a line to `var/calendar.jsonl` |

`create_appointment` writes one JSON line per appointment with the fields of the mock data
(`id`, `date`, `start`, `end`, `all_day`, `title`, `location`) to `var/calendar.jsonl` in the
repository (git-ignored). The mock data are never changed, and `get_calendar_day` still reads
only the mock data, so a new appointment does not show up in later lookups.

`create_appointment` is **irreversible**. The set `IRREVERSIBLE_TOOLS` in `agent/tools.py` is
the one place that says which tools are irreversible; only those go through the approval
step.

City names are normalised to the data's slugs (`München`, `Munich` → `muenchen`). Weather and
connections exist only for a few days; an HTTP 404 or an unknown city comes back to the model
as `no_data: true` with the note that the value is *unknown*, so the agent reports the gap
instead of inventing a forecast or a train. A task may combine tools in one run, e.g.

```bash
python -m agent "How do I get to Munich on 29 Oct 2026, and do I need an umbrella?"
```

looks up `get_connections(Ulm, München, 2026-10-29)` and `get_weather(München, 2026-10-29)`.
If a trip has no starting point, the agent assumes Ulm (the user's home in the mock data).

## Setup

Requires Python 3.11 or newer.

```bash
python -m venv .venv
# Windows:      .venv\Scripts\activate
# macOS/Linux:  source .venv/bin/activate
pip install -r requirements.txt
```

Create a `.env` in the repository root (never commit it):

```dotenv
OPENAI_BASE_URL=https://api.groq.com/openai/v1
MODEL=openai/gpt-oss-20b
OPENAI_API_KEY=<your Groq key>
DATA_BASE_URL=https://jhbelz.github.io/agentic-interaction-data/v1
```

Environment variables that are already set take precedence over `.env`. Any
OpenAI-compatible endpoint works (the `openai` library is used, not a vendor SDK).

## Run: the two conditions

Every run needs `CONDITION`, either `preview` or `direct`. If it is missing or has any
other value, the agent stops with an error message and exit code `1`. From the repository
root:

```bash
# bash / Git Bash / macOS / Linux
CONDITION=preview python -m agent "Block one hour of buffer for me on 29 Oct 2026 at 17:00."
CONDITION=direct  python -m agent "Block one hour of buffer for me on 29 Oct 2026 at 17:00."
```

```powershell
# PowerShell
$env:CONDITION = "preview"; python -m agent "Block one hour of buffer for me on 29 Oct 2026 at 17:00."
$env:CONDITION = "direct";  python -m agent "Block one hour of buffer for me on 29 Oct 2026 at 17:00."
```

- **`preview`:** before a step with an irreversible action the agent shows the plan (steps
  done so far, the steps it is about to take) and then asks before **each** irreversible
  action, one at a time: `Carry it out? [y/N]`. Only `y`/`yes` (or `j`/`ja`) approves.
  `n`, any other answer, an empty line or no input at all (EOF) mean *not approved*: nothing
  is written, the model gets "not approved, nothing was changed" as the tool result, keeps
  planning, and the run ends normally (exit code `0`). `AUTO_APPROVE=1` approves without
  asking (the plan is still shown).
- **`direct`:** the agent executes without asking and reports each irreversible action
  afterwards (`Done: Create appointment "Buffer" on 2026-10-29, 17:00-18:00.`).

Plan, question and report go to standard error; the final answer goes to standard output.
Read-only tools never ask in either condition.

Apart from that, both conditions are identical: same system prompt, same tools, same model.
The condition is not in the system prompt, so the model never learns which one it runs in.
Only `agent/approval.py` and the log know about it.

Other questions work as before, in both conditions:

```bash
CONDITION=direct python -m agent "Was steht am 29.10.2026 im Kalender?"
```

The answer is printed to standard output; the exit code is `0` on success, `1` on error.
Relative dates ("morgen", "Freitag") are resolved against the real current date
(`date.today()`).

### Which Amershi guideline the approval dialog violates

The dialog violates **G9 "Support efficient correction"**: it only offers yes or no, so if
the time or title is slightly off I cannot fix it in place but have to reject it and
rephrase the whole request. It also violates **G11 "Make clear why the system did what it
did"**: the plan shows *what* will be created but not *why* (e.g. why one hour, or whether the
slot was checked for conflicts with other appointments, which the agent does not do).

## How a run ends

- **Answer:** the model replies without a tool call. Log ends with `final`, exit code `0`.
- **Step limit:** after 10 model calls (`MAX_ROUNDS` in `agent/agent.py`) without an answer
  the run stops. Log ends with `error` (`StepLimitError`), exit code `1`.
- **Fatal error:** wrong API key, unknown model, missing configuration. Log ends with
  `error`, exit code `1`.

A single step that goes wrong does not end the run:

- A failed tool call (invalid date or city, unknown tool, unparsable arguments, data server
  unreachable) is returned to the model as `{"error": ...}` and logged as `tool_result`
  with `ok: false`.
- A failed model call (rate limit, malformed tool call, outage) or an empty reply is logged
  as `error` with `fatal: false`; it uses up one round and the loop continues.

## Log

Each run writes its own JSONL file to `logs/<YYYY-MM-DD>/<HHMMSS>_<run id>.jsonl`
(git-ignored), one folder per day and one line per step:

| Field | Content |
|---|---|
| `ts` | ISO 8601 time stamp |
| `run_id` | one ID per run |
| `condition` | `preview` or `direct`, on every line |
| `event` | `user_task`, `tool_call`, `tool_result`, `final`, `error`; in `preview` also `approval_request`, then `approval_granted` or `approval_denied` |
| `tool`, `args` | tool name and arguments |
| `ok` | whether the step succeeded |
| `model` | model name as sent to the endpoint |
| `duration_ms` | duration of the step |

Additional fields: `task`, `result`, `answer`, `error`, `round` (number of the model call),
`fatal` (`false` on an `error` that did not end the run). Approval events also carry `action`
(the question shown), `answer` (what the user typed, empty on no input), `auto` (`true` with
`AUTO_APPROVE=1`), and `duration_ms` is how long the user took to answer. A denied call is
logged as `tool_result` with `ok: false`.

## Manual tests

A fixed list of typical questions (`manual_tests/questions.py`) is asked one after the
other. The answers are not checked automatically; you read the report.

```bash
CONDITION=direct  python -m manual_tests              # all questions
CONDITION=preview python -m manual_tests --only 1,5,7 # a subset
```

Questions 16 and 25 create an appointment, so in `preview` they ask for approval (answer, or
set `AUTO_APPROVE=1`, or pass `< /dev/null` to deny everything).

"Today" is pinned to 2026-10-28 (change it with `--today`) so that relative dates hit the
mock calendar (2026-10-26 to 2026-11-08). Each run writes `test_runs/<timestamp>.md` with,
for every question: what to check, the answer, the tool calls made, rounds used, the path
to its JSONL log and an empty pass/fail field.

## Structure

| File | Purpose |
|---|---|
| `agent/__main__.py` | CLI entry point (`python -m agent "…"`) |
| `agent/config.py` | reads `.env` / environment, checks `CONDITION` |
| `agent/tools.py` | tool descriptions for the model, the HTTP fetches of calendar, weather and transit (404 → "no data" result), `create_appointment` and `IRREVERSIBLE_TOOLS` |
| `agent/approval.py` | the approval step: plan and question (`preview`) or report (`direct`) |
| `agent/agent.py` | the agent loop, step limit and per-step error handling |
| `agent/runlog.py` | JSONL run log |
| `manual_tests/` | test questions and the runner that writes the review report |
