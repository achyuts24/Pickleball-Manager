#!/usr/bin/env bash
# Render "Build Command": ./build.sh
set -o errexit  # stop at the first error

pip install -r requirements.txt

# Django needs a secret key even to prepare files. If none was set in Render's Environment
# tab, use a random one just for this build step.
export SECRET_KEY="${SECRET_KEY:-$(python -c 'import secrets; print(secrets.token_urlsafe(50))')}"

# Copy CSS/JS into staticfiles/ so WhiteNoise can serve them.
python manage.py collectstatic --no-input
