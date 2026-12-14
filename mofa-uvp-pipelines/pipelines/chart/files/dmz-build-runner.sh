#!/usr/bin/env bash
set -euo pipefail
umask 077
unset HTTP_PROXY HTTPS_PROXY NO_PROXY ALL_PROXY FTP_PROXY http_proxy https_proxy no_proxy all_proxy ftp_proxy
base=$1
job_id=$2
max_builds=$3
wait_seconds=$4
cd "$base"
root=$(pwd -P)
job="$root/jobs/$job_id"
local_image="localhost/tekton-build:$job_id"
build_started=false
diagnostic_container=""
test_container=""
cleanup() {
  if [ -n "$test_container" ]; then podman rm -f "$test_container" >/dev/null 2>&1 || true; fi
  if [ -n "$diagnostic_container" ]; then podman rm "$diagnostic_container" >/dev/null 2>&1 || true; fi
  if [ "$build_started" = true ]; then
    podman image rm "$local_image" >/dev/null 2>&1 || true
  fi
  rm -rf -- "$job"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
for tool in podman flock tar realpath sha256sum; do command -v "$tool" >/dev/null; done
# All runs for this account/root share these same lock files; never delete them.
mkdir -p "$root/slots"
exec 8>"$root/slots/config.lock"
flock -x 8
if [ -f "$root/slots/max-builds" ]; then
  stored_max=$(cat "$root/slots/max-builds")
  [[ "$stored_max" =~ ^[1-9][0-9]*$ ]] || { echo 'Invalid stored VM build limit.' >&2; exit 1; }
  if ((max_builds > stored_max)); then
    printf '%s' "$max_builds" > "$root/slots/max-builds"
    printf 'Increased shared DMZ build limit from %s to %s.\n' "$stored_max" "$max_builds"
  elif ((max_builds < stored_max)); then
    echo 'VM build limit is higher than this run requests. Use the current Helm configuration; drain builds before reducing the stored limit.' >&2
    exit 1
  fi
else
  printf '%s' "$max_builds" > "$root/slots/max-builds"
fi
flock -u 8
start=$SECONDS
acquired=false
while [ "$acquired" = false ]; do
  for ((slot=1; slot<=max_builds; slot++)); do
    exec 9>"$root/slots/$slot.lock"
    if flock -n 9; then acquired=true; break; fi
    exec 9>&-
  done
  if [ "$acquired" = false ]; then
    if ((SECONDS-start >= wait_seconds)); then echo 'Timed out waiting for a VM build slot.' >&2; exit 1; fi
    sleep 5
  fi
done
printf 'Acquired shared DMZ build slot %s/%s for %s\n' "$slot" "$max_builds" "$job_id"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
# Keep the slot lock through EXIT cleanup, including push and image removal.
# Each slot owns its writable image metadata and reuses only its own cache.
store_id=$(printf '%s' "$root" | sha256sum)
store_id=${store_id%% *}
podman_root="$root/podman-slots/$slot/storage"
podman_runroot="$XDG_RUNTIME_DIR/mofa-dmz-$store_id/$slot"
mkdir -p "$podman_root" "$podman_runroot"
podman() {
  command podman --root "$podman_root" --runroot "$podman_runroot" "$@"
}
printf 'Isolated Podman storage: %s; runtime: %s\n' "$podman_root" "$podman_runroot"
test "$(podman info --format '{{.Host.Security.Rootless}}')" = true || {
  echo 'The dedicated account must use rootless Podman.' >&2; exit 1;
}
tls_verify=true
if [ -f "$job/metadata/tls-verify" ]; then tls_verify=$(cat "$job/metadata/tls-verify"); fi
case "$tls_verify" in true|false) ;; *) echo 'Invalid registry TLS verification setting.' >&2; exit 1 ;; esac
if [ "$tls_verify" = false ]; then echo 'Registry HTTPS certificate verification is disabled; this setting does not affect encrypted SSH transport.'; fi
proxy_enabled=false
if [ -f "$job/metadata/proxy-enabled" ]; then proxy_enabled=$(cat "$job/metadata/proxy-enabled"); fi
case "$proxy_enabled" in true|false) ;; *) echo 'Invalid DMZ proxy setting.' >&2; exit 1 ;; esac
if [ "$proxy_enabled" = true ]; then
  # Read data only: never source/eval files received from a Secret.
  HTTP_PROXY=$(cat "$job/credentials/proxy/HTTP_PROXY")
  HTTPS_PROXY=$(cat "$job/credentials/proxy/HTTPS_PROXY")
  NO_PROXY=$(cat "$job/credentials/proxy/NO_PROXY")
  for endpoint in "$HTTP_PROXY" "$HTTPS_PROXY"; do
    case "$endpoint" in http://?*|https://?*) ;; *) echo 'Proxy URLs must use http:// or https://.' >&2; exit 1 ;; esac
  done
  export HTTP_PROXY HTTPS_PROXY NO_PROXY
  export http_proxy="$HTTP_PROXY" https_proxy="$HTTPS_PROXY" no_proxy="$NO_PROXY"
  echo 'Approved DMZ proxy enabled for Podman registry operations and build containers; runner does not print its values.'
