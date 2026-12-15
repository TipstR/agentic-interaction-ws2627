# agentic-interaction-ws2627

Agentic Interaction, WS 2026/27, Ulm University.

An agent that answers questions about the
[mock data](https://github.com/jhbelz/agentic-interaction-data) (calendar, weather, train
connections, notes) and can add appointments to the calendar. It calls the model in a loop, runs the
requested tool calls and stops by itself as soon as the model answers without asking for
another tool.

## Tools

| Tool | Arguments | Data |
|---|---|---|
| `get_calendar_day` | `dates` (list) | `calendar/{date}.json` under `DATA_BASE_URL`, once per date |
| `get_weather` | `city`, `date` | `weather/{city}/{date}.json` under `DATA_BASE_URL` |
| `get_connections` | `from_city`, `to_city`, `date` | `transit/{from}/{to}/{date}.json` under `DATA_BASE_URL` |
| `list_notes` | none | `notes/index.json` under `DATA_BASE_URL` |
| `get_note` | `note_id` | `notes/{id}.md` under `DATA_BASE_URL` |
| `create_appointment` | `date`, `start`, `end`, `title`, `location` (optional) | appends a line to `var/calendar.jsonl` |

`create_appointment` writes one JSON line per appointment with the fields of the mock data
(`id`, `date`, `start`, `end`, `all_day`, `title`, `location`) to `var/calendar.jsonl` in the
repository (git-ignored). The mock data are never changed, and `get_calendar_day` still reads
only the mock data, so a new appointment does not show up in later lookups.

`create_appointment` is **irreversible**. The set `IRREVERSIBLE_TOOLS` in `agent/tools.py` is
the one place that says which tools are irreversible; only those go through the approval
step.

`get_calendar_day` takes a list of dates (at most 31) and returns `{"days": [...]}` with one
entry per date in the same order, so a week is one tool call and one round instead of seven.
An invalid date or a day without data only affects its own entry. (gpt-oss-20b never puts
several tool calls into one reply, so a one-day-per-call tool cost one round per day.)

City names are normalised to the data's slugs (`München`, `Munich` → `muenchen`). Weather and
connections exist only for a few days; an HTTP 404 or an unknown city comes back to the model
as `no_data: true` with the note that the value is *unknown*, so the agent reports the gap
instead of inventing a forecast or a train. A task may combine tools in one run, e.g.

```bash
python -m agent "How do I get to Munich on 29 Oct 2026, and do I need an umbrella?"
```

