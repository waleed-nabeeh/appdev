#!/usr/bin/env bash
set -euo pipefail
umask 077
export HOME=/tmp/coverity-server-home
mkdir -p "$HOME"
[[ "$SERVER_URL" = https://* ]] || { echo 'Coverity server check requires an HTTPS URL.' >&2; exit 1; }
auth_dir=${COVERITY_AUTH_DIR:-/coverity-auth}
args=(--url "$SERVER_URL" --on-new-cert distrust --mode streams --show --fields stream,language)
if [[ -s "$auth_dir/ca.crt" ]]; then args+=(--certs "$auth_dir/ca.crt"); fi
if [[ -s "$auth_dir/auth-key" ]]; then
  args+=(--auth-key-file "$auth_dir/auth-key")
elif [[ -s "$auth_dir/username" && -s "$auth_dir/password" ]]; then
  args+=(--user "$(cat "$auth_dir/username")")
  export COVERITY_PASSPHRASE_FILE="$auth_dir/password"
else
  echo 'Coverity server check requires auth-key or username/password in the configured Secret.' >&2
  exit 1
fi
printf 'Checking Coverity server authentication and listing visible streams: %s\n' "$SERVER_URL"
echo 'Read-only operation: streams are not created or modified.'
cov-manage-im "${args[@]}"
echo 'Coverity server authentication and stream listing completed.'
echo 'Use the exact existing stream names for service mappings before enabling scan upload.'
