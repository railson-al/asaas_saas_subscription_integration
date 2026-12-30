#!/usr/bin/env bash
# Copy the app into a subpackage of a new Django project, as the README allows, and run its tests there.
set -euo pipefail

source_dir=$(realpath "$(dirname "$0")/../billing")
cd "$(mktemp -d)"
uv venv --quiet --python 3.12
uv pip install --quiet django djangorestframework requests
.venv/bin/django-admin startproject site_project .
mkdir apps && touch apps/__init__.py
cp -r "$source_dir" apps/billing
sed -i "s/name = 'billing'/name = 'apps.billing'/" apps/billing/apps.py
cat >> site_project/settings.py <<'PY'
INSTALLED_APPS += ['rest_framework', 'apps.billing']
PY
cat >> site_project/urls.py <<'PY'
from django.urls import include
urlpatterns += [path('payments/', include('apps.billing.urls'))]
PY
.venv/bin/python manage.py test apps
