#!/bin/sh
set -eu
case "${TARGET_ENVIRONMENT:-both}" in
  prod) GITOPS_BRANCH=${GITOPS_PROD_BRANCH:-$GITOPS_BRANCH} ;;
  dr) GITOPS_BRANCH=${GITOPS_DR_BRANCH:-$GITOPS_BRANCH} ;;
esac
cd /work/repo
if [ -n "${GITOPS_SOURCE_BRANCH:-}" ] && [ "$GITOPS_SOURCE_BRANCH" != "$GITOPS_BRANCH" ]; then
  git fetch origin "refs/heads/$GITOPS_SOURCE_BRANCH"
  git merge-base --is-ancestor "$(cat /work/source-commit)" FETCH_HEAD || { echo 'Source branch history changed' >&2; exit 1; }
  git diff --quiet "$(cat /work/source-commit)" FETCH_HEAD -- "$SOURCE_FILE" || { echo 'Preproduction values changed; start a new promotion' >&2; exit 1; }
fi
git config user.name 'Tekton Pipeline'
git config user.email 'pipeline@customer.invalid'
while IFS= read -r filename; do git add -- "$filename"; done < /work/targets.txt
if git diff --cached --quiet; then
  git fetch origin "$GITOPS_BRANCH"
  git merge-base --is-ancestor HEAD FETCH_HEAD || { echo 'GitOps branch history changed; review before retrying.' >&2; exit 1; }
  while IFS= read -r filename; do
    git diff --quiet HEAD FETCH_HEAD -- "$filename" || { echo "Concurrent change to $filename; review before retrying." >&2; exit 1; }
  done < /work/watched.txt
  git merge --ff-only FETCH_HEAD
  echo 'Selected target already contains the selected image references; no Git commit needed.'
else
  git commit -m "${COMMIT_SUBJECT:-Promote $SCOPE images to ${TARGET_ENVIRONMENT:-production and DR} [skip ci]}" \
    -m "Source GitOps commit: $(cat /work/source-commit)"
  pushed=false
  for attempt in 1 2 3; do
    if git push origin "HEAD:refs/heads/$GITOPS_BRANCH"; then pushed=true; break; fi
    git fetch origin "$GITOPS_BRANCH"
    git merge-base --is-ancestor HEAD^ FETCH_HEAD || { echo 'GitOps branch history changed; review before retrying.' >&2; exit 1; }
    while IFS= read -r filename; do
      if ! git diff --quiet HEAD^ FETCH_HEAD -- "$filename"; then
        echo "Concurrent change to $filename; refusing to overwrite it." >&2
        exit 1
      fi
    done < /work/watched.txt
    git rebase FETCH_HEAD
  done
  [ "$pushed" = true ] || { echo 'Promotion Git push failed after three attempts.' >&2; exit 1; }
fi
git rev-parse HEAD | tr -d '\n' > /tekton/results/gitops-commit
