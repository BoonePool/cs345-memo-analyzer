#!/bin/bash
# Part F: deploy the Voice Form Assistant to Azure App Service (Linux, F1).
#
# Usage:  APP_NAME=<name> LOCATION=norwayeast ./deploy_part_f.sh
#
# Idempotent: safe to re-run after code changes. Uploads only the runtime files
# listed below, so .env, .venv, tests/ and temp_audio/ never leave this machine.
# App settings are read from .env inside Python and never printed.
set -euo pipefail
cd "$(dirname "$0")"

RG="cs345-speech-rg"
PLAN="${PLAN_NAME:-cs345-speech-f1-norwayeast}"
APP="${APP_NAME:-$(cat .app_name 2>/dev/null || true)}"
LOCATION="${LOCATION:?Set LOCATION to a region where F1 App Service quota is available}"

if [[ -z "$APP" ]]; then
  echo "APP_NAME is not set and .app_name does not exist" >&2
  exit 1
fi
echo "$APP" > .app_name

echo "Plan: $PLAN (F1, $LOCATION)"
az appservice plan show -g "$RG" -n "$PLAN" -o none 2>/dev/null || \
  az appservice plan create -g "$RG" -n "$PLAN" --sku F1 --is-linux -l "$LOCATION" -o none

echo "Web app: $APP (Python 3.12)"
az webapp show -g "$RG" -n "$APP" -o none 2>/dev/null || \
  az webapp create -g "$RG" -p "$PLAN" -n "$APP" --runtime "PYTHON:3.12" -o none

# Settings come from .env. Values stay inside this process; only key names are printed.
SETTINGS=()
while IFS= read -r line; do
  SETTINGS+=("$line")
done < <(.venv/bin/python -I -c '
from dotenv import dotenv_values
values = dotenv_values(".env")
for key in ["AZURE_SPEECH_KEY", "AZURE_SPEECH_REGION", "AZURE_LANGUAGE_KEY",
            "AZURE_LANGUAGE_ENDPOINT", "APPLICATIONINSIGHTS_CONNECTION_STRING"]:
    if not values.get(key):
        raise SystemExit(f"{key} is missing from .env")
    print(f"{key}={values[key]}")
')
SETTINGS+=("SCM_DO_BUILD_DURING_DEPLOYMENT=false" "ENABLE_ORYX_BUILD=false")
az webapp config appsettings set -g "$RG" -n "$APP" --settings "${SETTINGS[@]}" -o none
echo "App settings set: $(( ${#SETTINGS[@]} )) (values not shown)"

az webapp config set -g "$RG" -n "$APP" --startup-file "bash startup.sh" -o none
az webapp update -g "$RG" -n "$APP" --https-only true -o none

# Install Linux (manylinux, CPython 3.12) wheels here so Azure does not build on the
# free tier. Azure's build used up the daily CPU allowance and the site stopped.
rm -rf .python_packages
.venv/bin/pip install -q --disable-pip-version-check --target .python_packages/lib/site-packages \
  --platform manylinux2014_x86_64 --platform manylinux_2_17_x86_64 --platform manylinux_2_28_x86_64 \
  --implementation cp --python-version 3.12 --only-binary=:all: -r requirements.txt

# Explicit file list: runtime code, dependencies and the UI.
rm -f /tmp/voiceform_deploy.zip
zip -q -r /tmp/voiceform_deploy.zip app.py telemetry.py speech_service.py language_service.py \
  form_schema.py session.py tts_service.py confidence_pipeline.py requirements.txt startup.sh static .python_packages -x "*/__pycache__/*"
# --clean true empties /home/site/wwwroot first. Without it, stale build output from an earlier
# Azure-side build (oryx-manifest.toml, output.tar.zst) is left in place, and Azure runs that old
# bundle instead of the new code.
az webapp deploy -g "$RG" -n "$APP" --type zip --clean true --src-path /tmp/voiceform_deploy.zip -o none
rm -f /tmp/voiceform_deploy.zip

HOST="https://$APP.azurewebsites.net"
echo "Deployed: $HOST"
echo "Check:    curl -s -X POST $HOST/form/start"
