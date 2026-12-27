#!/usr/bin/env bash
# Install the wheel in a new Django project, without this repository, and migrate it.
set -euo pipefail

wheel=$(realpath "$1")
if unzip -Z1 "$wheel" | grep -vE '^(billing/|[^/]+\.dist-info/)'; then
    echo "The wheel must contain only the billing package" >&2
    exit 1
fi

cd "$(mktemp -d)"
uv venv --quiet --python 3.12
uv pip install --quiet "$wheel"
.venv/bin/django-admin startproject site_project .
cat >> site_project/settings.py <<'PY'
INSTALLED_APPS += ['rest_framework', 'billing']
PY
cat >> site_project/urls.py <<'PY'
from django.urls import include
urlpatterns += [path('api/billing/', include('billing.urls'))]
PY
.venv/bin/python manage.py check
.venv/bin/python manage.py makemigrations --check billing
.venv/bin/python manage.py migrate
