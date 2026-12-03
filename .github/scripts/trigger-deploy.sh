#!/usr/bin/env bash
# Asks Render, through the deploy hook of one service, to deploy exactly IMAGE.
# The hook URL is a secret: it must never reach the log. Do not add "set -x" or "curl -v".
set -euo pipefail
set +x

fail() {
  echo "$*" >&2
  exit 1
}

[[ ${IMAGE:-} =~ ^ghcr\.io/[a-z0-9._/-]+:sha-[0-9a-f]{40}$ ]] ||
  fail "IMAGE must look like ghcr.io/<owner>/<name>:sha-<40 hex characters>"

# A secret pasted with a trailing space or newline would otherwise break the request.
hook=${RENDER_DEPLOY_HOOK_URL:-}
hook=${hook//[[:space:]]/}
[ -n "$hook" ] ||
  fail "RENDER_DEPLOY_HOOK_URL is empty: set this secret in the GitHub environment"
# HTTPS only (plain HTTP is accepted for a mock on this machine), with the "?key=..." part.
hook_pattern='^(https://|http://(localhost|127\.0\.0\.1)[:/])[^"\]*\?[^"\]+$'
[[ $hook =~ $hook_pattern ]] ||
  fail "RENDER_DEPLOY_HOOK_URL is not a deploy hook URL (expected https://.../deploy/...?key=...)"

encoded_image=$(jq -rn --arg image "$IMAGE" '$image | @uri')

echo "Asking Render to deploy $IMAGE"
# The URL goes to curl through standard input, not the command line. curl's own messages are
# discarded because some of them quote the URL; the HTTP code and exit code are enough.
curl_exit=0
status=$(printf 'url = "%s&imgURL=%s"\n' "$hook" "$encoded_image" |
  curl --config - --globoff --silent --data '' --max-time "${REQUEST_TIMEOUT_SECONDS:-60}" \
    --output /dev/null --write-out '%{http_code}' 2>/dev/null) || curl_exit=$?

case $status in
  202) echo "Render accepted the request (HTTP 202): another deploy is in progress, this one follows it" ;;
  2??) echo "Render accepted the request (HTTP $status)" ;;
  400) fail "Deploy hook answered HTTP 400: the image name must match the one in the Render service settings, only the tag may differ" ;;
  401 | 404) fail "Deploy hook answered HTTP $status: the hook URL is incomplete or outdated" ;;
  409) fail "Deploy hook answered HTTP 409: the service is suspended or the workspace cannot deploy" ;;
  000) fail "Deploy hook gave no HTTP answer (curl exit code $curl_exit)" ;;
  *) fail "Deploy hook answered HTTP $status" ;;
esac
