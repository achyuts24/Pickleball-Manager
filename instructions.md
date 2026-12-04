# Project: Pickleball League & Tournament Manager (Django)

You are building a Django web app for a pickleball organizer who currently uses Swish. Swish limits her: it caps leagues at 12 games, won't let her control rounds, and doesn't let her set the variables herself. This app should let her (and other admins) define **any** number of teams/players, rounds, games, and timeframe, then generate the schedule, tell players where to be, collect scores, and produce standings.

Before writing code, read this whole prompt. Then reply with (1) a short implementation plan, (2) the proposed models and their relationships, and (3) any questions about the "Assumptions" section. Wait for my approval before starting Phase 1. After each phase, stop, summarize what was built, and tell me the exact commands to run.

---

## Tech stack & conventions
- Python 3.12+, **Django 5.2 LTS**
- SQLite for local dev, but write it so it works on PostgreSQL (no SQLite-only features). Configure via `DATABASE_URL` using `django-environ`, and keep secrets in `.env` (add `.env.example`, and keep `.env` out of git)
- Server-rendered Django templates + **HTMX** for small interactive pieces (score entry, live standings refresh). Use a simple CSS framework (Bootstrap 5 or Pico.css). No SPA/React.
- Must be mobile-friendly: players will use it courtside on their phones
- Project name: `pickleball_manager`. Apps: `accounts`, `leagues`, `scheduling`, `scoring`, `ai_assistant`
- `requirements.txt` with pinned versions
- Follow PEP 8, use type hints, keep business logic (scheduling, standings) in plain Python service modules (`services.py`), not in views, so it can be unit tested
- Use `transaction.atomic()` for anything that writes multiple rows (schedule generation, score confirmation)
- Use `select_related` / `prefetch_related` on list views to avoid N+1 queries

## Django requirements (do these explicitly)
1. **Custom user model first.** Create `accounts.User(AbstractUser)` and set `AUTH_USER_MODEL = "accounts.User"` **before the first `migrate`**. Fields: `email` (unique, used for login), `first_name`, `last_name`, `gender` (needed for mixed/gender doubles eligibility), `skill_level` (beginner/intermediate/advanced), `phone` (optional).
2. **Migrations workflow:** after every model change, run `python manage.py makemigrations <app>` then `python manage.py migrate`. Never edit an applied migration; create a new one. Commit migration files. Include a data migration that seeds the three Divisions and the event types.
3. **Authentication:**
   - Use Django's built-in auth views (`LoginView`, `LogoutView`, `PasswordResetView`, etc.) via `django.contrib.auth.urls`, with custom templates in `templates/registration/`
   - Signup view with a `UserCreationForm` subclass
   - Set `LOGIN_URL`, `LOGIN_REDIRECT_URL`, `LOGOUT_REDIRECT_URL` in settings
   - Logout must be a **POST** form (Django 5 requirement), not a GET link
4. **Access control:**
   - `@login_required` on all function-based views that need a logged-in user; `LoginRequiredMixin` on class-based views
   - Write a custom decorator `@organizer_required` (and an `OrganizerRequiredMixin`) in `accounts/decorators.py` that checks membership in an "Organizer" group or `is_superuser`, and returns 403 otherwise
   - Object-level checks: a player can only submit scores for matches they played in; an organizer can only edit competitions they're listed as an admin on
   - Spectator pages must **not** require login (read-only)
5. **Admin:** register every model in `admin.py` with `list_display`, `list_filter`, `search_fields`, and inlines where useful (Teams inline on Competition, Matches inline on Round)
6. **Forms:** Django `ModelForm`s with server-side validation in `clean()` (e.g. end date after start date, total games per week adds up, team size matches event type). CSRF tokens on every form.
7. Use the **messages framework** for success/error feedback
8. **Tests:** `pytest-django` (or Django `TestCase`). Required: schedule generator tests (every team plays the right number of games, no team double-booked in the same time slot, the 4-team / 16-game case works), standings calculation tests, permission tests (player can't edit another match, spectator can't POST, non-organizer gets 403)
9. `python manage.py createsuperuser` instructions in the README, plus a `seed_demo` management command that creates a sample league (4 teams, 4 weeks, 16 games) with fake players and some scores

---

## Roles
- **Organizer/Admin:** creates and edits competitions, generates and edits schedules, approves scores, manages registrations. **There must be support for multiple organizers.** A competition has a many-to-many `admins` field, and any organizer can add another organizer as co-admin.
- **Player:** registers for competitions, sees their schedule (when, which court, against whom), submits their own scores, sets how many games they want to play
- **Spectator:** anyone, no login. Views schedules, live scores, and standings. Cannot modify anything.

