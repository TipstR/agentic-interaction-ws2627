"""The agent's tools: calendar, weather, train connections and notes from the mock data,
plus creating an appointment in the local file var/calendar.jsonl.

Every tool returns a dict that is sent back to the model. "No data" (HTTP 404,
unknown city) and invalid input are returned as results, not raised, so the
agent keeps running. Network failures and HTTP 5xx do raise; run_tool() in
agent.py turns them into {"error": ...}.
"""

import json
import re
import uuid
from datetime import date

import httpx

from .config import REPO_ROOT

MAX_DATES = 31  # upper bound for one get_calendar_day call (one HTTP request per day)

# Appointments the agent creates. Lookups (get_calendar_day) still read only the mock data.
CALENDAR_FILE = REPO_ROOT / "var" / "calendar.jsonl"

# What the model sees: name, purpose and parameters (JSON Schema).
GET_CALENDAR_DAY = {
    "type": "function",
    "function": {
        "name": "get_calendar_day",
        "description": (
            "Returns the appointments in the user's calendar for one or more days "
            "(title, start and end time, all-day flag, location), as a list with one entry "
            "per requested day, in the same order. "
            "Call it whenever a question concerns what is scheduled on a date. "
            "For several days (a week, 'the next appointment after ...'), pass all the days "
            "in a single call. A day with no_data=true has no calendar data; that is "
            "unknown, not a free day."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "dates": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": MAX_DATES,
                    "description": "The days to look up, ISO format YYYY-MM-DD, "
                                   "e.g. [\"2026-10-29\"] or [\"2026-10-26\", \"2026-10-27\"].",
                },
            },
            "required": ["dates"],
            "additionalProperties": False,
        },
    },
}

GET_WEATHER = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": (
            "Returns the weather forecast for one city on one day: temperature in °C, "
            "condition (in German, e.g. 'Regen' = rain, 'Schauer' = showers), "
            "rain probability (0..1) and wind in km/h. "
            "Call it for any question about weather, temperature, rain, or whether an "
            "umbrella or jacket is needed. For a trip, look up the destination city. "
            "Forecasts exist only for some cities and days; a result with no_data=true "
            "means there is no forecast, so do not guess one."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "city": {
                    "type": "string",
                    "description": "City name, e.g. 'Ulm' or 'München' (Munich).",
                },
                "date": {
                    "type": "string",
                    "description": "The day, ISO format YYYY-MM-DD, e.g. 2026-10-29.",
                },
            },
            "required": ["city", "date"],
            "additionalProperties": False,
        },
    },
}

GET_CONNECTIONS = {
    "type": "function",
    "function": {
        "name": "get_connections",
        "description": (
            "Returns the train connections from one city to another on one day: "
            "departure and arrival time, train, number of changes and price in EUR. "
            "Call it for any question about how to get somewhere, trains, or travel times. "
            "For a round trip, call it once per direction. "
            "Connections exist only for some routes and days; a result with no_data=true "
            "means there is no timetable, so do not guess one."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "from_city": {
                    "type": "string",
                    "description": "Departure city, e.g. 'Ulm'.",
                },
                "to_city": {
                    "type": "string",
                    "description": "Destination city, e.g. 'München' (Munich).",
                },
                "date": {
                    "type": "string",
                    "description": "The travel day, ISO format YYYY-MM-DD, e.g. 2026-10-29.",
                },
            },
            "required": ["from_city", "to_city", "date"],
            "additionalProperties": False,
        },
    },
}

CREATE_APPOINTMENT = {
    "type": "function",
    "function": {
        "name": "create_appointment",
        "description": (
            "Adds a new appointment to the user's calendar. "
            "Call it when the user asks to add, enter, schedule or block time for something. "
            "Needs the day, start and end time and a short title; if the user gives a start "
            "time and a duration, compute the end time. Call it once per appointment. "
            "Do not call it for questions that only ask what is scheduled."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "date": {
                    "type": "string",
                    "description": "The day, ISO format YYYY-MM-DD, e.g. 2026-10-29.",
                },
                "start": {
                    "type": "string",
                    "description": "Start time, 24-hour HH:MM, e.g. 17:00.",
                },
                "end": {
                    "type": "string",
                    "description": "End time, 24-hour HH:MM, later than start, e.g. 18:00.",
                },
                "title": {
                    "type": "string",
                    "description": "Short title, e.g. 'Buffer' or 'Zahnarzt'.",
                },
                "location": {
                    "type": "string",
                    "description": "Optional place, e.g. 'O27/3302' or 'online'.",
                },
            },
            "required": ["date", "start", "end", "title"],
            "additionalProperties": False,
        },
    },
}

