#!/usr/bin/env bash
# Render runs this on every deploy (see render.yaml).
# Render's free plan has no shell, so everything that sets up the database happens here.
set -o errexit  # stop at the first error

pip install -r requirements.txt

# Copy CSS/JS into staticfiles/ so WhiteNoise can serve them.
python manage.py collectstatic --no-input

# Create or update the database tables.
python manage.py migrate

# Create the admin account the first time (email and password come from Render's
# DJANGO_SUPERUSER_* settings). Skipped if that account already exists.
if [ -n "$DJANGO_SUPERUSER_EMAIL" ]; then
  if python manage.py shell -v 0 -c "from accounts.models import User; import os, sys; sys.exit(0 if User.objects.filter(email__iexact=os.environ['DJANGO_SUPERUSER_EMAIL']).exists() else 1)"; then
    echo "Admin account already exists."
  else
    python manage.py createsuperuser --no-input
  fi
fi

# Add the demo league once, if SEED_DEMO is "true" (it does nothing if the demo already exists).
if [ "$SEED_DEMO" = "true" ]; then
  python manage.py seed_demo
fi
