#!/usr/bin/env bash
# Render "Start Command": ./start.sh
#
# Runs every time the site starts. On Render's free plan the files (including the SQLite
# database) are reset whenever the site restarts or wakes up from sleep, so this sets the
# database up again each time.
set -o errexit  # stop at the first error

# Django needs a secret key. If none was set in Render's Environment tab, make a random one.
export SECRET_KEY="${SECRET_KEY:-$(python -c 'import secrets; print(secrets.token_urlsafe(50))')}"

# Create the database tables.
python manage.py migrate --no-input

# Optional admin account for /admin/: only if DJANGO_SUPERUSER_EMAIL (and _PASSWORD,
# _FIRST_NAME, _LAST_NAME) are set in Render's Environment tab.
if [ -n "$DJANGO_SUPERUSER_EMAIL" ]; then
  if python manage.py shell -v 0 -c "from accounts.models import User; import os, sys; sys.exit(0 if User.objects.filter(email__iexact=os.environ['DJANGO_SUPERUSER_EMAIL']).exists() else 1)"; then
    echo "Admin account already exists."
  else
    python manage.py createsuperuser --no-input
  fi
fi

# Add the demo league (skipped if it's already there). Set SEED_DEMO=false to turn this off.
if [ "${SEED_DEMO:-true}" = "true" ]; then
  python manage.py seed_demo
fi

# Start the website. Gunicorn listens on the port Render provides ($PORT).
exec gunicorn pickleball_manager.wsgi:application