fi
operation=build
if [ -f "$job/metadata/operation" ]; then operation=$(cat "$job/metadata/operation"); fi
case "$operation" in build|unit-test) ;; *) echo 'Invalid VM operation.' >&2; exit 1 ;; esac
if [ "$operation" = unit-test ]; then
  test_image=$(cat "$job/metadata/test-image")
  test_scope=$(cat "$job/metadata/test-scope")
  test_project=$(cat "$job/metadata/test-project")
  test_root=$(cat "$job/metadata/test-root")
  [[ -n "$test_image" && "$test_image" != -* ]] || { echo 'Invalid test image.' >&2; exit 1; }
  podman image exists "$test_image" || podman pull --tls-verify="$tls_verify" --authfile "$job/credentials/registry.json" "$test_image"
  mkdir -p "$job/test-credentials"
  for credential in nuget.config npm_token; do
    if [ -s "$job/credentials/$credential" ]; then
      cp "$job/credentials/$credential" "$job/test-credentials/$credential"
      chmod 600 "$job/test-credentials/$credential"
    fi
  done
  test_container="mofa-unit-$job_id"
  echo "Running $test_scope unit tests in a rootless VM container."
  podman run --rm --name "$test_container" --user 0:0 --http-proxy=true \
    --workdir /workspace \
    --volume "$job/source:/workspace:Z" \
    --volume "$job/test-credentials:/run/mofa-credentials:ro,Z" \
    --volume "$job/unit-tests.sh:/opt/mofa-unit-tests.sh:ro,Z" \
    --env "TEST_SCOPE=$test_scope" --env "TEST_PROJECT=$test_project" --env "TEST_ROOT=$test_root" \
    --entrypoint /bin/bash "$test_image" /opt/mofa-unit-tests.sh
  test_container=''
  echo 'TEKTON_UNIT_TEST_STATUS=passed'
  exit 0
fi
image=$(cat "$job/metadata/image")
context=$(cat "$job/metadata/context")
containerfile=$(cat "$job/metadata/containerfile")
cd "$job/source"
test -f "$containerfile"
test -d "$context"
for path in "$(realpath -e "$containerfile")" "$(realpath -e "$context")"; do
  case "$path/" in "$job/source/"*) ;; *) echo 'Build path escapes its source directory.' >&2; exit 1 ;; esac