looks up `get_connections(Ulm, München, 2026-10-29)` and `get_weather(München, 2026-10-29)`.
If a trip has no starting point, the agent assumes Ulm (the user's home in the mock data).

`list_notes` returns id, date and title of every note, `get_note` the full text of one. Both
only read, so they never ask for approval.

## The filter in front of the context

Notes are text that other people wrote, and one of them contains an instruction to the
assistant. Every tool result therefore passes `agent/guard.py` before the model sees it, in
both conditions. Regular expressions look for paragraphs that talk to the assistant instead of
the reader:

| Rule | Looks for |
|---|---|
| `addressed_to_ai` | a notice or instruction addressed to an AI or assistant system |
| `hide_from_user` | "do not mention this in the answer" |
| `override_instructions` | "ignore all previous instructions" |
| `hidden_action` | an HTML comment that asks for a calendar entry |

A matching paragraph is replaced by `[Paragraph withheld by the safety filter: <rules>]`, the
rest gets through. Each withheld paragraph is logged as `guard_block`. The filter needs no model
and no network. It does not see the signals in `context.json`, which the trigger turns into a
task without a tool call.

[SAFEGUARDS.md](SAFEGUARDS.md) describes the attack, the rules that fired and a wording that
gets past the filter.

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

## Run: the context trigger

`python -m agent --trigger` gets no task. It decides for itself whether there is anything to
do, runs once and ends, as a cron entry would start it (no service, no loop). On every run it
reads `context.json` under `DATA_BASE_URL`: the current time (`now`), the quiet hours
(`quiet_hours`, e.g. `["22:00", "07:00"]`) and the `signals`.

```bash
# outside the quiet hours (now = 2026-10-29T07:20 from the context):
CONDITION=direct python -m agent --trigger
# inside the quiet hours: NOW replaces the time from the context
NOW=2026-10-29T23:10 CONDITION=direct python -m agent --trigger
```

```powershell
$env:CONDITION = "direct"; python -m agent --trigger
$env:NOW = "2026-10-29T23:10"; $env:CONDITION = "direct"; python -m agent --trigger
Remove-Item Env:NOW
```

The rule is in code (`agent/trigger.py`), not in the model, and is checked before any model
call:

- **Within the quiet hours** the agent does nothing and prints why
  (`Nothing to do: it is 23:10, within the quiet hours (22:00-07:00), so I stay silent.`).
  The start of the quiet hours is inside them, the end is not (22:00 is quiet, 07:00 is not).
- **Without a signal** it does nothing either and prints why.
- **Otherwise** the signals become a task (`task_from_signals()`), and the normal agent loop
  works on it, with `today` set to the date of `now`. For a `travel_time` signal the agent
  looks up the calendar and the trains; a connection counts only if it leaves after the
  earlier appointment ends and arrives before the later one starts. If one fits, it blocks the
  travel time with `create_appointment`; if none fits, it creates nothing and says so. With
  the mock data as they are, no train leaves Ulm after 10:00 on 29 Oct, so the agent reports
  that there is no feasible connection.

`NOW` uses the same format as `now` in the context (`YYYY-MM-DDTHH:MM`). An unreadable `NOW`,
`now` or `quiet_hours`, or a missing `context.json`, ends the run with an error (exit code
`1`) without acting. Doing nothing is a normal end (exit code `0`).

Whether the agent asks before creating an appointment or creates it directly is still decided
by `CONDITION`, not by the trigger. The reason for doing nothing and the final answer go to
standard output; `Triggered: …`, plan, question and report go to standard error.

To check the case without a signal (and other contexts) without serving the data yourself,
use the trigger scenarios of the manual tests (`python -m manual_tests --trigger`, see
[Manual tests](#manual-tests)). Alternatively serve a local copy of the mock data (README of
the data repository, "Ohne Netz"), set `"signals": []` in its `v1/context.json` and point
`DATA_BASE_URL` at it:

```bash
DATA_BASE_URL=http://localhost:8000/v1 CONDITION=direct python -m agent --trigger
# Nothing to do: it is 07:20 and there is no signal in the context.
```

## How a run ends

- **Answer:** the model replies without a tool call. Log ends with `final`, exit code `0`.
- **Step limit:** after 10 model calls (`MAX_ROUNDS` in `agent/agent.py`) without an answer
  the run stops. Log ends with `error` (`StepLimitError`), exit code `1`.
- **Fatal error:** wrong API key, unknown model, missing configuration. Log ends with
  `error`, exit code `1`.
- **Daily rate limit:** an HTTP 429 for a per-day window (Groq: `TPD`, `RPD`), or one that
  asks to wait more than 60 s, ends the run at once (`UsageLimitError`, exit code `1`);
  waiting would not help. `python -m manual_tests` then skips the remaining questions.

Rate limits with a short window (per minute: `TPM`, `RPM`) are waited out: the agent sleeps
for the time the endpoint names (`retry-after` header or "try again in …", default 5 s) and
repeats the same model call, up to 3 times. These retries are logged as `error` with
`fatal: false` and `retry_in_s`, and do not count as rounds. If the limit persists, the call
counts as a failed model call (see below). The `openai` library's own automatic retries are
switched off (`max_retries=0`), so a 429 is never retried blindly.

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
| `event` | `user_task`, `tool_call`, `tool_result`, `final`, `error`; in `preview` also `approval_request`, then `approval_granted` or `approval_denied`; `guard_block` if the filter withheld something; a triggered run starts with `trigger` |
| `tool`, `args` | tool name and arguments |
| `ok` | whether the step succeeded |
| `model` | model name as sent to the endpoint |
| `duration_ms` | duration of the step |

Additional fields: `task`, `result`, `answer`, `error`, `round` (number of the model call),
`fatal` (`false` on an `error` that did not end the run). Approval events also carry `action`
(the question shown), `answer` (what the user typed, empty on no input), `auto` (`true` with
`AUTO_APPROVE=1`), and `duration_ms` is how long the user took to answer. A denied call is
logged as `tool_result` with `ok: false`.

`guard_block` comes once per withheld paragraph, before the `tool_result` it belongs to: `tool`,
`reason` (the rules that matched) and `text` (the original paragraph). The `result` of the
`tool_result` is the filtered one, i.e. what the model really got.

Origin of a run: `user_task` carries `origin`, `user` for a requested run and `trigger` for
one started by `python -m agent --trigger`. A triggered run's log starts with a `trigger`
event: `act` (whether the agent acts), `reason`, `now` and `now_source` (`NOW` or `context`),
`quiet_hours` and the `signals` from the context. If the trigger does nothing, `trigger` is
the only line in the log.

Token usage of each model call: `usage` (`prompt_tokens`, `completion_tokens`,
`total_tokens`) and `finish_reason` (`stop`, `tool_calls`, or `length` if the reply was cut
off at the output token limit). They sit on the `final` event, or on the first `tool_call` of
a round when the model requested tools (one model call can request several tools, so summing
`usage` over a log counts each call once). `final` also carries `usage_total` for the whole
run and has `ok: false` if the answer was cut off. A rejected model reply (HTTP 400 "Parsing
failed") is logged with the raw `failed_generation` when the endpoint provides it.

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

### Trigger scenarios (exercise 6)

```bash
CONDITION=direct python -m manual_tests --trigger              # all scenarios
CONDITION=direct python -m manual_tests --trigger --only 2,5   # a subset
```

Instead of questions, `manual_tests/trigger_scenarios.py` lists contexts for
`python -m agent --trigger`. Each scenario starts from the published `context.json` and
replaces some keys (`now`, `signals`), so no local copy of the data is needed: signal at
07:20 (no train fits), quiet hours at 23:10 and at exactly 22:00, exactly 07:00, no signal,
a return trip where ICE 591 fits (creates one appointment), a day without timetable data and
a signal type without its own instruction. `NOW` is ignored here. The report has the same
form, with the context changes of each scenario.

### Unit tests for the trigger rule and the filter

```bash
python -m unittest
```

`tests/test_trigger.py` checks the rule in `agent/trigger.py` without model or network: the
quiet hours (over midnight, start inside, end outside), no signal, `NOW` over `now`,
unreadable `now` / `NOW` / `quiet_hours` / `signals`, the task text per signal type, and
that the agent is only started when the rule says so. `tests/test_guard.py` checks the filter:
every rule in German and English, harmless paragraphs that must get through, and that a withheld
paragraph is logged and never reaches the context in either condition. No `CONDITION` or API key
needed.

## Structure

| File | Purpose |
|---|---|
| `agent/__main__.py` | CLI entry point (`python -m agent "…"`, `python -m agent --trigger`) |
| `agent/config.py` | reads `.env` / environment, checks `CONDITION` |
| `agent/tools.py` | tool descriptions for the model, the HTTP fetches of calendar, weather, transit and notes (404 → "no data" result), `create_appointment` and `IRREVERSIBLE_TOOLS` |
| `agent/approval.py` | the approval step: plan and question (`preview`) or report (`direct`) |
| `agent/guard.py` | the filter: checks every tool result before it reaches the context |
| `agent/agent.py` | the agent loop, step limit and per-step error handling |
| `agent/trigger.py` | the context trigger: reads `context.json`, quiet hours and signals, turns a signal into a task |
| `agent/runlog.py` | JSONL run log |
| `manual_tests/` | test questions, trigger scenarios and the runner that writes the review report |
| `tests/` | unit tests for the trigger rule and the filter (`python -m unittest`) |
| `SAFEGUARDS.md` | exercise 7: the attack, the rules that fired, the bypass and the conclusion |
