"""AI assistant (optional; hidden unless AI_ENABLED=True and an API key is set).

Two features, both read-only:

1. ``draft_competition`` - the organizer describes a league in plain words; Claude returns
   form values as JSON. They only PRE-FILL the wizard; the organizer reviews and saves.
2. ``ask_about_competition`` - answers questions like "who has the most wins?" using a
   JSON summary of the competition's schedule, scores and standings.

Neither feature writes to the database.
"""

from __future__ import annotations

import json

import anthropic
from django.conf import settings

from leagues.models import Competition, Division, EventType
from leagues.services import expected_total_games, suggest_split

MAX_QUESTION_CHARS = 500


class AIError(Exception):
    """A problem talking to the AI, with a message we can show the user."""


def ai_available() -> bool:
    return bool(settings.AI_ENABLED)


def _client() -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)


def ask_claude(system: str, user_message: str, output_format: dict | None = None) -> str:
    """Send one message to Claude and return its text reply.

    `output_format` (a JSON schema) makes Claude reply with JSON that matches the schema.
    """
    if not ai_available():
        raise AIError("The AI assistant is turned off.")
    output_config: dict = {"effort": "low"}
    if output_format:
        output_config["format"] = {"type": "json_schema", "schema": output_format}
    try:
        response = _client().messages.create(
            model=settings.ANTHROPIC_MODEL,
            max_tokens=4000,
            system=system,
            messages=[{"role": "user", "content": user_message}],
            output_config=output_config,
        )
    except anthropic.AuthenticationError as exc:
        raise AIError("The AI service rejected the API key. Check ANTHROPIC_API_KEY.") from exc
    except anthropic.APIConnectionError as exc:
        raise AIError("Couldn't reach the AI service. Check the internet connection.") from exc
    except anthropic.APIError as exc:
        raise AIError("The AI service had a problem. Please try again.") from exc

    if response.stop_reason == "refusal":
        raise AIError("The AI declined this request. Try rephrasing it.")
    text = "".join(block.text for block in response.content if block.type == "text").strip()
    if not text:
        raise AIError("The AI returned an empty answer. Try again.")
    return text


# =============================================================================
# 1) Plain-language description -> suggested form values
# =============================================================================

# The JSON shape Claude must return. Every field is optional except "notes",
# so Claude leaves out anything the organizer didn't mention.
COMPETITION_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "format": {"type": "string", "enum": ["LEAGUE", "TOURNAMENT"]},
        "division": {"type": "string", "enum": ["beginner", "intermediate", "advanced"]},
        "event_type": {"type": "string", "enum": ["mixed-doubles", "mens-doubles", "womens-doubles"]},
        "venue_name": {"type": "string"},
        "capacity": {"type": "integer", "description": "Number of teams."},
        "rr_mode": {"type": "string", "enum": ["SINGLE", "DOUBLE", "CUSTOM"]},
        "custom_total_games": {"type": "integer"},
        "standings_method": {"type": "string", "enum": ["WIN_LOSS", "POINTS"]},
        "points_to_win": {"type": "integer", "enum": [11, 15, 21]},
        "num_weeks": {"type": "integer"},
        "courts": {"type": "integer"},
        "session_games": {"type": "array", "items": {"type": "integer"}},
        "notes": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["notes"],
    "additionalProperties": False,
}

DRAFT_SYSTEM = """You turn a pickleball organizer's description into settings for a competition form.
Only fill fields the description states or clearly implies; leave everything else out.
- capacity = number of teams.
- rr_mode: SINGLE = everyone plays everyone once, DOUBLE = twice, CUSTOM = a specific total
  number of games (put it in custom_total_games). With n teams a single round robin is n*(n-1)/2 games.
- "standings by total points" -> POINTS; "by wins" or "record" -> WIN_LOSS.
- session_games = games per week in order; if only some weeks are given, list just those.
- notes = short sentences about assumptions you made or requests the form can't express."""


