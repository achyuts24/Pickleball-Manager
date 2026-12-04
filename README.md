# Pickleball League & Tournament Manager

**Author:** Achyut Srinivasan

A Django web app for running pickleball leagues and tournaments. Organizers create a competition,
players register, the app builds the schedule (who plays whom, on which court, at what time),
players enter scores, and anyone can follow the standings on a public page.

Built with Python 3.12, Django 5.2 and Bootstrap 5.

---

## How to run it

You need **Python 3.12 or newer**. Check with `python3 --version` (Windows: `python --version`).
If it's older, install the latest Python from <https://www.python.org/downloads/>.

Open a terminal in the project folder (the one containing `manage.py`) and run these commands.

### Mac / Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python manage.py makemigrations
python manage.py migrate
python manage.py createsuperuser
python manage.py seed_demo
python manage.py runserver
```

### Windows (Command Prompt)

```bat
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
python manage.py makemigrations
python manage.py migrate
python manage.py createsuperuser
python manage.py seed_demo
python manage.py runserver
```

Then open **<http://127.0.0.1:8000>** in a browser. Press `Ctrl+C` in the terminal to stop the server.

What each step does:

| Command | What it does |
|---|---|
| `python -m venv .venv` and `activate` | Creates and turns on a private Python environment for this project |
| `pip install -r requirements.txt` | Installs Django and the other libraries |
| `copy`/`cp .env.example .env` | Creates the settings file (works as-is; no editing needed) |
| `python manage.py makemigrations` | Checks for model changes; it should say "No changes detected" |
| `python manage.py migrate` | Creates the database (`db.sqlite3`) |
| `python manage.py createsuperuser` | Creates your own admin account for `/admin/` (asks for email, name and password). Optional: the demo accounts below work without it |
| `python manage.py seed_demo` | Adds a demo league with teams, a schedule and some scores |
| `python manage.py runserver` | Starts the website on your computer |

To run it again later, you only need to activate the environment (`source .venv/bin/activate`,
or `.venv\Scripts\activate` on Windows) and run `python manage.py runserver`.

### Demo logins

Every demo account's password is **`pickleball123`**.

| Email | What you can do |
|---|---|
| `organizer@demo.test` | Organizer: create and manage competitions, schedules, scores |
| `alex@demo.test` | Player: see *My schedule*, enter and confirm scores |
| `newbie@demo.test` | Beginner player: shows that skill levels are checked at registration |

The other players are `bea@`, `carl@`, `dana@`, `eli@`, `fay@`, `gus@` and `hana@demo.test`.

**No login needed:** the public page for the demo league is
<http://127.0.0.1:8000/c/demo-winter-mixed-league/>.

### Admin site

Log in at <http://127.0.0.1:8000/admin/> with the account you made in `createsuperuser`. To make
someone an organizer, open **Users**, add them to the **Organizer** group, and save.

### Running the tests

```bash
pytest
```

---

## Things to try

1. **Organizer:** log in as `organizer@demo.test`, then go to **Organizer → Demo Winter Mixed League**.
   - **Schedule:** the court × time grid for each week; click **Edit** on a match to move it.
   - **Scores:** one disputed score and one waiting for confirmation. Open the disputed one and
     enter the correct score.
   - **+ Create competition:** the 4-step wizard (basics, dates, courts, games per week). Try
     **Suggest split** on the last step.
2. **Player:** log in as `alex@demo.test` and open **My schedule**: next game countdown, court,
   partner and opponents. Open a match to enter a score; the other team then confirms or disputes it.
3. **Spectator:** log out and open the public page. Standings refresh every 30 seconds, and the
   overview has a QR code to share.

---

## Features

- **Accounts:** sign up and log in with email, password reset, and organizer-only pages.
- **Competitions:** leagues or one-day tournaments; Beginner / Intermediate / Advanced divisions;
  Mixed, Men's or Women's Doubles; several organizers can co-manage one competition.
- **Registration:** register with a partner (who accepts an invitation) or ask to be paired.
  Players must match the division's skill level unless an organizer overrides it.
- **Scheduling:** round robin (once, twice, or any total number of games, e.g. 16 games for 4
  teams = 8 each), split across weeks however the organizer wants (e.g. 5/4/4/3), with courts and
  times assigned so no team plays two games at once. The organizer previews it before saving.
- **Scoring:** a player enters the score, the other team confirms or disputes it, and the
  organizer resolves disputes. Every change is logged.
- **Standings:** win/loss or total points, then head-to-head, point differential and points scored.
- **Public pages:** schedule, live scores, standings and results, with no login.
- **AI assistant (optional):** describe a league in plain words to pre-fill the form, or ask
  questions like "who has the most wins?". See below.

---

## Optional: AI assistant

The AI features are hidden by default. To turn them on, put an Anthropic API key in `.env`:

```
AI_ENABLED=True
ANTHROPIC_API_KEY=your-key-here
```

Then restart the server. The AI only suggests values for the form; the organizer reviews and saves
everything, and the AI never changes the database.

---

## Deploying to Render (free)

The project includes everything Render needs: `render.yaml` (what to create), `build.sh` (runs on
every deploy) and `.python-version`.

1. Sign up at <https://render.com> with your GitHub account, and allow Render to access the
   `Pickleball-Manager` repository.
2. In the Render dashboard click **New → Blueprint**, pick the repository, and fill in the values it
   asks for:
   - `DJANGO_SUPERUSER_EMAIL` and `DJANGO_SUPERUSER_PASSWORD`: your admin login for `/admin/`
   - `DEMO_PASSWORD`: the password for all demo accounts (don't reuse `pickleball123`, since it's
     published above)
3. Click **Apply**. Render creates the PostgreSQL database and the website, then runs `build.sh`,
   which sets up the database, your admin account and the demo league. The site appears at
   `https://pickleball-manager.onrender.com` (or a similar address shown in the dashboard).

Free plan limits:
- The site sleeps after 15 minutes without visitors; the next visit takes about a minute to load.
- Render deletes free databases 30 days after creation (plus a 14-day grace period).
- To turn on the AI assistant online, add `AI_ENABLED=True` and `ANTHROPIC_API_KEY` under the web
  service's **Environment** tab.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `python3: command not found` (Windows) | Use `python` instead of `python3` |
| Errors during `pip install` | Your Python is probably older than 3.12; install a newer one |
| `ImproperlyConfigured: Set the SECRET_KEY` | You skipped the `cp`/`copy .env.example .env` step |
| `That port is already in use` | Run `python manage.py runserver 8001` and open <http://127.0.0.1:8001> |
| Want to start over with fresh demo data | `python manage.py seed_demo --reset` |

---

## Project layout

```
pickleball_manager/   settings and main URL list
accounts/             user accounts (email login), signup, organizer permission check
leagues/              competitions, sessions, courts, teams, registration, create wizard
scheduling/           schedule builder (scheduling/services.py), matches, My schedule, court grid
scoring/              score entry and confirmation, audit log, standings, public pages
ai_assistant/         optional AI features
templates/            HTML pages
e2e/                  end-to-end tests of the whole site
render.yaml, build.sh deployment to Render
```

Most of the logic lives in each app's `services.py`, and the views stay short.