## Core domain
- **Division:** Beginner, Intermediate, Advanced
- **Event type:** Mixed Doubles (1M + 1F), Gender Doubles (Men's or Women's, both players the same gender), Scramble (see assumptions)
- **Competition** (one model, `format` field = `LEAGUE` or `TOURNAMENT`):
  - name, division, event type, format, admins (M2M), location/venue
  - start date, end date (a tournament can start and end on the same day)
  - number of teams/players (max capacity), registration open/close dates
  - **round-robin mode:** play each other once (single) or twice (double), OR **custom total game count**
  - **standings method:** chosen by the organizer: by win/loss record, or by total points scored. Tiebreakers in order: head-to-head, point differential, points scored.
  - game rules: points to win (11/15/21), win by 2 (yes/no)
  - status: Draft → Registration Open → Scheduled → In Progress → Completed
- **Session/Week:** a league is split into sessions (weeks or dates). The organizer sets **how many games happen in each session, and it can differ per session** (e.g. Week 1 = 5 games, Week 2 = 3 games…). Tournaments have one or more sessions on one day, each with a **time window** to finish that section (e.g. Pool Play 9:00–11:00).
- **Court:** courts available at the venue for each session
- **Round / Match:** each match has the session, time slot, court, team A, team B, and status (Scheduled, Score Submitted, Confirmed, Disputed, Forfeit)
- **Registration:** a player signs up for a specific competition (division + event type). Doubles: register as a pair or as "need a partner" (the organizer can pair them). Includes a **"desired number of games"** field.

## Scheduling engine (most important part; put it in `scheduling/services.py`)
The organizer fills out a "Create Competition" wizard: number of teams, timeframe (1 day / N weeks / custom dates), once vs. twice vs. custom total games, courts available, game length in minutes. The engine then:
1. Generates matchups using the **circle method** round-robin (handle odd team counts with a bye)
2. If a custom total exceeds a full round robin (e.g. **4 teams in a single round robin = 6 games, double = 12, she wants 16**), add extra rounds that keep the matchups balanced: repeat pairings evenly and keep the games-per-team count as equal as possible. If it can't be perfectly equal, show a warning explaining why.
3. Distributes games across sessions using the organizer's per-session counts. Provide a **"suggest split"** button that divides games evenly, which she can then override per week.
4. Assigns courts and time slots so **no team plays two matches at once** and court capacity isn't exceeded. For tournaments, it must fit in the allotted time window, or warn with how much extra time or how many extra courts are needed.
5. Respects each player's "desired games" where possible, mainly for scramble/individual formats. Report any player whose request couldn't be met.
6. Shows a **preview** before saving; nothing is written until the organizer clicks Confirm. After that the organizer can manually edit any match (swap teams, change court/time) and regenerate unplayed rounds only, without overwriting completed matches.

## "Where do I need to be" (player view)
- "My Schedule" page: upcoming matches with date, time, **court number**, partner, opponents, and a countdown to the next game
- Session page per week/day: a court-by-time grid showing who is on which court
- Optional: email reminder the day before (Django email backend; console backend in dev)

## Scoring
- Either team in a match can submit the score (logged-in players in that match only)
- The opposing team confirms → status Confirmed. If they disagree → Disputed, and an organizer resolves it.
- Organizers can enter or override any score directly, and every change is logged (who, when, old → new) in a `ScoreAuditLog` model
- Optional setting per competition: auto-confirm after X hours if the opponent doesn't respond
- Validate scores against the game rules (e.g. to 11, win by 2)

## Standings / Leaderboard
- Calculated from all **confirmed** matches across all sessions (`scoring/services.py`)
- Columns: rank, team/player, GP, W, L, win %, points for, points against, point differential
- Sorted by the organizer's chosen method + tiebreakers
- Filter by session/week or show cumulative
- Public spectator URL (e.g. `/c/<slug>/standings/`) that auto-refreshes with HTMX polling every 30s

## Spectator mode
- Public read-only pages: competition overview, schedule, live scores, standings, bracket/results
- Shareable link + QR code for the venue
- No login, no forms; every POST on these routes returns 405

## AI assistant (Phase 5, optional, behind a feature flag)
The client likes Swish's AI that creates leagues from plain language. Build an "Ask AI" box on the Create Competition page:
- The organizer types e.g. *"4 week intermediate mixed doubles league, 4 teams, 16 games total, 5 games week 1, play everyone at least twice, standings by total points"*
- Call the Anthropic API (`anthropic` Python SDK; `ANTHROPIC_API_KEY` and `ANTHROPIC_MODEL` from env, default `claude-sonnet-5-5`) with a tool/JSON schema that returns the competition settings fields
- **AI only pre-fills the form.** The organizer reviews and submits. The AI never writes to the database directly.
- Second feature: "Ask about my league" (e.g. *"who has the most wins in week 2?"*, *"which team hasn't played Team B yet?"*). Pass a compact JSON summary of that competition's standings/schedule as context. Read-only.
- If `AI_ENABLED=False` or no API key, hide the feature cleanly

