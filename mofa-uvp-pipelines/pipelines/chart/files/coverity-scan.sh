#!/usr/bin/env bash
set -euo pipefail
umask 077
export HOME=/tmp/coverity-home DOTNET_CLI_HOME=/tmp/coverity-home
export DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_SKIP_FIRST_TIME_EXPERIENCE=1
mkdir -p "$HOME"
cd -P "$SOURCE/source"
case "$SCOPE" in backend|frontend) ;; *) echo 'Invalid Coverity scope.' >&2; exit 1 ;; esac
[[ "$SERVICE" =~ ^[a-z0-9][a-z0-9-]{0,62}$ ]] || { echo 'Invalid service name.' >&2; exit 1; }
[[ -n "${CAPTURE_PATHS:-}" && "$CAPTURE_PATHS" != ,* && "$CAPTURE_PATHS" != *, && "$CAPTURE_PATHS" != *,,* ]] || { echo 'Missing or invalid catalog capture paths.' >&2; exit 1; }
IFS=, read -r -a scan_paths <<< "$CAPTURE_PATHS"

if [[ "$UPLOAD" = true ]]; then
  [[ "$SERVER_URL" = https://* && -n "$STREAM" ]] || { echo "HTTPS URL and a Coverity stream mapping for $SCOPE/$SERVICE are required for upload." >&2; exit 1; }
fi
[[ "$SOURCE_COMMIT" =~ ^[0-9a-f]{40}$ ]] || { echo 'Invalid source commit.' >&2; exit 1; }
actual=$(git -c safe.directory="$PWD" rev-parse HEAD)
[[ "$actual" = "$SOURCE_COMMIT" ]] || { echo 'Coverity source differs from the pinned build commit.' >&2; exit 1; }
work="$SOURCE/coverity-$SERVICE"
# Each TaskRun gets a clean idir, including task retries.
rm -rf "$work"
mkdir -p "$work"
printf '{}\n' > "$work/coverity.json"
console_output() {
  if [[ "${COVERITY_LOG_DETAIL:-progress}" = full ]]; then cat; return; fi
  local line
  while IFS= read -r line || [[ -n "$line" ]]; do
    case "$line" in
      '[INFO] Executing action '*|'[INFO] Executing command:'*|'[INFO] Telemetry '*|'[INFO] Detected that stdout '*|'[INFO] If this is not correct,'*|'[INFO] To analyze your project,'*) continue ;;
    esac
    # Keep actual phases, warnings, errors and capture/analysis summaries.
    [[ "$line" =~ ^[[:space:]*=|0-9-]+$ || -z "$line" ]] && continue
    printf '%s\n' "$line"
  done
}
run_stage() {
  local stage=$1 code=0 started=$SECONDS stage_pid monitor_pid
  shift
  printf '[%s] Coverity %s started: %s\n' "$(date -u +%FT%TZ)" "$stage" "$SERVICE"
  if [[ "${COVERITY_STREAM_LOGS:-false}" = true ]]; then
    # pipefail preserves scanner failures while tee saves and streams tool output.
    (set -o pipefail; "$@" 2>&1 | tee "$work/$stage.log" | console_output) &
  else
    "$@" > "$work/$stage.log" 2>&1 &
  fi
  stage_pid=$!
  (
    # Emit a heartbeat even when the tool itself is quiet.
    trap - EXIT
    sleeper=''
    trap '[[ -z "$sleeper" ]] || kill "$sleeper" 2>/dev/null || true' EXIT
    trap 'exit 0' TERM INT
    while kill -0 "$stage_pid" 2>/dev/null; do
      sleep "${COVERITY_HEARTBEAT_SECONDS:-60}" &
      sleeper=$!
      wait "$sleeper" || exit 0
      sleeper=''
      kill -0 "$stage_pid" 2>/dev/null || break
      printf '[%s] Coverity %s running: %s (elapsed %ss)\n' \
        "$(date -u +%FT%TZ)" "$stage" "$SERVICE" "$((SECONDS-started))"
    done
  ) &
  monitor_pid=$!
  wait "$stage_pid" || code=$?
  kill "$monitor_pid" 2>/dev/null || true
  wait "$monitor_pid" 2>/dev/null || true
  if [[ "$code" != 0 ]]; then
    printf '[%s] Coverity %s failed: %s (exit %s; elapsed %ss). Private log: %s/%s.log\n' \
      "$(date -u +%FT%TZ)" "$stage" "$SERVICE" "$code" "$((SECONDS-started))" "$work" "$stage" >&2
    return "$code"
  fi
  printf '[%s] Coverity %s passed: %s (elapsed %ss)\n' "$(date -u +%FT%TZ)" "$stage" "$SERVICE" "$((SECONDS-started))"
}
if [[ "$SCOPE" = backend ]]; then
  [[ -f "$PROJECT" && "$PROJECT" != /* && "$PROJECT" != *..* ]] || { echo 'Invalid backend project.' >&2; exit 1; }
  language=csharp
  [[ ! -d shared ]] || scan_paths+=(shared/)
else
  language=javascript
  [[ ! -d libs ]] || scan_paths+=(libs/)
fi
for path in "${scan_paths[@]}"; do
  [[ "$path" =~ ^[A-Za-z0-9_-][A-Za-z0-9_./-]*/$ && "$path" != *..* && -d "$path" ]] || { echo 'Invalid or missing catalog capture directory.' >&2; exit 1; }
  resolved=$(cd -P -- "$path" && pwd)
  [[ "$resolved" = "$PWD/"* ]] || { echo 'Capture directory escapes the checkout.' >&2; exit 1; }
done
include=''
for path in "${scan_paths[@]}"; do
  # Catalog paths permit no regex metacharacters except dots; quote those literally.
  escaped=${path//./\\.}
  include+="${include:+|}$escaped"
done
printf 'Coverity buildless %s capture: %s; selected paths=%s; no restore or application build.\n' "$language" "$SERVICE" "${scan_paths[*]}"
run_stage capture coverity capture --config "$work/coverity.json" --project-dir "$PWD" --dir "$work/idir" \
  --disable-build-command-inference --language "$language" --file-include-regex "(^|/)($include)"
captured=$(sed -nE 's/^[[:space:]]*FILES CAPTURED:[[:space:]]*([0-9]+)[[:space:]]*$/\1/p' "$work/capture.log" | tail -1)
[[ "$captured" =~ ^[0-9]+$ && "$captured" -gt 0 ]] || { echo 'Capture did not report a positive file count; refusing an empty or unverified scan.' >&2; exit 1; }
printf 'Coverity capture verified: %s files (%s).\n' "$captured" "$SERVICE"
run_stage analysis cov-analyze --dir "$work/idir" --strip-path "$PWD"
if [[ "$UPLOAD" = true ]]; then
  [[ "$SERVER_URL" = https://* && -n "$STREAM" ]] || { echo 'HTTPS server URL and stream are required for upload.' >&2; exit 1; }
  args=(--dir "$work/idir" --url "$SERVER_URL" --stream "$STREAM" --version "$SOURCE_COMMIT" --description "$RUN_NAME" --on-new-cert distrust)
  auth_dir=${COVERITY_AUTH_DIR:-/coverity-auth}
  if [[ -s "$auth_dir/ca.crt" ]]; then args+=(--certs "$auth_dir/ca.crt"); fi
  if [[ -s "$auth_dir/auth-key" ]]; then
    args+=(--auth-key-file "$auth_dir/auth-key")
  elif [[ -s "$auth_dir/username" && -s "$auth_dir/password" ]]; then
    args+=(--user "$(cat "$auth_dir/username")")
    export COVERITY_PASSPHRASE_FILE="$auth_dir/password"
  else
    echo 'Upload requires auth-key OR username/password in the configured Coverity Secret.' >&2; exit 1
  fi
  run_stage upload cov-commit-defects "${args[@]}"
  printf 'Coverity analysis and server upload completed: %s\n' "$SERVICE"
else
  echo 'Coverity analysis completed; server upload is disabled.'
fi
