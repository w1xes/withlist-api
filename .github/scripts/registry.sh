# shellcheck shell=bash
# Shared by the scripts that read or tag images in the registry. Source it, do not run it.

# released_ref IMAGE SHA: the tag that records "commit SHA was released to production", in the
# repository of IMAGE (<repository>:sha-SHA).
released_ref() {
  printf '%s:released-%s\n' "${1%:sha-*}" "$2"
}

# Messages that mean "access was refused", as opposed to "no such tag" or a passing fault.
registry_refusal='403 Forbidden|401 Unauthorized|pull access denied|insufficient_scope|^ERROR: (denied|unauthorized)'

# registry_inspect IMAGE FORMAT: runs "docker buildx imagetools inspect" and repeats it while the
# answer may be temporary. Sets:
#   registry_state   found | missing | denied | error
#   registry_answer  what FORMAT printed (found), otherwise the error text of the last attempt
# "missing" is only the registry's explicit "<image>: not found". "denied" is a refusal: GHCR gives
# one to an anonymous request for a package that was never created, so it does not prove that the
# tag is absent. Everything else, a timeout included, is "error".
# The two results are read by the sourcing script:
# shellcheck disable=SC2034
registry_inspect() {
  local image=$1 format=$2
  local attempts=${REGISTRY_ATTEMPTS:-4} delay=${REGISTRY_RETRY_SECONDS:-5}
  local limit=${REGISTRY_TIMEOUT_SECONDS:-30}
  local attempt output errors code
  errors=$(mktemp)
  for ((attempt = 1; attempt <= attempts; attempt++)); do
    code=0
    # Warnings on standard error must not become part of the answer.
    output=$(timeout "$limit" docker buildx imagetools inspect "$image" --format "$format" 2>"$errors") ||
      code=$?
    if ((code == 0)); then
      registry_state=found
      registry_answer=$output
      break
    fi
    registry_answer=$(<"$errors")
    registry_answer=${registry_answer:-"no error message, exit code $code"}
    if grep -Fxq -- "ERROR: $image: not found" "$errors"; then
      registry_state=missing
      break
    elif grep -Eq -- "$registry_refusal" "$errors"; then
      registry_state=denied
    else
      registry_state=error
    fi
    if ((attempt < attempts)); then
      echo "Attempt $attempt of $attempts to read $image failed, repeating in ${delay}s: $registry_answer" >&2
      sleep "$delay"
      delay=$((delay * 2))
    fi
  done
  rm -f "$errors"
}
