#!/bin/sh
set -eu

run_preflight() {
  set +e
  python -m ironsbot.app.docker_preflight
  preflight_status=$?
  set -e
}

run_preflight
if [ "$preflight_status" -ne 0 ]; then
  exit "$preflight_status"
fi

exec "$@"