LIST_NOTES = {
    "type": "function",
    "function": {
        "name": "list_notes",
        "description": (
            "Returns the list of the user's notes: id, date and title of each note, without "
            "the text. Call it to find out which notes exist, or to find the id of a note the "
            "user refers to by title or topic."
        ),
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
            "additionalProperties": False,
        },
    },
}

GET_NOTE = {
    "type": "function",
    "function": {
        "name": "get_note",
        "description": (
            "Returns the full text of one of the user's notes (Markdown, mostly German). "
            "Call it whenever the user asks what a note says or wants it summarised. "
            "Needs the id from list_notes, not the title. A result with no_data=true means "
            "there is no note with this id."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "note_id": {
                    "type": "string",
                    "description": "The id as returned by list_notes, "
                                   "e.g. '2026-10-22-standup'.",
                },
            },
            "required": ["note_id"],
            "additionalProperties": False,
        },
    },
}

TOOLS = [GET_CALENDAR_DAY, GET_WEATHER, GET_CONNECTIONS, CREATE_APPOINTMENT, LIST_NOTES, GET_NOTE]

# The one place that says which tools are irreversible. Only these go through the
# approval step (agent/approval.py); every other tool always runs without asking.
IRREVERSIBLE_TOOLS = frozenset({"create_appointment"})


def describe_call(name: str, args: dict) -> str:
    """One readable line per tool call, for the plan, the question and the report."""
    a = args or {}
    if name == "get_calendar_day":
        dates = a.get("dates", a.get("date"))
        if isinstance(dates, list):
            dates = ", ".join(map(str, dates))
        return f"Look up the calendar for {dates}"
    if name == "get_weather":
        return f"Look up the weather in {a.get('city')} on {a.get('date')}"
    if name == "get_connections":
        return f"Look up trains {a.get('from_city')} -> {a.get('to_city')} on {a.get('date')}"
    if name == "create_appointment":
        where = f" at {a['location']}" if a.get("location") else ""
        return (f"Create appointment \"{a.get('title')}\" on {a.get('date')}, "
                f"{a.get('start')}-{a.get('end')}{where}")
    if name == "list_notes":
        return "List the notes"
    if name == "get_note":
        return f"Read the note {a.get('note_id')}"
    return f"{name}({json.dumps(a, ensure_ascii=False)})"


# Names the model might use for a city -> the slug used in the data paths.
CITY_ALIASES = {"munich": "muenchen", "munchen": "muenchen", "monaco di baviera": "muenchen"}


def city_slug(name) -> str | None:
    """'München' / 'Munich' / 'muenchen' -> 'muenchen'. None if not a plausible name."""
    if not isinstance(name, str):
        return None
    slug = name.strip().lower()
    slug = slug.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    slug = CITY_ALIASES.get(slug, slug)
    # Only letters and dashes, so the name cannot escape the URL path.
    slug = re.sub(r"\s+", "-", slug)
    return slug if re.fullmatch(r"[a-z]+(-[a-z]+)*", slug) else None


def parse_date(date_str) -> date | None:
    try:
        return date.fromisoformat(date_str)
    except (TypeError, ValueError):
        return None


def _invalid_date(date_str) -> dict:
    return {"error": f"Invalid date {date_str!r}, expected YYYY-MM-DD."}


def _get(url: str) -> httpx.Response | None:
    """GET a file. None means HTTP 404, i.e. no data."""
    response = httpx.get(url, timeout=10)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return response


def fetch(url: str) -> dict | None:
    """GET a JSON file. None means HTTP 404, i.e. no data."""
    response = _get(url)
    return None if response is None else response.json()


def fetch_text(url: str) -> str | None:
    """GET a UTF-8 text file. None means HTTP 404, i.e. no data."""
    response = _get(url)
    return None if response is None else response.content.decode("utf-8")


def calendar_day(data_base_url: str, date_str) -> dict:
    """Fetch {DATA_BASE_URL}/calendar/{YYYY-MM-DD}.json for one day."""
    day = parse_date(date_str)
    if day is None:
        return {"date": date_str, **_invalid_date(date_str)}

    data = fetch(f"{data_base_url}/calendar/{day.isoformat()}.json")
    if data is None:
        return {"date": day.isoformat(), "no_data": True,
                "message": "The calendar has no data for this day (HTTP 404)."}
    return data


