#!/usr/bin/env bash
# Smoke test of a deployed API: health, version, sign-in and the main read endpoints.
#
# Data it leaves behind: exactly one user, SMOKE_EMAIL, created by the first run and reused by
# every later one. The API cannot delete users or wishlists, so nothing else is created.
# It calls the API directly, not from a browser, so CORS settings play no part.
#
# The password and the access token never go on a command line and are never printed. Answers of
# /register and /token are not printed either: a validation error repeats the submitted values.
# The $names inside single-quoted jq filters are jq variables, not shell variables:
# shellcheck disable=SC2016
set -euo pipefail
set +x

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

: "${APP_URL:?APP_URL is empty: set this variable in the GitHub environment}"
: "${EXPECTED_SHA:?EXPECTED_SHA is empty}"
[ -n "${SMOKE_PASSWORD:-}" ] ||
  fail "SMOKE_PASSWORD is empty: set this secret in the GitHub environment"
export SMOKE_PASSWORD
email=${SMOKE_EMAIL:-pipeline-smoke@example.com}
base=${APP_URL%/}
request_timeout=${REQUEST_TIMEOUT_SECONDS:-90}

# request METHOD PATH [CURL_ARGS...]: sets the variables "status" and "body".
request() {
  local method=$1 path=$2 response
  shift 2
  response=$(curl --silent --show-error --max-time "$request_timeout" --request "$method" \
    "$@" --write-out '\n%{http_code}' "$base$path") || fail "$method $path: no answer"
  status=${response##*$'\n'}
  body=${response%$'\n'*}
}

# get_signed_in PATH: GET with the access token, which curl reads from standard input.
get_signed_in() {
  request GET "$1" --config - <<<"header = \"Authorization: Bearer $token\""
}

# expect CODE WHAT: checks the status of the last request. Not for answers that carry credentials.
expect() {
  [ "$status" = "$1" ] || fail "$2 answered HTTP $status, expected $1: ${body:0:300}"
}

# check JQ_FILTER WHAT [JQ_ARGS...]: the filter must be true for the body of the last request.
check() {
  local filter=$1 what=$2
  shift 2
  jq -e "$@" "$filter" >/dev/null 2>&1 <<<"$body" || fail "$what, got: ${body:0:300}"
  echo "ok: $what"
}

echo "Smoke test of $base, expected commit $EXPECTED_SHA"

request GET /health
expect 200 'GET /health'
check '.status == "healthy"' 'GET /health reports healthy'
redis=$(jq -r '.redis? // empty' <<<"$body")
if [ "$redis" = healthy ]; then
  echo "ok: the API reaches Redis"
else
  # Not a failure: the API has to work without its cache.
  echo "::warning::GET /health reports redis '$redis': the cache is not working"
fi

request GET /version
expect 200 'GET /version'
check '.sha == $sha' "GET /version reports $EXPECTED_SHA" --arg sha "$EXPECTED_SHA"

# 1. The smoke user: created once, "already registered" on every later run.
payload=$(jq -cn --arg email "$email" \
  '{email: $email, full_name: "Pipeline smoke test", password: env.SMOKE_PASSWORD}')
request POST /register --header 'Content-Type: application/json' --data-binary @- \
  < <(printf '%s' "$payload")
case $status in
  200) echo "ok: POST /register created the smoke user $email" ;;
  400)
    jq -e '.detail == "Email already registered"' >/dev/null 2>&1 <<<"$body" ||
      fail "POST /register answered HTTP 400, but not 'Email already registered'"
    echo "ok: POST /register: the smoke user $email already exists"
    ;;
  *) fail "POST /register answered HTTP $status, expected 200 or 400" ;;
esac

# 2. Sign in.
form=$(jq -rn --arg email "$email" \
  '"username=\($email | @uri)&password=\(env.SMOKE_PASSWORD | @uri)"')
request POST /token --data-binary @- < <(printf '%s' "$form")
[ "$status" != 401 ] ||
  fail "POST /token answered HTTP 401: $email exists with another password than SMOKE_PASSWORD"
[ "$status" = 200 ] || fail "POST /token answered HTTP $status, expected 200"
token=$(jq -r '.access_token? // empty' <<<"$body" 2>/dev/null) || token=''
[[ $token =~ ^[A-Za-z0-9._-]+$ ]] || fail "POST /token returned no usable access token"
echo "ok: POST /token signed the smoke user in"

# 3. Read endpoints.
request GET /users/me
expect 401 'GET /users/me without a token'
echo "ok: GET /users/me without a token is rejected"

get_signed_in /users/me
expect 200 'GET /users/me'
check '.email == $email' 'GET /users/me returns the smoke user' --arg email "$email"

get_signed_in /my-wishlists
expect 200 'GET /my-wishlists'
check 'type == "array"' 'GET /my-wishlists returns a list'

request GET /wishlists
expect 200 'GET /wishlists'
check 'type == "array"' 'GET /wishlists returns a list'

# Detail endpoints, only if somebody has already created a wishlist: nothing is created here.
wishlist_id=$(jq -r '.[0].id? // empty' <<<"$body")
if [[ $wishlist_id =~ ^[0-9]+$ ]]; then
  request GET "/wishlists/$wishlist_id"
  expect 200 "GET /wishlists/$wishlist_id"
  check '.id == $id' "GET /wishlists/$wishlist_id returns that wishlist" --argjson id "$wishlist_id"
  request GET "/wishlists/$wishlist_id/items"
  expect 200 "GET /wishlists/$wishlist_id/items"
  check 'type == "array"' "GET /wishlists/$wishlist_id/items returns a list"
else
  echo "skipped: no wishlist exists yet, so the detail endpoints were not called"
fi

echo "Smoke test passed"
