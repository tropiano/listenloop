#!/usr/bin/env bash
# Runs once after each deploy.
set -euo pipefail
python manage.py migrate --noinput
python manage.py bootstrap_admin
