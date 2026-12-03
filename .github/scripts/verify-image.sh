#!/usr/bin/env bash
# A deploy names the tag IMAGE. This checks that the tag still points at EXPECTED_DIGEST: in a
# release, the image the run published, so staging and production receive exactly the same image; in
# a rollback, the image that was accepted before the approval.
set -euo pipefail

fail() {
  echo "$*" >&2
  exit 1
}

: "${IMAGE:?IMAGE is empty}"
[[ ${EXPECTED_DIGEST:-} =~ ^sha256:[0-9a-f]{64}$ ]] ||
  fail "EXPECTED_DIGEST is not an image digest: the earlier job did not report one"

digest=$(docker buildx imagetools inspect "$IMAGE" --format '{{.Manifest.Digest}}') ||
  fail "Cannot read $IMAGE: there is no such image in the registry, or access was denied"
[ "$digest" = "$EXPECTED_DIGEST" ] ||
  fail "$IMAGE now points at $digest, but $EXPECTED_DIGEST was expected: nothing is deployed"

echo "$IMAGE is $digest, as expected"
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  echo "Image \`$IMAGE\`, digest \`$digest\`" >>"$GITHUB_STEP_SUMMARY"
fi
