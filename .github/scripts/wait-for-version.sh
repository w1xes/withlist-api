#!/usr/bin/env bash
# Waits until APP_URL/version reports exactly EXPECTED_SHA. A failed deploy leaves the previous
# version serving, so it ends here as a timeout.
set -euo pipefail

: "${APP_URL:?APP_URL is empty: set this variable in the GitHub environment}"
: "${EXPECTED_SHA:?EXPECTED_SHA is empty}"
# Generous: Render has to pull the image, and a free instance needs about a minute to wake up.
timeout=${WAIT_TIMEOUT_SECONDS:-900}
interval=${WAIT_INTERVAL_SECONDS:-10}
request_timeout=${REQUEST_TIMEOUT_SECONDS:-90}

url="${APP_URL%/}/version"
deadline=$((SECONDS + timeout))
last=''

echo "Waiting up to ${timeout}s for $url to report $EXPECTED_SHA"
while true; do
  # No answer, an error page or a loading page of a waking instance all mean "not yet".
  response=$(curl --silent --max-time "$request_timeout" --write-out '\n%{http_code}' "$url") || true
  status=${response##*$'\n'}
  body=${response%$'\n'*}
  sha=''
  if [ "$status" = 200 ]; then
    sha=$(jq -r '.sha? // empty' <<<"$body" 2>/dev/null) || sha=''
  fi

  if [ "$sha" = "$EXPECTED_SHA" ]; then
    echo "$url reports $sha after ${SECONDS}s"
    exit 0
  fi

  # Only a plain word from the server is copied to the log.
  [[ $sha =~ ^[A-Za-z0-9._-]{1,64}$ ]] || sha=''
  seen="HTTP $status, sha ${sha:-none}"
  if [ "$seen" != "$last" ]; then
    echo "  ${SECONDS}s: $seen"
    last=$seen
  fi
  if ((SECONDS >= deadline)); then
    break
  fi
  sleep "$interval"
done

echo "Timed out after ${timeout}s: $url did not report $EXPECTED_SHA (last answer: $last)" >&2
exit 1