def clean_draft(raw: dict) -> dict:
    """Keep only values that fit our real form choices. Returns {"basics", "dates", "courts", "session_games", "notes"}."""
    basics: dict = {}
    dates: dict = {}
    notes = [str(n) for n in raw.get("notes", [])][:8]

    for field in ("name", "venue_name"):
        if isinstance(raw.get(field), str) and raw[field].strip():
            basics[field] = raw[field].strip()[:120]
    if raw.get("format") in Competition.Format.values:
        basics["format"] = raw["format"]
    if raw.get("standings_method") in Competition.StandingsMethod.values:
        basics["standings_method"] = raw["standings_method"]
    if raw.get("points_to_win") in (11, 15, 21):
        basics["points_to_win"] = raw["points_to_win"]
    division = Division.objects.filter(slug=raw.get("division")).first()
    if division:
        basics["division"] = division.pk
    event = EventType.objects.filter(slug=raw.get("event_type")).first()
    if event:
        basics["event_type"] = event.pk
    if isinstance(raw.get("capacity"), int) and 2 <= raw["capacity"] <= 100:
        basics["capacity"] = raw["capacity"]

    if raw.get("rr_mode") in Competition.RoundRobinMode.values:
        dates["rr_mode"] = raw["rr_mode"]
    if isinstance(raw.get("custom_total_games"), int) and raw["custom_total_games"] > 0:
        dates["rr_mode"] = "CUSTOM"
        dates["custom_total_games"] = raw["custom_total_games"]
    if isinstance(raw.get("num_weeks"), int) and 1 <= raw["num_weeks"] <= 52:
        dates["timeframe"] = "WEEKLY"
        dates["num_weeks"] = raw["num_weeks"]

    courts = raw.get("courts") if isinstance(raw.get("courts"), int) and 1 <= raw["courts"] <= 50 else None

    # Games per week: if only the first few weeks were given, split the rest evenly.
    session_games = [g for g in raw.get("session_games", []) if isinstance(g, int) and g >= 0]
    weeks = dates.get("num_weeks")
    if session_games and weeks and basics.get("capacity"):
        total = expected_total_games(Competition(
            capacity=basics["capacity"], rr_mode=dates.get("rr_mode", "SINGLE"),
            custom_total_games=dates.get("custom_total_games"),
        ))
        if len(session_games) < weeks and sum(session_games) <= total:
            session_games += suggest_split(total - sum(session_games), weeks - len(session_games))
            notes.append(f"Split the remaining games evenly: {'/'.join(map(str, session_games))}.")
        session_games = session_games[:weeks]

    return {"basics": basics, "dates": dates, "courts": courts, "session_games": session_games, "notes": notes}


def draft_competition(description: str) -> dict:
    """Ask Claude for form values. Returns suggestions only; nothing is saved."""
    if not description.strip():
        raise AIError("Describe the competition you want to set up.")
    reply = ask_claude(DRAFT_SYSTEM, description.strip()[:2000], output_format=COMPETITION_SCHEMA)
    try:
        raw = json.loads(reply)
    except json.JSONDecodeError as exc:
        raise AIError("The AI's answer wasn't in the expected format. Try again.") from exc
    return clean_draft(raw)


# =============================================================================
# 2) "Ask about this competition"
# =============================================================================

ASK_SYSTEM = """You answer questions about one pickleball competition using only the JSON data given.
Be brief and specific (team names, numbers, weeks). If the data doesn't contain the answer, say so.
Only confirmed results count toward standings. You can't change anything in the app."""


def competition_summary(comp: Competition) -> dict:
    """A small JSON-friendly snapshot of the competition for Claude to read."""
    from scheduling.models import Match
    from scoring.services import build_standings

    matches = Match.objects.filter(round__session__competition=comp).select_related(
        "round__session", "court", "team_a", "team_b"
    ).order_by("round__session__number", "round__start_time")
    return {
        "competition": comp.name,
        "status": comp.get_status_display(),
        "standings_method": comp.get_standings_method_display(),
        "standings": [
            {"rank": r.rank, "team": r.name, "played": r.gp, "wins": r.w, "losses": r.l,
             "points_for": r.pf, "points_against": r.pa}
            for r in build_standings(comp)
        ],
        "matches": [
            {
                "week": m.round.session.name,
                "date": m.round.session.date.isoformat(),
                "time": m.round.start_time.strftime("%H:%M"),
                "court": m.court.name,
                "team_a": m.team_a.name,
                "team_b": m.team_b.name,
                "status": m.get_status_display(),
                "score": f"{m.score_a}-{m.score_b}" if m.score_a is not None else None,
            }
            for m in matches
        ],
    }


def ask_about_competition(comp: Competition, question: str) -> str:
    question = question.strip()
    if not question:
        raise AIError("Type a question about this competition.")
    if len(question) > MAX_QUESTION_CHARS:
        raise AIError(f"Keep questions under {MAX_QUESTION_CHARS} characters.")
    data = json.dumps(competition_summary(comp))
    return ask_claude(ASK_SYSTEM, f"Competition data:\n{data}\n\nQuestion: {question}")
