#!/usr/bin/env bash
# A sha-<commit> tag is published once. If it is already in the registry (a re-run of a run on
# main), this writes its digest to the step output and the build is skipped, so the tag keeps
# pointing at the image that may already be deployed.
#
# The build starts only if the registry says that the tag is not there. One exception, for the
# first publication of a package: GHCR refuses an anonymous request for a package that was never
# created instead of answering "not found", and what it answers to the token of a run is not
# verified. A refusal therefore allows the build in the first attempt of a run, which cannot have
# published the tag itself yet. Every other answer fails the job and nothing is built.
set -euo pipefail

# shellcheck source-path=SCRIPTDIR source=registry.sh
. "$(dirname "$0")/registry.sh"

fail() {
  echo "$*" >&2
  exit 1
}

: "${IMAGE:?IMAGE is empty}"
: "${GITHUB_OUTPUT:?GITHUB_OUTPUT is empty}"

registry_inspect "$IMAGE" '{{.Manifest.Digest}}'
case $registry_state in
  found)
    [[ $registry_answer =~ ^sha256:[0-9a-f]{64}$ ]] ||
      fail "The registry answered for $IMAGE, but not with a digest, so nothing is built: $registry_answer"
    echo "digest=$registry_answer" >>"$GITHUB_OUTPUT"
    echo "$IMAGE is already published ($registry_answer): it is not built again"
    ;;
  missing)
    echo "$IMAGE is not published yet (the registry answered: not found), building it"
    ;;
  denied)
    echo "Registry answer: $registry_answer"
    # GITHUB_RUN_ATTEMPT is set by GitHub Actions: 1, then 2 for the first re-run, and so on.
    [ "${GITHUB_RUN_ATTEMPT:-}" = 1 ] ||
      fail "Access to $IMAGE was refused in a re-run, which may not overwrite a published tag: nothing is built. Check the registry login and the access of this repository to the package. If the package was never published, push a new commit: the first attempt of a run builds it"
    echo "::warning::The registry refused to say whether $IMAGE exists. This is the first attempt of the run, so the image is built, as for the first publication of a package"
    ;;
  *)
    fail "Cannot tell whether $IMAGE is already published, so nothing is built. Re-run the job when the registry answers again. Last answer: $registry_answer"
    ;;
esac
