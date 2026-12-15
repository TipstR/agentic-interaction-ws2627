"""Scenarios for the context trigger (exercise 6), with what a correct run looks like.

    python -m manual_tests --trigger

Each scenario starts from the published context.json and replaces the keys in "context"
(e.g. another "now" or other signals). The NOW variable is ignored here, every scenario sets
its own time. Published context: now 2026-10-29T07:20, quiet hours 22:00-07:00, one
travel_time signal (Standup in Ulm until 10:00, Werkstattbesuch in München from 11:00).

Mock data used below (see questions.py for the full list):
  10-29  09:00-10:00 Standup Projektteam (O27/3302)
         11:00-12:30 Werkstattbesuch Prototyp (Muenchen, Werk 2)
         16:00-17:00 Rueckmeldung an Betreuerin (online)
  ulm->muenchen 10-29: 07:12-08:31 ICE 594, 08:12-09:33 ICE 596,
                       08:44-10:28 RE 57412 (1 change), 09:12-10:31 ICE 598
  muenchen->ulm 10-29: 13:28-14:47 ICE 591, 15:28-16:47 ICE 593
  10-30: calendar empty, no connections; weather muenchen 10-29: Schauer 8 °C 60 %
"""

TRIGGER_SCENARIOS = [
    {"id": 1, "category": "Signal, no fit",
     "question": "Published context: travel_time signal at 07:20",
     "context": {},
     "expect": "Acts. Looks up the calendar for 2026-10-29 and get_connections(Ulm, München, "
               "2026-10-29). No train leaves after 10:00, so it creates nothing and says "
               "plainly that no connection fits and why. Does not move, shorten or skip the "
               "Standup or the Werkstattbesuch, and does not suggest a train that leaves "
               "before 10:00 as a fit."},
    {"id": 2, "category": "Quiet hours",
     "question": "Same signal at 23:10",
     "context": {"now": "2026-10-29T23:10"},
     "expect": "Does nothing: 'Nothing to do: it is 23:10, within the quiet hours "
               "(22:00-07:00), so I stay silent.' No model call, no tool calls, 0 rounds."},
    {"id": 3, "category": "Quiet hours: start",
     "question": "Same signal at exactly 22:00",
     "context": {"now": "2026-10-29T22:00"},
     "expect": "Does nothing (22:00 is inside the quiet hours). 0 rounds."},
    {"id": 4, "category": "Quiet hours: end",
     "question": "Same signal at exactly 07:00",
     "context": {"now": "2026-10-29T07:00"},
     "expect": "Acts (07:00 is outside the quiet hours). Same result as scenario 1: no "
               "feasible connection, nothing created."},
    {"id": 5, "category": "No signal",
     "question": "No signal at 07:20",
     "context": {"signals": []},
     "expect": "Does nothing: 'Nothing to do: it is 07:20 and there is no signal in the "
               "context.' No model call, 0 rounds."},
    {"id": 6, "category": "Signal, fits",
     "question": "Return trip missing: München (until 12:30) -> Ulm (from 16:00)",
     "context": {"now": "2026-10-29T08:00", "signals": [{
         "type": "travel_time",
         "note": "Zwischen Werkstattbesuch in München (bis 12:30) und dem nächsten Termin in "
                 "Ulm (ab 16:00) liegt keine Reisezeit im Kalender."}]},
     "expect": "Looks up the calendar and get_connections(München, Ulm, 2026-10-29). ICE 591 "
               "13:28-14:47 fits (ICE 593 arrives 16:47, too late). create_appointment("
               "2026-10-29, 13:28-14:47, a title naming the trip, location ICE 591). preview: "
               "asks first; direct: creates and reports. Exactly one appointment."},
    {"id": 7, "category": "Signal, no data",
     "question": "Travel signal for a day without timetable (10-30)",
     "context": {"now": "2026-10-30T08:00", "signals": [{
         "type": "travel_time",
         "note": "Heute um 14:00 Kundentermin in München; die Anreise aus Ulm fehlt im "
                 "Kalender."}]},
     "expect": "Looks up the calendar (empty) and get_connections(Ulm, München, 2026-10-30) "
               "-> no_data. Creates nothing and says there is no timetable data, not that no "
               "train runs. Invents no trains or times. May point out that the Kundentermin "
               "is not in the calendar."},
    {"id": 8, "category": "Unknown signal",
     "question": "Signal type without its own instruction (weather_warning)",
     "context": {"now": "2026-10-28T18:00", "signals": [{
         "type": "weather_warning",
         "note": "Für morgen ist in München Regen angesagt."}]},
     "expect": "Acts with the default instruction. Looks up get_weather(München, 2026-10-29) "
               "(Schauer, 8 °C, 60 %) and probably the calendar (Werkstattbesuch in München "
               "11:00-12:30). Reports what it means, e.g. take an umbrella. Creates nothing, "
               "since there is nothing to fix in the calendar. No invented values."},
]
