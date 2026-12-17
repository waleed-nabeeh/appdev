# Application pipelines

For coordinated releases use the [release workflow quick reference](../release/README.md#release-workflow-quick-reference): [normal preprod](../release/README.md#normal-preprod-release), [hotfix](../release/README.md#hotfix-release), or [PROD promotion](../release/README.md#target-environment). The release worker starts selected BE/FE builds automatically after PR approval; no separate manual build is needed.

Install Helm chart `pipelines/chart` as release `release-pipeline` in namespace
`devops`, using this directory's values.yaml. Keep all relative paths together.

For Argo CD installation and the existing Helm ownership handoff, use the
[chart installation guide](../../README.md#managing-this-chart-through-argo-cd).

## Active configuration

| Purpose | Repository | Branch | Path |
| --- | --- | --- | --- |
| Backend source / PR target | UnifiedVisaPlatform.Backend | preprod | backend service catalog |
| Frontend source / PR target | UnifiedVisaPlatform.Frontend | preprod | frontend service catalog |
| Preprod GitOps | argocd | pre-production | pre-production/apps/backend.yaml and frontend.yaml |
| PROD GitOps | argocd | production | production/apps/backend.yaml and frontend.yaml |
| Manual DR GitOps | argocd | dr | dr/apps/backend.yaml and frontend.yaml |
| Version records | uvisa-versioning | master | environments/preprod/ |

All repository URLs are set in values.yaml. The chart enables 17 backend services,
3 frontend portals, their launchers/fanouts/promotions, Keycloak, Foundation CI,
generic Helm chart publication, and the 3scale pipeline/launcher. All customer
installation settings are in this directory's `values.yaml`; no separate 3scale
or chart-publishing values overlay is needed.
Image build/push and backend/frontend unit tests run on the configured DMZ VM.
Source scanning, image security gates, signing and GitOps work remain in OpenShift.
Both build arguments remain dev; changing source branch does not change build args.
Unit tests are currently disabled by the shared testsEnabled flags. When enabled,
they run on the VM and failures block both frontend and backend lanes.

The backend catalog includes gateway-service, payment-service and authserver-service.
Gateway source is under gateways/web; its GitOps keys remain pre-gateway-service,
prod-gateway-service and dr-gateway-service. Directory and Application names differ.

## Deploy and run

```bash
helm lint ./pipelines/chart -f config/application-build/values.yaml \
  --set releaseLifecycle.triggers.credentials.create=false
helm upgrade --install release-pipeline ./pipelines/chart -n devops \
  -f config/application-build/values.yaml
```

Apply after active runs finish. Keep the same Helm release/namespace. From the
OpenShift console start application-backend-build or application-frontend-build:

```text
services: all (or comma-separated enabled services)
source-revision: preprod
selection-mode: manual
image-tag: empty
```

Follow the reported *-build-fanout-* run, not just the launcher result. Successful
selected lanes complete build, RHACS scan/policy gate and RHTAS signing before
GitOps tags and version completion are published. Existing application configuration
is required; the pipeline never creates a missing Application or target file.
Unexpected repositories or digest pins fail rather than being rewritten.

For PR mode configure Azure hooks in the actual source repositories, targeting
preprod. Created/source-updated active clean PRs build affected services; shared
paths rebuild all enabled services. Conflict checks use the live Azure API.
This remains an open-PR/preprod flow, not R2 release-manifest orchestration.

## Add a service

### Exact files to change for pipeline inclusion

A new service requires changes in two files, relative to this repository root:

| Scope | Service definition | Enablement |
| --- | --- | --- |
| Backend | `pipelines/chart/files/backend-services.json` | `backendBuild.selectedServices` in `config/application-build/values.yaml` |
| Frontend | `pipelines/chart/files/frontend-services.json` | `frontendRelease.selectedServices` in `config/application-build/values.yaml` |

If the service already exists in the catalog, only append its name to the enabled
list in values.yaml. Preserve all existing entries. Changes take effect after a
Helm upgrade, not merely after committing the files.

For a new backend service, append an object to the catalog JSON array:

```json
{
  "name": "new-service",
  "project": "services/new/MOFA.New/MOFA.New.csproj",
  "containerfile": "services/new/MOFA.New/Dockerfile",
  "context": ".",
  "paths": ["services/new/"]
}
```

Replace the example with the actual source layout. `paths` determines which PR
file changes select this service; `containerfile` and `context` determine the image
build. Keep valid JSON commas between objects. For frontend, follow an existing
portal entry: `project` is the frontend build project name, not a .csproj path.

Append the matching name to the existing values list:

```yaml
backendBuild:
  selectedServices:
    # Retain all existing service names, then append:
    - new-service
```

For frontend use the existing `frontendRelease.selectedServices` list instead.
Do not replace the full list with this illustrative snippet.

Helm generates the dispatch catalog, clone/build/scan/gate/sign lanes, optional test
lanes, workspaces, version result declarations and default service lists. **Do not
edit Task or Pipeline templates or rendered OpenShift objects for each service.**
The existing scope webhook discovers the service through its catalog paths; a new
webhook is not needed for another service in the same source repository.

From the repository root:

```bash
helm lint ./pipelines/chart -f config/application-build/values.yaml \
  --set releaseLifecycle.triggers.credentials.create=false
helm upgrade --install release-pipeline ./pipelines/chart -n devops \
  -f config/application-build/values.yaml
```

Start `application-backend-build` (or `application-frontend-build`) with only the
new service selected, source-revision=preprod and selection-mode=manual. Leave
image-tag empty. Follow the reported child fanout run, then test PR path detection.

### Separate deployment prerequisites

Pipeline inclusion does not create deployment configuration. Add and review the
service's Application entries in the actual argocd repository before building or
promoting: preprod branch pre-production under pre-production/apps/, PROD branch
production under production/apps/, and DR branch dr under dr/apps/, as required.
Use the scope's backend.yaml or frontend.yaml and the established pre-/prod-/dr-
Application naming. Confirm image repository, destination, runtime Secrets, Routes,
resources, chart version, registry/feed/source access and RHACS policy coverage.

If promotion will sync Argo, append the PROD/DR Application names to the existing
`applicationPromotion.argo.permissions[].applications` list in the same values.yaml.
No extra pipeline template file is required for this permission change. Missing
application entries fail clearly; there is no automatic onboarding/preparation.

## Credentials and dependencies

Existing Secret names are git-credentials, registry-auth, npm-auth, rhacs-auth,
pipeline-proxy and dmz-build-ssh. See [credential synchronization](README-vault-secrets.md).
The NuGet.Config file is credential-free and belongs in the backend source checkout.
The DMZ runner supplies per-job NuGet credentials using the existing Git Secret;
it does not require Dockerfile edits. Maintain the approved package sources/proxy
bypass and feed permissions. Credential separation remains a security review item.

See [DMZ operation](README-dmz-build.md), [network dependencies](README-network-access.md),
[versioning](README-versioning.md) and [promotion](../application-promotion/README.md).
Platform installation, image mirroring, Vault lifecycle and one-time credential
migration are not part of this pipeline chart's operations.

## Keycloak and Foundation (R2 use)

For a simple manual Helm chart publication run, start
**Pipelines → application-helm-chart-publish → Start** in `devops` using service
account `pipeline`. Enter `source-url`, `source-revision`, `chart-path`,
`chart-version`, and optionally `values-file`. The existing values file enables
this launcher under `foundationCi.launcher`; no extra Helm overlay is needed.
It automatically binds the Git/registry Secrets and a fresh workspace, then runs
clone → validate → package → publish through the existing Foundation CI worker.
Follow the child PipelineRun shown in its `pipeline-run` result for completion.
There is no mode or commit input, and it performs no GitOps/Argo operations.
See [chart publishing instructions](../helm-chart-publish/README.md).

Start **application-keycloak-run** in the `devops` console using service account
`pipeline`. Keep `source-revision=keycloak-custom`; leave `image-tag` empty to use
the source commit tag, or enter a new image tag. No workspace selection is needed:
the launcher binds `git-credentials` and `registry-auth` and requests a fresh 3Gi
workspace. Follow the `keycloak-build-*` child named in its `pipeline-run` result;
launcher success confirms creation, not build completion.

application-keycloak-build validates existing provider/JDBC inputs, builds a
candidate image, scans/gates, publishes the final digest and signs it. It does not
install or deploy Keycloak. Keycloak policy failures are currently advisory through
allowSecurityGateFailure=true; restore blocking enforcement when approved.

application-foundation-ci validates/packages/publishes one selected Helm chart to
OCI. Dependencies must be available/vendored. It does not install infrastructure or
orchestrate releases. Its configured repository is still RedHat_HelmCharts/dev until
a separately reviewed Foundation source mapping is supplied. Required base images,
CLI images and registries must already be provisioned by the platform owner.

## Verification

Run `ruby scripts/validate.rb` from the repository root with the documented tool
prerequisites. Local checks cannot establish live Azure hooks, registry policies,
Argo health, runtime Secrets or application flows; verify these in the target
environment after installation.

## Coverity SAST — selected backend and frontend services

The shared `values.yaml` enables `coverity.enabled` for every selected service in
the existing catalogs: 17 backend services and 3 frontend portals. It adds no scans
for unselected services; 3scale is unchanged. The flow is
clone pinned source -> VM unit tests -> Coverity capture/analysis
-> existing image build -> RHACS scan/gate -> sign -> GitOps/versioning. The
selected-only dispatcher retains Coverity only when its matching service is selected.
Capture/analysis failures block the lane and therefore the combined release PR.
This is Coverity source SAST, separate from RHACS container-image scanning and
Black Duck SCA. Successful analysis alone does not enforce a defect-count policy.

First load/push `coverity-pipeline-tools:2026.3.0-2` using the delivered loader,
then pull develop and apply the usual Helm upgrade with this same values file.
Start `application-backend-build` with a catalog selection such as
`services: acl-service,core-service`, or `application-frontend-build` with
`services: admin-portal,applicant-portal`. Keep their current
preprod sources. These are normal artifact/GitOps-writing pipelines; for a combined
release use [application-release-prepare](../release/README.md), target-environment
preprod and the agreed product base-version. Selection comes from the committed release
inputs. After approval/merge, the worker starts the selected flows.

In each actual fanout run, check `coverity-<selected-service>`.
Each stage prints a timestamped start/end and a heartbeat every 60 seconds while
running. `coverity.streamLogs: true` shows tool output. `coverity.logDetail: progress`
keeps phases, warnings, errors and summaries while suppressing internal-command
chatter and ticker bars. Set logDetail=full for the full diagnostic output. Complete
stage logs are retained on the source PVC in either mode. This includes tool progress,
warnings and errors and can include source paths/feed details. Shell tracing stays
off and passwords are never passed on command lines. Set streamLogs=false later
to return to private tool logs with only stage timing/heartbeats in the console.
Private diagnostic logs and idir are retained at the source workspace root under
`coverity-<service>/` (outside the image build checkout). A Task retry recreates its
own idir. The scanner image needs ephemeral storage for ~10.1 GB unpacked, plus
source PVC capacity for analysis intermediates.

Backend services use C# **buildless** capture on Hub, limited to each selected
service's `paths` from `files/backend-services.json`, plus `shared/` when present.
This includes ordinary services, the gateway and auth server without special cases. There is no `dotnet restore`, application compilation or Git/NuGet
credential binding in the scan Task. Automatic build-command inference is disabled.
The ordinary application image build remains on its existing DMZ path. Coverity can
still attempt its own dependency discovery; unreachable feeds may cause warnings
and reduced type resolution. The offline validation completed capture and analysis despite an unavailable
package reference. Review capture warnings and analyzed-file counts for each
project as part of scan coverage acceptance.

Frontend stays buildless, capturing the selected portal's catalog `paths` plus
shared `libs/` when present, without npm install. This does not replace the Angular build. BOTH scan paths require a
positive `FILES CAPTURED` count from the pinned 2026.3 CLI summary before analysis;
zero or missing capture counts fail rather than report a successful empty scan.

### Server upload authentication

The Black Duck Coverity integration captures and analyzes the selected source.
Server publishing is controlled by `coverity.upload.enabled`. The license enables
analysis; server credentials authorize publishing results. An auth-key FILE is optional: use either an admin-issued authentication
key OR a permitted scanner username/password. Do not paste credentials into values.
Create the same Secret name configured in `coverity.authSecretName`:

```bash
# Option A: admin-issued authentication key; paths are private local files.
oc -n devops create secret generic coverity-auth \
  --from-file=auth-key=/secure/path/auth-key \
  --from-file=ca.crt=/secure/path/mofa-ca-chain.pem

# OR option B: username/password, if enabled by the Coverity administrator.
# The password file should have no trailing newline.
oc -n devops create secret generic coverity-auth \
  --from-file=username=/secure/path/username \
  --from-file=password=/secure/path/password \
  --from-file=ca.crt=/secure/path/mofa-ca-chain.pem
```

If the Secret is already managed by Vault/External Secrets, update that source
instead. Do not create both options as separate Secrets. `ca.crt` is optional only
if the server certificate is already trusted. TLS verification stays enabled;
new certificates are not blindly trusted. Passwords use COVERITY_PASSPHRASE_FILE,
not process arguments. Auth keys take precedence if both methods are present.

Have the admin provide an existing Coverity stream for EACH service that will
upload, with scan-upload permissions for the chosen identity. The two sample
services need only their two mappings initially; other services can be added later.
Set names in this same values file (examples, not actual stream names):

```yaml
coverity:
  upload:
    enabled: true
    url: https://sit-bal-sasa-rp.mofa.gov.sa:8443
  streams:
    backend:
      acl-service: "<existing ACL stream name>"
      core-service: "<existing core stream name>"
    frontend:
      admin-portal: "<existing admin stream name>"
      applicant-portal: "<existing applicant stream name>"
```

Merge these keys into the existing block; retain image/enabled/authSecretName.
Apply the usual Helm upgrade again and rerun the selected service pipelines.
Missing stream mappings fail the selected scan before capture when upload is on.
Separate service streams prevent one service snapshot from replacing another
service's results in the same stream. There is no implicit scope-wide stream fallback.
No automatic creation of server projects/streams. The installed 2026.3 command
help supports HTTPS upload via --url; the legacy commit protocol/port 9090 is
marked deprecated. Server-side HTTPS upload availability still needs a live test.
Confirm the resulting snapshots in those streams show the pinned source SHA.
Upload failures fail the scan task. Defect severity thresholds and the enterprise
quality gate must be agreed/configured separately; no threshold is invented here.

Customer evidence: ACL and admin-portal capture/analysis both passed customer-side;
ACL includes incomplete/failed captures that still need review. Other catalog
services have script/selection regression coverage, not confirmed customer scans.
Local evidence: licensed buildless C# capture and analysis with network disabled
captured/analyzed two C# files despite an unavailable NuGet package reference. The
frontend synthetic test captured/analyzed two TypeScript files. Installed 2026.3
CLI help/schema and official [2026.3 support matrix](https://docs.blackduck.com/r/coverity/2026.3/coverity-documentation/point-and-scan-and-the-cli-support-matrix.html)
confirm full-client C# buildless support. Full customer project coverage and server upload still require confirmation.
Angular 21/TypeScript 5.9 coverage and defect gating are tracked as separate
validation activities.
To disable source scanning, set `coverity.enabled: false` and upgrade the same release.

### Chart-managed username/password Secret

To have Helm create `coverity-auth`, pass the two private credential files while
upgrading. Do not place their contents in the tracked values file:

```bash
helm upgrade --install release-pipeline ./pipelines/chart -n devops \
  -f config/application-build/values.yaml \
  --set coverity.credentials.create=true \
  --set-file coverity.credentials.username=/secure/path/coverity-username \
  --set-file coverity.credentials.password=/secure/path/coverity-password
```

If needed, add `--set-file coverity.credentials.caCertificate=/secure/path/mofa-ca-chain.pem`.
For subsequent upgrades, use the ordinary Helm command without credential flags.
The chart looks up the installed Secret and preserves its data when it belongs to
this release, including the CA certificate. Supply --set-file again only for initial
creation or when rotating a credential/certificate. Individual fields can be updated
without resupplying the others. The Helm identity must be able to read the Secret.
Helm stores rendered credentials in its namespace release Secrets; restrict access
as for other credentials. Do not use `helm template` or `--debug` with real inputs
in shared logs. The supplied password input file has no trailing newline.
Skip the separate `oc apply` of coverity-auth.yaml for this approach. If a Secret
with that name already exists outside Helm, preserve it and use the existing-Secret
approach instead of forcing adoption. With credentials.create=false, an installed Secret owned by this release is still
rendered and retained automatically. An existing externally managed Secret is
referenced without being adopted or modified. Transfer ownership deliberately if
moving credentials to another manager. Server upload
still requires per-service stream names and upload.enabled=true.

### Check the server and discover existing streams

After applying the chart, start **application-coverity-server-check** in the
OpenShift console, namespace **devops**, using ServiceAccount **pipeline**.
No parameters or source selection are needed. It uses the configured HTTPS URL,
credential Secret and optional CA to run `cov-manage-im --mode streams --show`.
This read-only operation lists existing streams visible to the account; it creates
no projects or streams and uploads no scan results. Authentication/list access does
not by itself prove scan-upload permission.

If successful, use the returned exact stream names in the service mappings and
then enable upload for the selected scans. If no suitable streams are visible,
the Coverity administrator must identify or provision the intended destinations.
TLS/authentication failures remain errors. The check has a five-minute timeout.
The image uses imagePullPolicy=IfNotPresent to reuse a node's cached image.

## Azure webhook authentication

Both backend and frontend listeners require HTTPS Basic authentication. Use the
same credentials in the Azure DevOps service-hook settings:

- Username: `azure-devops`
- Password: the supplied webhook password (stored only in the private Secret material)

For initial setup, provision the application-hook Secrets through the existing
secret-management process or the privately prepared `mofa-webhook-secrets.yaml`.
Normal upgrades reuse installed Secrets. It sets the `authorization` key in backend-pr-webhook-auth and
frontend-pr-webhook-auth. The listeners compare the complete Authorization header
against those Secrets. No password is stored in this repository or tracked values.
Keep each webhook on its existing HTTPS route and repository/target-branch filters.
Manual console starts do not need a webhook password. Changing authentication does
not change source selection, PR checks or the release approval process.

## Unit tests on the VM

With testsEnabled=true and remote image builds active, each selected lane uses
`unit-test-dmz` before Coverity and image building. It reuses the same SSH runner,
rootless Podman slots, full source transfer and private feed/proxy credentials.
The existing dotnet and nodejs24 image references supply the test containers.
No SDK or npm package installation takes place on Hub for this stage.

Backend: discover `*Tests.csproj` below the selected service root, restore their
packages, run `dotnet test`, and require a TRX result with executed tests. The
application csproj itself is not treated as a test project. Frontend: install test
dependencies and run the selected Nx test target with watch mode off and
passWithNoTests=false. Both scopes block on test failure.

The supplied backend snapshot contains test projects for 15 services. Gateway and
authserver have no matching test projects; their test stage reports that explicitly
and fails. Add real tests in source before expecting those lanes to pass. Start
customer validation with acl-service and admin-portal. Test projects may have their
own data/service dependencies which must be reachable from the VM.

## Signing client and cleanup

Signing and signature verification download the cosign CLI archive from the
configured internal RHTAS CLI service on each run, decompress it and initialize
the configured trust root. This restores the original tool acquisition behavior;
no public internet endpoint is used to obtain the signing client.

application-build-pvc-cleanup is enabled and unsuspended, Friday 03:00 Asia/Riyadh,
with dryRun=false and its cleanup ServiceAccount/RBAC. It deletes only eligible
completed-run PVCs, preserving active pods. From the bastion, check actual execution:

```bash
oc -n devops get cronjob application-build-pvc-cleanup
oc -n devops get jobs --sort-by=.metadata.creationTimestamp
```
