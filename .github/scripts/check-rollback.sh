#!/usr/bin/env bash
# Rejects a rollback request before anyone is asked to approve it.
#
# Only an image that was released to production is accepted. The proof is the tag released-<commit>
# next to sha-<commit>, which ci.yml writes after the production release succeeded
# (mark-released.sh). The deployment history of the GitHub environment is not used for this: GitHub
# records a deployment for the commit a run was started on, so a rollback run adds a production
# deployment of the newest commit of main, whatever image it deploys.
#
# The accepted digest goes to the step output "digest": the deploy waits for approval, and
# verify-image.sh then checks that sha-<commit> still has this digest.
set -euo pipefail

# shellcheck source-path=SCRIPTDIR source=registry.sh
. "$(dirname "$0")/registry.sh"

fail() {
  echo "$*" >&2
  exit 1
}

# read_image IMAGE FORMAT IF_MISSING: sets "registry_answer", or refuses the rollback.
read_image() {
  registry_inspect "$1" "$2"
  case $registry_state in
    found) ;;
    missing) fail "$3" ;;
    *) fail "Cannot read $1, so the rollback is refused. Registry answer: $registry_answer" ;;
  esac
}

[ "${GITHUB_REF:-}" = refs/heads/main ] ||
  fail "Rollback runs only from the main branch, this run uses '${GITHUB_REF:-}'"
[ "${DEPLOY_ENABLED:-}" = true ] ||
  fail "Repository variable DEPLOY_ENABLED is not 'true': deployments are switched off"
[[ ${EXPECTED_SHA:-} =~ ^[0-9a-f]{40}$ ]] ||
  fail "sha must be a full commit SHA: 40 characters, 0-9 and a-f"
[[ ${IMAGE:-} == *":sha-$EXPECTED_SHA" ]] || fail "IMAGE must end with :sha-$EXPECTED_SHA"
: "${GITHUB_OUTPUT:?GITHUB_OUTPUT is empty}"

no_image="There is no image $IMAGE in the registry"
read_image "$IMAGE" '{{json .Image}}' "$no_image"
# Without this variable /version cannot confirm the rollback.
[[ $registry_answer == *"\"GIT_SHA=$EXPECTED_SHA\""* ]] ||
  fail "$IMAGE does not carry GIT_SHA=$EXPECTED_SHA, so /version could never confirm it"

read_image "$IMAGE" '{{.Manifest.Digest}}' "$no_image"
digest=$registry_answer
[[ $digest =~ ^sha256:[0-9a-f]{64}$ ]] || fail "The registry returned no digest for $IMAGE: $digest"

released=$(released_ref "$IMAGE" "$EXPECTED_SHA")
read_image "$released" '{{.Manifest.Digest}}' \
  "$EXPECTED_SHA was never released to production: there is no $released. Rollback accepts only a commit whose production release finished successfully"
[ "$registry_answer" = "$digest" ] ||
  fail "$released is $registry_answer, but $IMAGE is now $digest: this is not the image that production got"

echo "digest=$digest" >>"$GITHUB_OUTPUT"
echo "$IMAGE ($digest) reports commit $EXPECTED_SHA and was released to production"
