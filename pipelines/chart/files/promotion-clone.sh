#!/bin/sh
set -eu
mkdir -p "$HOME"
cp -R /credentials/git/. "$HOME"/
chmod -R go-rwx "$HOME"
git config --global credential.helper store
case "${TARGET_ENVIRONMENT:-both}" in
  prod) GITOPS_BRANCH=${GITOPS_PROD_BRANCH:-$GITOPS_BRANCH} ;;
  dr) GITOPS_BRANCH=${GITOPS_DR_BRANCH:-$GITOPS_BRANCH} ;;
esac
source_branch=${GITOPS_SOURCE_BRANCH:-$GITOPS_BRANCH}
git check-ref-format "refs/heads/$source_branch"
git check-ref-format "refs/heads/$GITOPS_BRANCH"
git clone --single-branch --branch "$GITOPS_BRANCH" "$GITOPS_URL" /work/repo
cd /work/repo
source_head=HEAD
if [ "$source_branch" != "$GITOPS_BRANCH" ]; then
  git fetch origin "refs/heads/$source_branch"
  source_head=$(git rev-parse FETCH_HEAD)
fi
if [ -z "$APPROVED_COMMIT" ]; then APPROVED_COMMIT=$(git rev-parse "$source_head"); fi
[ "${#APPROVED_COMMIT}" -eq 40 ] && printf '%s' "$APPROVED_COMMIT" | grep -Eq '^[a-f0-9]{40}$' || { echo 'Expected full GitOps commit SHA' >&2; exit 1; }
git merge-base --is-ancestor "$APPROVED_COMMIT" "$source_head" || { echo 'Approved commit is not on the configured source GitOps branch' >&2; exit 1; }
case "${TARGET_ENVIRONMENT:-both}" in
  prod) target_files="$PROD_FILE" ;;
  dr) target_files="$DR_FILE" ;;
  both) target_files="${PROD_FILE:-} ${DR_FILE:-}" ;;
  *) echo 'Select target-environment prod or dr' >&2; exit 1 ;;
esac
if [ -n "${EXPECTED_BASE:-}" ]; then
  [ "${#EXPECTED_BASE}" -eq 40 ] && printf '%s' "$EXPECTED_BASE" | grep -Eq '^[a-f0-9]{40}$' || { echo 'Invalid initial GitOps base' >&2; exit 1; }
  git merge-base --is-ancestor "$EXPECTED_BASE" HEAD || { echo 'GitOps branch history changed since approval was read' >&2; exit 1; }
  watched_files="$target_files"
  if [ "$source_branch" = "$GITOPS_BRANCH" ]; then watched_files="$SOURCE_FILE $watched_files"; fi
  if [ "$source_branch" != "$GITOPS_BRANCH" ]; then
    git diff --quiet "$APPROVED_COMMIT" "$source_head" -- "$SOURCE_FILE" || { echo 'Preproduction values changed since promotion started' >&2; exit 1; }
  fi
  for filename in $watched_files; do
    git diff --quiet "$EXPECTED_BASE" HEAD -- "$filename" || { echo "Concurrent change to $filename since promotion started" >&2; exit 1; }
  done
fi
git show "$APPROVED_COMMIT:$SOURCE_FILE" > /work/approved-source.yaml
chmod -R g+rwX /work/repo
chmod g+r /work/approved-source.yaml
printf '%s' "$APPROVED_COMMIT" > /work/source-commit
if [ "${EMIT_SOURCE_RESULTS:-false}" = true ]; then
  printf '%s' "$APPROVED_COMMIT" > /tekton/results/source-commit
  git rev-parse HEAD | tr -d '\n' > /tekton/results/base-commit
fi
printf 'Preproduction GitOps commit: %s\nSource file: %s\n' "$APPROVED_COMMIT" "$SOURCE_FILE"