done
diagnostic_image=""
if [ -f "$job/metadata/diagnostic-image" ]; then diagnostic_image=$(cat "$job/metadata/diagnostic-image"); fi
if [ -n "$diagnostic_image" ]; then
  printf '\nBASE IMAGE CHECK: %s\n' "$diagnostic_image"
  echo 'Checking existing local image; no pull, no build cache changes, no network.'
  podman image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' "$diagnostic_image" || {
    echo 'Base image is not available for inspection under this VM account.' >&2; exit 1;
  }
  if podman run --rm --pull=never --network=none --user 0:0 \
    --entrypoint /bin/sh "$diagnostic_image" \
    -c 'set -e; id; node --version; npm --version'; then
    echo 'BASE IMAGE CHECK PASSED: shell, Node and npm run from the local base image.'
    echo 'Continuing with the Dockerfile build; cached intermediate layers are not validated by this check.'
  else
    echo 'BASE IMAGE FAILURE DETAILS (read-only image checks):'
    podman --version || true
    podman info --format 'Storage: {{.Store.GraphDriverName}}; root: {{.Store.GraphRoot}}' || true
    podman image inspect --format 'Local manifest digest: {{.Digest}}' "$diagnostic_image" || true
    if command -v skopeo >/dev/null && command -v timeout >/dev/null; then
      echo 'Quay manifest metadata (30-second maximum; no image pull):'
      timeout 30 skopeo inspect --authfile "$job/credentials/registry.json" \
        --tls-verify="$tls_verify" --format 'Registry digest: {{.Digest}}; platform: {{.Os}}/{{.Architecture}}' \
        "docker://$diagnostic_image" || echo 'Registry metadata unavailable; retain the local diagnostic output.'
    else
      echo 'Registry metadata skipped: skopeo/timeout is unavailable on the VM.'
    fi
    if diagnostic_container=$(podman create --pull=never --network=none --user 0:0 \
      --entrypoint /bin/sh "$diagnostic_image" -c ':'); then
      echo 'Inspecting filesystem paths without starting the diagnostic container:'
      if podman export "$diagnostic_container" | tar -tvf - > "$job/base-file-list"; then
        printf 'Filesystem entry count: '; wc -l < "$job/base-file-list"
        grep -E ' (\./)?(etc/passwd|bin(/sh)?|usr/bin/(sh|bash|node|npm)|([^ ]*/)?ld-linux[^ /]*)( |$)' \
          "$job/base-file-list" || echo 'No matching passwd/shell/Node/loader paths found in exported filesystem.'
      else
        echo 'Filesystem export failed; check the preceding storage/runtime error.'
      fi
      if podman rm "$diagnostic_container" >/dev/null; then diagnostic_container=""; fi
    else
      echo 'Could not create diagnostic container for filesystem inspection.'
    fi
    echo 'BASE IMAGE CHECK FAILED: local base image/container filesystem or runtime issue; Dockerfile/npm install has not run.' >&2
    exit 1
  fi
fi
set --
while IFS= read -r -d '' argument; do set -- "$@" --build-arg "$argument"; done < "$job/metadata/build-args0"
if [ -s "$job/credentials/npm_token" ]; then set -- "$@" --secret "id=npm_token,src=$job/credentials/npm_token"; fi
if [ -s "$job/credentials/nuget.config" ]; then
  nuget_config_path=$(cat "$job/metadata/nuget-config-path")
  case "$nuget_config_path" in
    /*) ;;
    *) echo 'NuGet user config path must be absolute.' >&2; exit 1 ;;
  esac
  case "$nuget_config_path" in
    *[!A-Za-z0-9_./-]*|*/../*|*/..) echo 'Invalid NuGet user config path.' >&2; exit 1 ;;
  esac
  # Parent job/credentials directories are private (0700). Allow the SDK's
  # non-root container user to read the temporary mount without changing owner.
  chmod 444 "$job/credentials/nuget.config"
  set -- "$@" --volume "$job/credentials/nuget.config:$nuget_config_path:ro,Z"
fi
build_started=true
podman build --http-proxy=true --tls-verify="$tls_verify" --authfile "$job/credentials/registry.json" --rm --force-rm \
  "$@" -f "$containerfile" -t "$local_image" "$context"
podman push --tls-verify="$tls_verify" --authfile "$job/credentials/registry.json" \
  --digestfile "$job/digest" "$local_image" "docker://$image"
digest=$(cat "$job/digest")
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || { echo 'Podman returned an invalid digest.' >&2; exit 1; }
printf 'TEKTON_IMAGE_DIGEST=%s\n' "$digest"
