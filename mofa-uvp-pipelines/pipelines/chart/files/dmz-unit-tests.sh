#!/usr/bin/env bash
set -euo pipefail
umask 077
export HOME=${UNIT_TEST_HOME:-/tmp/mofa-test-home} CI=true NX_DAEMON=false
export DOTNET_CLI_HOME="$HOME"
credentials=${UNIT_TEST_CREDENTIALS:-/run/mofa-credentials}
export DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_SKIP_FIRST_TIME_EXPERIENCE=1
mkdir -p "$HOME"
cd -P "${UNIT_TEST_WORKSPACE:-/workspace}"
workspace=$(pwd -P)
case "$TEST_ROOT" in ''|/*|..|../*|*/../*|*/..) echo 'Invalid test root.' >&2; exit 1 ;; esac
resolved=$(cd -P -- "$TEST_ROOT" && pwd)
case "$resolved/" in "$workspace/"*) ;; *) echo 'Test root escapes the checkout.' >&2; exit 1 ;; esac
case "$TEST_SCOPE" in
  backend)
    if [ -s "$credentials/nuget.config" ]; then
      mkdir -p "$HOME/.nuget/NuGet"
      cp "$credentials/nuget.config" "$HOME/.nuget/NuGet/NuGet.Config"
      chmod 600 "$HOME/.nuget/NuGet/NuGet.Config"
    fi
    projects=()
    while IFS= read -r -d '' project; do projects+=("$project"); done < <(find "$TEST_ROOT" -type f -name '*Tests.csproj' -not -path '*/obj/*' -not -path '*/bin/*' -print0)
    ((${#projects[@]} > 0)) || { echo "No backend test project found under $TEST_ROOT; unit tests cannot be marked passed." >&2; exit 1; }
    index=0
    for project in "${projects[@]}"; do
      index=$((index+1))
      printf 'Restoring test dependencies: %s\n' "$project"
      dotnet restore "$project" --disable-parallel --verbosity normal -p:NuGetAudit=false
      printf 'Running backend unit tests: %s\n' "$project"
      dotnet test "$project" --no-restore --configuration Release --logger 'console;verbosity=normal' --logger "trx;LogFileName=unit-$index.trx" --results-directory "$HOME/results"
      grep -Eq '<Counters[^>]*executed="[1-9][0-9]*"' "$HOME/results/unit-$index.trx" || { echo 'The test runner reported no executed tests.' >&2; exit 1; }
    done
    ;;
  frontend)
    [[ "$TEST_PROJECT" =~ ^[a-z0-9][a-z0-9-]*$ ]] || { echo 'Invalid frontend test project.' >&2; exit 1; }
    test -s "$credentials/npm_token"
    token=$(cat "$credentials/npm_token")
    encoded_token=$(printf '%s' "$token" | base64 | tr -d '\n')
    unset token
    export NPM_CONFIG_USERCONFIG="$HOME/npmrc" npm_config_cache="$HOME/npm-cache"
    feed_url='https://azuredevops.mofa.gov.sa/MOFA/UnifiedVisaPlatform/_packaging/uvisaLocal/npm/registry/'
    feed='//azuredevops.mofa.gov.sa/MOFA/UnifiedVisaPlatform/_packaging/uvisaLocal/npm'
    {
      echo 'registry=https://registry.npmjs.org/'
      echo 'strict-ssl=false'
      for scope in gs-ui gs gs-utils gs-shared library gs-theme; do printf '@%s:registry=%s\n' "$scope" "$feed_url"; done
      for path in "$feed/registry/" "$feed/"; do
        printf '%s:username=MOFA\n%s:_password=%s\n%s:email=ci@mofa.gov.sa\n' "$path" "$path" "$encoded_token" "$path"
      done
    } > "$NPM_CONFIG_USERCONFIG"
    unset encoded_token
    echo 'Installing frontend test dependencies on the VM.'
    npm install --prefer-offline
    npm install --no-save @nx/nx-linux-x64-gnu @rollup/rollup-linux-x64-gnu
    printf 'Running frontend unit tests: %s\n' "$TEST_PROJECT"
    npx --no-install nx test "$TEST_PROJECT" --watch=false --passWithNoTests=false
    ;;
  *) echo 'Unit test scope must be backend or frontend.' >&2; exit 1 ;;
esac