---

## Assumptions (flag these back to me if you think they're wrong)
- **Scramble** = individual sign-up; partners rotate each round so players play with different partners; standings are per individual player, not per team
- **Gender doubles** = separate Men's and Women's brackets
- Standings default to win/loss, but the organizer can switch to total points per competition
- Players can only register for competitions matching their skill level unless an organizer overrides
- One venue per competition for v1

## Approved decisions (2026-11-30; these refine the spec above)
- **Python:** build the venv with Python 3.12 (`/usr/local/bin/python3.12`); the system `python3` is 3.7 and can't run Django 5.2.
- **Login:** `User` has no `username` field; `USERNAME_FIELD = "email"`, with a custom manager.
- **Gender:** choices are Male / Female / Other or prefer not to say. "Other" players need an organizer override to join an event.
- **Skill level:** set at signup; after that only organizers can change it. For pairs, both players must be eligible unless an organizer overrides.
- **Event types (seeded):** Mixed Doubles, Men's Doubles, Women's Doubles. Gender doubles means separate Men's and Women's competitions, one per bracket (organizers can duplicate a competition). Scramble was removed (see Simplification below).
- **"Games" in custom totals = matches.** 4 teams / 16 games = 16 matches; each team plays 8 (the double round robin plus the cycle A–B, B–C, C–D, D–A).
- **One game per match** (to 11/15/21); no best-of-3 in v1.
- **Head-to-head with 3+ teams tied:** compare head-to-head records among the tied teams only, then point differential, then points scored.
- **Tournaments in v1:** round-robin pool play only, one pool per competition; the spectator "bracket/results" page shows results grouped by session. No elimination playoffs.
- **Desired games:** collected at registration and shown to the organizer; informational only (the scheduler doesn't use it).
- **Organizers:** a superuser adds people to the "Organizer" group in the admin. The co-admin picker only lists existing organizers. The creator is automatically added as an admin.
- **Status transitions:** → Scheduled when a schedule is confirmed, and → In Progress when the first score is confirmed, both automatic. Draft → Registration Open and → Completed are manual buttons.
- **Regenerate:** the whole schedule can be regenerated until the first score is entered; after that, the organizer edits matches one at a time.
- **Time zone:** set by the `TIME_ZONE` env var, default `America/New_York`.
- **Email reminders:** a `send_reminders` management command (Phase 4), using the console email backend in dev.
- **Data model:** `Round` = one time slot inside a `Session`. `MatchPlayer(match, player, side)` lists the players in each match and is used for "is this my match?" permission checks. Venue is stored as fields on `Competition`.

## Simplification (approved 2026-12-03)
The app was simplified so the code is easier to explain. These parts of the spec above were removed:
- **Scramble** (individual sign-up with rotating partners and per-player standings). All events are doubles.
- **Auto-confirm after X hours** (the per-competition setting and the `auto_confirm_scores` command).
- **"Regenerate unplayed rounds only".** Replaced by: regenerate the whole schedule until the first score exists.
- **Extra-courts calculation** for time windows. The preview now just says how many minutes a session runs over.
- **Automatic rescaling** of per-session game counts. If they don't add up to the total, the organizer is told to fix them.
- **Technical safeguards:** database row locks and stale-preview fingerprints (writes still use `transaction.atomic()`).
- **HTMX for score entry** (score forms now post normally). HTMX is kept only for auto-refreshing standings and live scores.
- **AI assistant** is kept (both features), with simpler code and no refusal-fallback configuration.

## Build phases (stop after each)
1. **Setup:** project skeleton, settings with env vars, custom User, auth (login/logout/signup/password reset), `@organizer_required` decorator, base template + nav, initial `makemigrations`/`migrate`, admin
2. **Competitions & registration:** Competition/Division/Session/Court/Team/Registration models, organizer create/edit wizard, co-admin management, player registration flow
3. **Scheduling engine:** generator service + tests, preview/confirm, manual edits, My Schedule page, session court grid
4. **Scoring & standings:** score submission/confirmation/dispute, audit log, standings service + tests, spectator pages
5. **AI assistant + polish:** natural-language competition setup, league Q&A, `seed_demo` command, README with setup steps

## Definition of done
- `python manage.py check` passes with no warnings; `python manage.py makemigrations --check` reports no pending changes
- All tests pass
- README covers: clone → venv → `pip install -r requirements.txt` → copy `.env.example` → `makemigrations` → `migrate` → `createsuperuser` → `seed_demo` → `runserver`
- Demo scenario works end to end: create a 4-team, 4-week league with 16 games split 5/4/4/3, generate the schedule, log scores as players, confirm, view standings as a logged-out spectator