#!/usr/bin/env bash
# Records that a commit was released to production: adds the tag released-<commit> to the image that
# was released. ci.yml runs this only after the production release succeeded, and the last step of
# that release waits until production serves the commit. The rollback workflow accepts only commits
# that carry this tag. Both tags name the same digest: nothing is rebuilt, sha-<commit> is not moved.
set -euo pipefail

# shellcheck source-path=SCRIPTDIR source=registry.sh
. "$(dirname "$0")/registry.sh"

fail() {
  echo "$*" >&2
  exit 1
}

[[ ${EXPECTED_SHA:-} =~ ^[0-9a-f]{40}$ ]] || fail "EXPECTED_SHA is not a full commit SHA"
[[ ${EXPECTED_DIGEST:-} =~ ^sha256:[0-9a-f]{64}$ ]] ||
  fail "EXPECTED_DIGEST is not an image digest: the image job did not report one"
[[ ${IMAGE:-} == *":sha-$EXPECTED_SHA" ]] || fail "IMAGE must end with :sha-$EXPECTED_SHA"

released=$(released_ref "$IMAGE" "$EXPECTED_SHA")
# By digest, so the tag names the image this run released.
source_image=${IMAGE%:sha-*}@$EXPECTED_DIGEST
attempts=${REGISTRY_ATTEMPTS:-4}
delay=${REGISTRY_RETRY_SECONDS:-5}
limit=${REGISTRY_TIMEOUT_SECONDS:-30}

for ((attempt = 1; attempt <= attempts; attempt++)); do
  # With one source and --prefer-index=false the manifest is copied as it is, so the digest stays.
  if timeout "$limit" docker buildx imagetools create --prefer-index=false --tag "$released" "$source_image"; then
    registry_inspect "$released" '{{.Manifest.Digest}}'
    if [ "$registry_state" = found ]; then
      [ "$registry_answer" = "$EXPECTED_DIGEST" ] ||
        fail "$released points at $registry_answer instead of $EXPECTED_DIGEST: rollback will refuse this commit"
      echo "$released marks $EXPECTED_DIGEST as released to production"
      if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
        echo "Released to production: \`$released\`, digest \`$EXPECTED_DIGEST\`" >>"$GITHUB_STEP_SUMMARY"
      fi
      exit 0
    fi
    echo "$released was written, but cannot be read back: $registry_answer" >&2
  fi
  if ((attempt < attempts)); then
    echo "Attempt $attempt of $attempts to write $released failed, repeating in ${delay}s" >&2
    sleep "$delay"
    delay=$((delay * 2))
  fi
done

fail "Could not write $released. Production runs this commit, but rollback will refuse it until the tag exists: use 'Re-run failed jobs' on this run"