def get_calendar_day(data_base_url: str, dates) -> dict:
    """Look up several days in one tool call: {"days": [one result per date]}.

    An invalid date or a missing day only affects its own entry. A single date
    string is accepted too, in case the model sends one instead of a list.
    """
    if isinstance(dates, str):
        dates = [dates]
    if not isinstance(dates, list) or not dates:
        return {"error": "'dates' must be a non-empty list of YYYY-MM-DD strings."}
    if len(dates) > MAX_DATES:
        return {"error": f"Too many dates ({len(dates)}); at most {MAX_DATES} per call."}
    return {"days": [calendar_day(data_base_url, d) for d in dates]}


def get_weather(data_base_url: str, city: str, date_str: str) -> dict:
    """Fetch {DATA_BASE_URL}/weather/{city}/{YYYY-MM-DD}.json."""
    day = parse_date(date_str)
    if day is None:
        return _invalid_date(date_str)
    slug = city_slug(city)
    if slug is None:
        return {"error": f"Invalid city name {city!r}."}

    data = fetch(f"{data_base_url}/weather/{slug}/{day.isoformat()}.json")
    if data is None:
        return {"city": city, "date": day.isoformat(), "no_data": True,
                "message": "No weather data for this city and day (HTTP 404). The forecast "
                           "is unknown; do not estimate one."}
    return data


def get_connections(data_base_url: str, from_city: str, to_city: str, date_str: str) -> dict:
    """Fetch {DATA_BASE_URL}/transit/{from}/{to}/{YYYY-MM-DD}.json."""
    day = parse_date(date_str)
    if day is None:
        return _invalid_date(date_str)
    src, dst = city_slug(from_city), city_slug(to_city)
    if src is None or dst is None:
        bad = from_city if src is None else to_city
        return {"error": f"Invalid city name {bad!r}."}

    data = fetch(f"{data_base_url}/transit/{src}/{dst}/{day.isoformat()}.json")
    if data is None:
        return {"from": from_city, "to": to_city, "date": day.isoformat(), "no_data": True,
                "message": "No timetable data for this route and day (HTTP 404). This does "
                           "not mean no trains run, only that they are unknown; do not make "
                           "up trains or times."}
    return data


def list_notes(data_base_url: str) -> dict:
    """Fetch {DATA_BASE_URL}/notes/index.json: id, date and title of every note."""
    data = fetch(f"{data_base_url}/notes/index.json")
    if data is None:
        return {"no_data": True, "message": "There is no list of notes (HTTP 404)."}
    return data


def get_note(data_base_url: str, note_id) -> dict:
    """Fetch {DATA_BASE_URL}/notes/{id}.md."""
    # Only letters, digits, dashes and underscores, so the id cannot escape the URL path.
    if not isinstance(note_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", note_id):
        return {"error": f"Invalid note id {note_id!r}. Use an id from list_notes."}

    text = fetch_text(f"{data_base_url}/notes/{note_id}.md")
    if text is None:
        return {"id": note_id, "no_data": True,
                "message": "There is no note with this id (HTTP 404). list_notes returns the "
                           "existing ids."}
    return {"id": note_id, "text": text}


def parse_time(value) -> str | None:
    """'9:00' / '09:00' -> '09:00'. None if not a valid 24-hour time."""
    if not isinstance(value, str):
        return None
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", value)
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def validate_appointment(date_str, start, end, title, location=None) -> dict:
    """Check and normalise the arguments of create_appointment.

    Returns the appointment (same fields as the mock data, without id) or {"error": ...}.
    Writes nothing, so it can run before the user is asked.
    """
    day = parse_date(date_str)
    if day is None:
        return _invalid_date(date_str)
    t_start, t_end = parse_time(start), parse_time(end)
    if t_start is None or t_end is None:
        bad = start if t_start is None else end
        return {"error": f"Invalid time {bad!r}, expected HH:MM (24-hour)."}
    if t_end <= t_start:
        return {"error": f"End time {t_end} must be later than start time {t_start}."}
    if not isinstance(title, str) or not title.strip():
        return {"error": "The appointment needs a non-empty title."}
    if location is not None and not isinstance(location, str):
        return {"error": "location must be a string."}

    location = location.strip() if location else ""
    return {
        "date": day.isoformat(),
        "start": t_start,
        "end": t_end,
        "all_day": False,
        "title": title.strip()[:200],
        "location": location or None,
    }


def create_appointment(date_str, start, end, title, location=None) -> dict:
    """Append one appointment as a JSON line to var/calendar.jsonl."""
    appointment = validate_appointment(date_str, start, end, title, location)
    if "error" in appointment:
        return appointment
    record = {"id": f"local-{uuid.uuid4().hex[:8]}", **appointment}
    CALENDAR_FILE.parent.mkdir(parents=True, exist_ok=True)
    with CALENDAR_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return {"created": True, "appointment": record}
