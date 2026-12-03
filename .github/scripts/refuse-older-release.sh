#!/usr/bin/env bash
# Stops a release that would put an older commit on top of a newer one: a run that was approved or
# re-run after a later commit had already been released. The rollback workflow does not call this.
#
# Allowed: EXPECTED_SHA is the running commit or a descendant of it. If the running commit cannot
# be read or is not part of the history, only the newest commit of the release branch is allowed.
set -euo pipefail
set +x # the GitHub token must never be traced

fail() {
  echo "$*" >&2
  exit 1
}

: "${APP_URL:?APP_URL is empty: set this variable in the GitHub environment}"
: "${EXPECTED_SHA:?EXPECTED_SHA is empty}"
: "${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is empty}"
: "${GITHUB_TOKEN:?GITHUB_TOKEN is empty}"
api=${GITHUB_API_URL:-https://api.github.com}
branch=${RELEASE_BRANCH:-main}
attempts=${VERSION_ATTEMPTS:-3}
interval=${VERSION_INTERVAL_SECONDS:-15}
# A free instance needs about a minute to wake up.
request_timeout=${REQUEST_TIMEOUT_SECONDS:-90}

# github PATH: reads from the GitHub API and sets "status" and "body". The token is handed to curl
# through standard input, not the command line.
github() {
  local response
  response=$(printf 'header = "Authorization: Bearer %s"\n' "$GITHUB_TOKEN" |
    curl --config - --silent --max-time "$request_timeout" \
      --header 'Accept: application/vnd.github+json' \
      --write-out '\n%{http_code}' "$api/repos/$GITHUB_REPOSITORY$1") || true
  status=${response##*$'\n'}
  body=${response%$'\n'*}
}

# require_branch_tip REASON: passes only if EXPECTED_SHA is the newest commit of the branch.
require_branch_tip() {
  local tip
  github "/commits/$branch"
  [ "$status" = 200 ] || fail "$1, and the GitHub API answered HTTP $status for the branch $branch"
  tip=$(jq -r '.sha? // empty' <<<"$body" 2>/dev/null) || tip=''
  [ "$tip" = "$EXPECTED_SHA" ] ||
    fail "$1, and $EXPECTED_SHA is not the newest commit of $branch (${tip:-unknown}): release the newest run instead"
  echo "ok: $1, but $EXPECTED_SHA is the newest commit of $branch"
}

url="${APP_URL%/}/version"
running=''
for ((attempt = 1; attempt <= attempts; attempt++)); do
  response=$(curl --silent --max-time "$request_timeout" --write-out '\n%{http_code}' "$url") || true
  if [ "${response##*$'\n'}" = 200 ]; then
    running=$(jq -r '.sha? // empty' <<<"${response%$'\n'*}" 2>/dev/null) || running=''
  fi
  if [[ $running =~ ^[0-9a-f]{40}$ ]]; then
    break
  fi
  running=''
  if ((attempt < attempts)); then
    sleep "$interval"
  fi
done

if [ -z "$running" ]; then
  require_branch_tip "The running version cannot be read from $url"
  exit 0
fi
if [ "$running" = "$EXPECTED_SHA" ]; then
  echo "ok: $url already reports $EXPECTED_SHA"
  exit 0
fi

github "/compare/$running...$EXPECTED_SHA?per_page=1"
case $status in
  200) relation=$(jq -r '.status? // empty' <<<"$body" 2>/dev/null) || relation='' ;;
  404) relation=unknown ;;
  *) fail "Cannot compare $running with $EXPECTED_SHA: the GitHub API answered HTTP $status" ;;
esac

case $relation in
  ahead | identical) echo "ok: $EXPECTED_SHA is newer than the running $running" ;;
  behind) fail "Refusing to release $EXPECTED_SHA: the newer commit $running already runs. To go back, use the rollback workflow" ;;
  diverged | unknown) require_branch_tip "The running commit $running is not part of this history" ;;
  *) fail "Cannot compare $running with $EXPECTED_SHA: unexpected answer of the GitHub API" ;;
esac
