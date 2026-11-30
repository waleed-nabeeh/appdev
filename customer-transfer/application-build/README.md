# Frontend and backend application builds

Helm chart: `pipelines/chart/`. Release: `release-pipeline`. Namespace: `devops`.
Use this folder's **single values.yaml**; no other overlays or `--set` flags are
required for the current customer setup.

## Current repository mapping (30 November 2026)

| Purpose | Repository | Branch | Path |
| --- | --- | --- | --- |
| Backend source and PR target | UnifiedVisaPlatform.Backend | preprod | service catalog paths |
| Frontend source and PR target | UnifiedVisaPlatform.Frontend | preprod | service catalog paths |
| Preprod application values | argocd | pre-production | pre-production/apps/backend.yaml and frontend.yaml |
| PROD application values | argocd | production | production/apps/backend.yaml and frontend.yaml |
| Manual DR application values | argocd | dr | dr/apps/backend.yaml and frontend.yaml (assumed DR pattern) |
| Versioning | uvisa-versioning | master | environments/preprod/ (new pipeline structure beneath this directory) |

Both PR hooks must be configured in the **actual source repositories**, for PR
created/source-updated events targeting `preprod`. Existing Route names are retained;
copy each existing Route URL to the corresponding actual repository's service hook.
Hooks on RedHat_* repositories will no longer pass the repository filter. Conflicts
remain checked against the live Azure API; multi-service and shared-path selection
are unchanged. Opening/updating an active clean PR still builds before merge;
this change does not add reviewer approval or release/* orchestration.

All **17 backend services** and all 3 frontends are enabled. The 3 additions are
`gateway-service`, `payment-service` and `authserver-service`. Their preprod GitOps
Application entries, build paths, registry access, Secrets and policy coverage must
exist. The temporary preparation task fills missing application definitions. For configured
onboarding services, missing baseline entries use a new counter; existing RC tags
remain a floor. Successful builds fill missing preprod entries and normalize their
image identity; failed builds cannot update GitOps. See the promotion README for
the temporary preprod/PROD preparation sequence.
The VM retains 14 shared slots: enabling 17 services does not increase VM concurrency.
The frontend/backend build arguments remain `dev` pending an application-team
review of certificate selectors and compiled frontend endpoints.

Only eight Pipelines are installed: frontend/backend launchers, their two fanouts,
their two promotions, Keycloak and Foundation CI. Legacy release/promotion/validation
Pipelines and DMZ smoke tests are disabled. The DMZ build Task remains required by
active builds. Helm upgrade removes disabled resources **owned by this release**;
separately applied validation objects need a separate ownership review. Do not delete
active PipelineRuns, Secrets, PVCs or shared Tasks as part of this chart cleanup.
Apply only after active runs have completed. Back up `helm get values` and
`helm get manifest`; rollback using the previous Helm revision if needed.

Start one backend and one frontend manually after upgrade, then test a clean PR
in each actual repo. Test a two-service change, a shared-directory change and a
conflicting PR before running the complete service set. Local validation does not
prove repository permissions, Azure service-hook delivery or Argo application health.

The customer values enable **DMZ image builds for the full frontend/backend
workflows** (`remoteBuild.useForApplicationBuilds: true`). Clone, RHACS
scan/policy gate, signing and GitOps updates stay on Hub. Backend and frontend
unit tests are temporarily disabled in this customer configuration. Only container
build/push runs on the VM, with 14 shared build slots across both scopes.
For SSH, credentials, workspaces, smoke tests and rollback, use the
[DMZ build instructions](README-dmz-build.md).

For firewall/proxy preparation and the internal-only target, use the
[network access requirements](README-network-access.md). It separates package
feeds, registry/CDN downloads and conditional installer endpoints by source.

### Backend NuGet configuration transfer

Copy this folder's `NuGet.Config` to the root of the backend source repository
on branch `preprod`, review and commit it there, then start a fresh build. Adding it
to appdev alone does not change application restores. It enables the internal
`MofaNuget@Local` feed and direct nuget.org access alongside the existing ABP
endpoint, and limits requests to four per source per NuGet process. Both the
internal feed and nuget.org are eligible for public packages, including `Volo.*`;
ABP is also eligible for `Volo.*`. Explicit `Volo.*` mappings on both public
sources preserve eligibility alongside ABP's more specific pattern. These are
eligible sources, not ordered fallbacks; NuGet may query sources concurrently.
Direct nuget.org access does not populate the internal feed's cache.

The file contains no package credentials or proxy settings. Existing
`pipeline-proxy` configuration must bypass the external proxy for
`azuredevops.mofa.gov.sa` and allow nuget.org package endpoints/CDNs and ABP
through the approved proxy. If the internal
feed requires authentication, supply it securely to restore inside the image
build; Git checkout credentials are not automatically NuGet credentials. A
401/403 must be resolved before the full build test. Test `acl-service` first,
then the full set. XML validation here does not verify live feed access.

The DMZ backend build reuses the existing `git-credentials` workspace's
`.git-credentials` entry for the configured backend Azure host. It creates a
per-job NuGet XML file containing only `packageSourceCredentials/MofaNuget`,
using the resolved username/PAT with Basic authentication. This file stays outside
the source checkout and is mounted read-only during all Dockerfile RUN steps.
The repository `NuGet.Config` still supplies feed URLs, source mappings and limits.
**No Dockerfile changes are required.** Do not commit a PAT into NuGet.Config.

The mount target is `remoteBuild.nugetUserConfigPath`, defaulting to
`/opt/app-root/.nuget/NuGet/NuGet.Config`, matching HOME=/opt/app-root in the
current customer .NET SDK logs. NuGet merges user credentials with repository
configuration. If the SDK HOME changes, update this path to the corresponding
`$HOME/.nuget/NuGet/NuGet.Config`. An explicit `dotnet --configfile` that bypasses
user configuration needs separate handling; the current reference commands do
not specify it. Frontend and non-DMZ build paths are unchanged.

The temporary file is readable by the container user, protected on the VM by
private per-job directories, and removed with job credentials on normal exits,
including failures. Podman mounts it with `ro,Z`; the runner does not copy it
into the source or image. Do not add Dockerfile commands that print/copy the
user credentials config. The account must have feed access and the PAT must
have Packaging Read scope (confirmed by the user for this test).

After pulling appdev, apply Helm, retain the prepared credential-free
`NuGet.Config` in backend `preprod`, and start a fresh ACL build. No new OpenShift
Secret, backend Dockerfile edit or manual VM setup is needed. Existing smoke
PipelineRuns do not bind `nuget-auth`; use the full backend entry for this test.

For the new Git-only copy of selected preproduction images into production and
DR values, use [Application Promotion](../application-promotion/README.md).
It uses this same values file and keeps the current application names unchanged.

## Pipeline Secrets from Vault

The customer values enable ESO mappings for the six existing pipeline Secrets,
using the existing `vault-backend` SecretStore with Merge/Retain lifecycle.
Populate matching raw values in Vault and grant the store's role read access
before upgrading. Helm does not upload current Secret values to Vault.
See [Vault wiring and validation](README-vault-secrets.md). Pipeline Secret names
and build Tasks are unchanged; no Dockerfile changes are needed.

## Release 1 frontend/backend versioning

The customer values now enable automatic service versioning. Leave `image-tag`
empty. New service counters continue above existing preprod RC tags where present; otherwise the seed is **1.0.0-rc.1**. Subsequent
runs reserve versions before building and record successful artifacts after the
GitOps commit. Metadata is maintained on **RedHat_HelmCharts/ocp** under
`versioning/`; deployment values remain on **RedHat_HelmCharts/dev**.

Read [Versioning setup and customer tests](README-versioning.md) before the first
run. Source branches, build arguments, scans, signing and DMZ execution are
preserved. This is the V1.0/R1 versioning addition, not V1.3 release orchestration.

## Weekly workspace PVC cleanup

The customer values enable Helm-managed CronJob `application-build-pvc-cleanup`
in the release namespace (`devops`), every Friday at **03:00 Asia/Riyadh**.
Configure `pvcCleanup.schedule`, `timeZone`, `dryRun`, or `enabled` in the single
values file. Chart defaults leave cleanup disabled for other installations.
CronJob `timeZone` requires Kubernetes 1.27 or later; verify with
`oc explain cronjob.spec.timeZone` on the customer cluster before installation.

The job requests deletion only for backend/frontend fanout-labelled PVCs whose
matching PipelineRun UID has a terminal Succeeded condition and completionTime.
It skips active owners, unknown/orphan owners, claims already terminating, and
claims referenced by nonterminal pods. It rechecks the claim and uses UID and
resourceVersion deletion preconditions. It never force-removes finalizers.
Kubernetes PVC protection can delay actual deletion until pods release claims.
New pods referencing a claim after the check remain subject to that protection.

PipelineRuns, TaskRuns, pods and logs are retained. Deleting workspaces means
those completed runs cannot reuse their old source workspace for debugging or
retries; start a fresh entry run. Storage reclamation follows the PV reclaim
policy, so Retain volumes need administrator handling. VM Podman caches are
not affected. The dedicated namespaced Role allows read/list/delete PVCs,
read-only pod listing and PipelineRun lookup. Kubernetes RBAC cannot restrict
PVC deletion by label; owner/label protections are enforced by the script.

Helm upgrade installs the schedule; it does not immediately start cleanup.
Inspect after installation:

```bash
oc -n devops get cronjob application-build-pvc-cleanup
oc -n devops get jobs --sort-by=.metadata.creationTimestamp
oc -n devops get pvc -l 'pipeline in (backend-build-fanout,frontend-build-fanout)'
```

For a preview, set `pvcCleanup.dryRun: true` and upgrade Helm. Then:

```bash
oc -n devops create job --from=cronjob/application-build-pvc-cleanup pvc-cleanup-preview
oc -n devops logs -f job/pvc-cleanup-preview
```

Preview logs say `WOULD DELETE`; restore `dryRun: false` and upgrade to enable
Friday deletions. Use a fresh Job name when repeating previews. Suspend future
cleanup through `oc -n devops patch cronjob application-build-pvc-cleanup --type=merge -p '{"spec":{"suspend":true}}'`;
this does not stop an already-running Job. Set `pvcCleanup.enabled: false` and
upgrade to remove the chart-managed cleanup resources. Deleted PVCs cannot be
restored by disabling cleanup; start new builds to provision new workspaces.

Local checks: `ruby tests/application-build/pvc-cleanup-validate.rb` and
`node tests/application-build/pvc-cleanup.test.cjs`. They do not delete live PVCs.

## Manual start in the OpenShift console

1. Select project **devops**, then **Pipelines → Pipelines**.
2. Choose **application-backend-build** or **application-frontend-build**.
3. Select **Start**. The Pipeline provides defaults for the full service list,
   source URL, source revision, `env: dev`, and optional commit/diff inputs.
4. Change only `services` for the usual manual test, for example
   `acl-service,core-service` or `admin-portal,applicant-portal`.
5. Leave `selection-mode: manual` and the other defaults, then select **Start**.
   Use the existing `pipeline` service account if the form asks for one.
6. The short entry run prepares the build. Its **build-pipeline-run** result names
   the actual run: `backend-build-fanout-...` or `frontend-build-fanout-...`.
   Open that run to see every selected service lane and the final GitOps task.

The console entry declares **no workspaces**. Credential mounts, approved images,
source defaults, build arguments and selected-service PVCs are managed internally.
You see one short launcher PipelineRun plus one build PipelineRun per scope.
There are no per-service child PipelineRuns. A successful launcher means the
build was created; check the actual build run's status for the build/GitOps outcome.
The console interaction still needs live validation on the customer cluster.

| Scope | Start this Pipeline | Defaults | Actual build template | GitOps file |
| --- | --- | --- | --- | --- |
| Backend | `application-backend-build` | 14 services, source branch `test`, env `dev` | `application-backend-build-fanout` | `app-chart/backend.yaml` |
| Frontend | `application-frontend-build` | 3 portals, source branch `test`, env `dev` | `application-frontend-build-fanout` | `app-chart/frontend.yaml` |

Both GitOps files are updated in **RedHat_HelmCharts**, branch **dev**. Their
application keys use the preproduction prefix: `acl-service` updates
`pre-acl-service.overrideValues.image.tag`, and `operational-portal` updates
`pre-operational-portal.overrideValues.image.tag`, under
`argocd-applications.applications`. The single values file sets
`dispatch.gitops.applicationNamePrefix: "pre-"` and `applicationNameSuffix: ""`
for both scopes. Keep service inputs and Quay image names without that prefix.
Only selected services' tags change; a missing `pre-` entry fails the update.
Existing applications must already be present in the two destination files.

For the first full-workflow validation, start one service per scope:
`acl-service` for backend and `admin-portal` for frontend. Once successful, expand
the service list. Other portals use their own Dockerfiles; apply the working
frontend builder image and required fixes there before selecting all three.
Backend unit tests are temporarily omitted with `backendBuild.testsEnabled: false`.
If restored, the existing test Task still runs on Hub and needs package access;
VM test execution has not been implemented. RHACS policy gates remain blocking for both application workflows.
Successful full runs update the selected `pre-` GitOps entries; Argo CD deployment
and application readiness must be checked separately.

## Apply Helm and test from the CLI

From the customer appdev checkout:

```bash
git pull --ff-only origin develop
helm lint ./pipelines/chart -f customer-transfer/application-build/values.yaml
helm upgrade --install release-pipeline ./pipelines/chart -n devops \
  -f customer-transfer/application-build/values.yaml
```

After the upgrade succeeds, these two manual PipelineRun files start the same
entry Pipelines as the console. They supply **only services** as a parameter:

```bash
oc create -f customer-transfer/application-build/backend-pipelinerun.yaml
oc create -f customer-transfer/application-build/frontend-pipelinerun.yaml
oc -n devops get pipelineruns -l app.kubernetes.io/part-of=application-build
```

Edit `params.services` in either file before creating it. All other inputs come
from Pipeline defaults. The manual files use the existing `pipeline` service
account and need no workspace bindings. Helm installation itself starts no builds.
Required existing Secrets are `git-credentials`, `registry-auth`, `npm-auth`,
`pipeline-proxy` and `rhacs-auth`. The dispatcher also retains its optional
credential workspace for earlier standalone TaskRun examples.

## Parameters and selected-only graphs

| Parameter | Default / use |
| --- | --- |
| `services` | Explicit full comma-separated enabled list. Edit to choose fewer; `all` is also accepted. Spaces are trimmed, duplicates deduplicated, unknown/empty names rejected. |
| `source-url` | Matching customer backend/frontend HTTPS repository URL. Used for resolution and cloning. |
| `source-revision` | Both backend and frontend `test`. |
| `env` | `dev`. Backend builds receive `CERT_KEYWORD=$(params.env)`; frontend builds receive `BUILD_ENVIRONMENT=$(params.env)`. |
| `source-commit` | Empty resolves the source branch once; optionally provide a full SHA for a rebuild. |
| `image-tag` | Leave empty with automatic versioning. With `versioning.enabled: false`, empty uses the short SHA and a manual tag is supported. |
| `selection-mode` | `manual` for console/CLI service lists; PR triggers supply `diff`. |
| `target-commit` | Empty for manual; a full target SHA is required for diff selection. |

**Legacy tagging only (`versioning.enabled: false`):** for a manual tag in the console, open **application-backend-build** or
**application-frontend-build → Start**, select your comma-separated `services`,
and set **image-tag** to `pre-test-20261028-01` (choose a fresh tag for each test).
Keep `env: dev` and the other source defaults unless needed. The dispatcher
passes the tag through build, scan, gate, sign and the final GitOps update.
For example, `acl-service` builds `devops/acl-service:pre-test-20261028-01` and
updates `pre-acl-service.overrideValues.image.tag` to that exact value.
This builds from the selected source; it does not just retag an existing image.
Reusing a tag already present in GitOps can produce no Git change; with tag-only
deployment values it also does not guarantee a rollout. PR triggers continue
using automatic commit tags by default. Manual tags use the
[OCI tag format](https://github.com/opencontainers/distribution-spec/blob/main/spec.md#pulling-manifests),
up to 128 ASCII characters with letters, numbers, underscores, dots and hyphens;
the first character must be a letter, number or underscore.

The entry Pipeline calls the same dispatcher used for PRs. Before starting the
build, it copies the Helm-installed fanout template and retains only selected
lanes, their results/workspaces, and one GitOps task. The generated build run
stores this graph in `spec.pipelineSpec`. Unselected services have no lanes,
TaskRuns or PVCs. Changing the services parameter on an already-prepared build
cannot regenerate its graph; start the entry Pipeline again with the new list.

For PRs, the dispatcher computes the merge-base diff between the supplied source
and target SHAs, then matches changed paths against the catalog. Backend service
paths include the full service folder: `services/acl/` selects ACL, including
changes in its sibling domain/application projects. Two changed service folders
select two lanes. Shared, certificate, unmapped or build dependency metadata
changes conservatively select all enabled services. The launcher logs changed
files and the resulting selection; no-change diffs create no build.

The factory executes from the existing mounted ConfigMap, not an inline Task
script. This preserves generated `$(params.services)` references until the actual
build starts and avoids the reported `Services differ from the prepared graph`
failure. Reapply Helm and start a fresh launcher after upgrading. Restarting the
failed prepared build retains its old graph and does not repair this issue.

Backend allows `acl-service`, `administration-service`, `audit-logging-service`,
`core-service`, `identity-service`, `language-service`, `document-service`,
`event-service`, `notification-service`, `request-service`, `stakeholder-service`,
`applicant-service`, `visitvisa-service`, `realtime-service`. Frontend allows
`admin-portal`, `applicant-portal`, `operational-portal`.

The allowlists are `selectedServices` in values.yaml. The backend catalog contains
17 services; add prepared services and reapply Helm to allow more than the current
14. Gateway, Payment and AuthServer are excluded by default; prepare their source
Dockerfiles and GitOps entries before enabling them. Empty backend selectedServices
enables all 17 known catalog entries. Backend and frontend currently omit unit
tests (`backendBuild.testsEnabled: false`, `frontendRelease.testsEnabled: false`).
Both scopes run:

**clone → build/push → ACS scan → policy gate → sign → final combined GitOps update**

To restore backend tests, set `backendBuild.testsEnabled: true`, reapply Helm,
and start a fresh entry run. Restored backend tests run on Hub and block builds
on failure (`backendBuild.allowTestFailure: false`). The chart default keeps
backend tests enabled for other installations.

To restore frontend tests, set `frontendRelease.testsEnabled: true` in the same
values file, reapply Helm, and start a fresh run. The existing `allowTestFailure: true`
then allows failed frontend tests to continue; set it to false when tests must
block the build. Existing prepared runs retain their original graph.

Build, scan, gate and sign failures block GitOps. Verification belongs to promotion. With automatic versioning, images use the
reserved service versions. With versioning disabled, automatic tags use the
first eight source-commit characters. `env` controls build arguments; it does not
select a different GitOps destination or versioning environment.

## GitOps, storage and alternate entry points

Both scopes update `RedHat_HelmCharts`, branch `dev`, in the file listed above.
The final updater consumes only selected build results and changes only those
application image tags. The matching YAML entries and Quay repositories must
exist. `git-credentials` needs source read and GitOps write access. Updates to
different files can coexist; a concurrent same-file update is rejected.
Argo CD must watch and sync these values to deploy them. This flow updates Git;
it does not publish an OCI Helm chart or directly invoke Argo CD.

The entry allocates no PVC. The build allocates one 3Gi PVC per selected service,
with `pipeline` and `service` labels. Two services request 6Gi; 14 backend plus
three frontends request 51Gi. Selected lanes run in parallel. Completed builds
retain PVCs until runs are pruned/deleted; no pruner is enabled here. Pruning the
short launcher must not delete the independent build run.

The direct `application-*-build-fanout` Pipelines remain valid for full configured
service runs with explicit workspace bindings from their `*-build-run-template`
ConfigMaps. For the simple console flow and any service subset, use the
`application-*-build` entries above. The earlier `dispatches.yaml` standalone
TaskRun examples are still supported but are not needed for the normal UI flow.

## Azure PR triggers

Helm installs routes for both scopes:

- `https://backend-pr-webhook-devops.apps.hub-visa-ocp.mofa.gov.sa/`
- `https://frontend-pr-webhook-devops.apps.hub-visa-ocp.mofa.gov.sa/`

PR created/updated events start **the same application-*-build entry Pipelines**,
with diff mode, source branch, source SHA and target SHA. Shared/unmapped changes
or insufficient merge-base history select all enabled services conservatively.
A no-change diff creates no build. Current restricted-network test authentication
remains disabled as requested. Azure hook registration/delivery still needs the
customer administrator and live verification.

Expected Azure values:

| Azure payload field | Trigger handling |
| --- | --- |
| `eventType` | Accepts `git.pullrequest.created` and `git.pullrequest.updated` |
| `resource.status` | Must be `active`; completed/abandoned PRs are not built |
| `resource.repository.remoteUrl` | Must exactly match the configured backend/frontend source URL |
| `resource.targetRefName` | Both scopes `refs/heads/test` |
| `resource.sourceRefName` | Passed as `source-revision`; resolver removes `refs/heads/` |
| `resource.lastMergeSourceCommit.commitId` | Full source SHA passed as `source-commit` |
| `resource.lastMergeTargetCommit.commitId` | Full target SHA passed as `target-commit` for Git diff |
| `resource.pullRequestId` | Used with both commit prefixes to name the launcher run |

Source/target SHAs must each be 40 lowercase hexadecimal characters. Fork PRs
are excluded. Service names come from the Git diff, not a service list in the
Azure payload. `env` stays `dev`; leave `image-tag` empty so versioning can allocate service tags. Both hooks use internally managed credentials, as console
starts do. These test hooks run before merge and can update GitOps after the
selected builds succeed; production approval/promotion is a separate decision.

For the first real test, create a source branch with a pushed change in a known
enabled service, then open a PR targeting the branch above. Use the matching
route and repository for each hook. In Azure Service Hooks history, inspect the
actual request payload and delivery result. Azure's Test button can send sample
values that do not match these filters. An HTTP 202 response alone does not prove
a PipelineRun was created; check listener logs and the generated runs:

```bash
oc -n devops logs deployment/el-backend-pr --all-containers=true --since=10m --tail=150
oc -n devops logs deployment/el-frontend-pr --all-containers=true --since=10m --tail=150
oc -n devops get pipelineruns -l customer.mofa.gov.sa/trigger=azure-pr \
  --sort-by=.metadata.creationTimestamp
```

Open the launcher's `build-pipeline-run` result to find the actual selected-lane
build graph. A diff selecting no enabled services creates no build run. Repeated
delivery for the same PR/source/target produces the same launcher name and can
return AlreadyExists; it does not intentionally create duplicate builds.

```bash
oc -n devops get pipelines application-backend-build application-frontend-build
oc -n devops get eventlisteners backend-pr frontend-pr
oc -n devops get route backend-pr-webhook frontend-pr-webhook
oc -n devops auth can-i create pipelineruns --as=system:serviceaccount:devops:pipeline
oc -n devops auth can-i get pipelines/application-backend-build-fanout --as=system:serviceaccount:devops:pipeline
```

Local validation covers Helm render/lint, default/manual/PR input wiring, no-input
workspace entry Pipelines, credential fallback, namespace RBAC, selected-only
1/2/14/17-backend and 1/2/3-frontend graphs, PVCs, GitOps results and launch retry/no-op
behavior. JavaScript tests use V8 with mocked filesystem/API access. No customer
build, registry write, console click-through or Argo deployment was executed here.

References: [Tekton PipelineRun specifications](https://tekton.dev/docs/pipelines/pipelineruns/),
[Red Hat console workflow](https://docs.redhat.com/en/documentation/red_hat_openshift_pipelines/1.22/html/creating_cicd_pipelines/working-with-pipelines-web-console).
The console reference is for 1.22; the customer reports Pipelines 1.23.2.

## Custom Keycloak image

The same Helm upgrade above now installs `application-keycloak-build` because
this folder's values enable `keycloakBuild.enabled`. Chart defaults leave it
disabled for other consumers. Upgrading installs resources only; it starts no build.

Flow: **clone → validate → build-image → scan-image → security-gate → push-image → sign-image**.
The pipeline remains independent of Application Foundation Helm packaging,
configuration deployment and GitOps updates.

- `build-image` reuses the proxy-free Buildah task and uploads to the same Quay
  repository with a unique `candidate-<PipelineRun UID>` tag.
- `scan-image` reuses RHACS scanning against the uploaded image digest.
- `security-gate` checks the configured RHACS build-time enforcement policies.
  A successful vulnerability scan alone is not a policy approval. The current
  customer values temporarily set `keycloakBuild.allowSecurityGateFailure: true`: the
  gate still runs, but `onError: continue` lets publication/signing proceed after
  a policy-check failure. This also ignores other failures of that gate Task.
  Failed checks remain visible in the TaskRun logs/status; overall PipelineRun
  success in this mode is not evidence of policy compliance.
- `push-image` uses the existing Skopeo image to copy the scanned digest to the
  requested final tag with digest preservation; it never rebuilds the image.
- `sign-image` reuses the RHTAS task to sign the published digest.

The candidate upload is necessary because RHACS scans images from registries:
[RHACS 4.11 image scanning](https://docs.redhat.com/en/documentation/red_hat_advanced_cluster_security_for_kubernetes/4.11/html/roxctl_cli/image-scanning-by-using-the-roxctl-cli-1).
Copying uses [Skopeo digest preservation](https://github.com/containers/skopeo/blob/main/docs/skopeo-copy.1.md).
No Keycloak task reads `pipeline-proxy`; existing frontend/backend behavior is
unchanged. Registry credentials must permit both candidate and final tags.

A scan failure always prevents final-tag publication and signing. A policy-gate
failure blocks them only when `keycloakBuild.allowSecurityGateFailure` is false
(the chart default); any previously existing final tag is unchanged in that case.
To restore enforcement, set this value to false in
`customer-transfer/application-build/values.yaml` and run the same Helm upgrade. A signing failure leaves a published
but unsigned image and a failed PipelineRun: do not release it. Candidate tags
are retained for troubleshooting, including failed candidates; agree an approved
Quay retention policy separately. Do not deploy `candidate-*` tags. This same
repository is not an access-isolated quarantine; consumers must use approved,
signed digests. `candidate-` is reserved and cannot be used as a manual final tag.

Before starting:

1. [Load and push the Keycloak base image](../../tools/image-copy/README.md#keycloak-266-base-image)
   to `devops/keycloak-rhel9:26.6` in internal Quay.
2. In Azure repo `integration-rhsso`, branch `keycloak-custom`, change the root
   Dockerfile's single base-image line and commit it:

   ```dockerfile
   FROM quay-registry-prod.apps.hub-visa-ocp.mofa.gov.sa/devops/keycloak-rhel9:26.6
   ```

3. Include these actual binary files (not Git LFS pointers) in the build context,
   and ensure `.dockerignore` does not exclude them:
   - `JDBC-driver/mssql-jdbc.jar`
   - `SPI-jar-files/applicant-portal-keycloak-extension.jar`
   - `SPI-jar-files/nafath-keycloak-extension.jar`
4. The application team must confirm provider/JDBC compatibility with Keycloak
   26.6 and supply any additional required provider libraries. No Maven, npm,
   NuGet, or external package downloads are performed by the reviewed Dockerfile.
5. Existing `git-credentials` must allow source checkout. `registry-auth` must
   allow base-image pulls and pushes to `devops/keycloak-custom`; the pipeline
   account must have the same Buildah permissions as existing image builds.
   Internal Git and Quay connectivity/CA trust and PVC capacity remain required.
6. `rhacs-auth` must contain `endpoint` and `token` for the existing scan/gate
   tasks. RHACS must be able to pull the private Keycloak repository through its
   Quay integration, have usable vulnerability data, and enforce the agreed
   build-time policies. Confirm installed RHACS/server compatibility with the
   existing roxctl 4.11.4 image. Scan failures stop publication; gate failures
   currently remain advisory under the temporary customer setting.
7. Existing RHTAS URLs, trust, token audience and pipeline service-account
   identity must be valid. Fulcio/Rekor/TUF and the internal client service must
   be reachable. Quay credentials must allow signature publication. Signing
   failures fail the pipeline; signing is not optional in this flow.

After applying the Helm upgrade, generate and start a run:

```bash
oc -n devops get configmap keycloak-build-run-template \
  -o jsonpath='{.data.pipelinerun\.yaml}' > /tmp/keycloak-build-run.yaml
# Optional: set image-tag; empty uses the first eight source commit characters.
oc create -f /tmp/keycloak-build-run.yaml
oc -n devops get pipelineruns --sort-by=.metadata.creationTimestamp
```

Alternatively, in **devops → Pipelines**, start `application-keycloak-build`,
optionally provide `image-tag`, bind `git-credentials` and `registry-auth` to the corresponding
Secrets and `source` to a new 3Gi PVC, and use service account `pipeline`.
Optional `source-commit` pins a particular commit; otherwise the branch is cloned.

The output is:

```text
quay-registry-prod.apps.hub-visa-ocp.mofa.gov.sa/devops/keycloak-custom:<image-tag>
```

Check that the PipelineRun condition is `Succeeded=True`, then inspect its
`source-commit`, `image-tag`, `candidate-image`, `image-url` and `image-digest` results.
The published `image-url` is a digest reference; successful publication alone
does not prove the later signing task succeeded.
An empty `image-tag` uses the first eight source commit characters. A manual tag
such as `26.6-custom-1` must contain no spaces and must be at most 128 characters.
Validation checks tag syntax, required nonempty files, and the expected base-image
reference; it does not prove JAR compatibility. Buildah runs `kc.sh build` via the
Dockerfile. A subsequent deployment test must verify startup, SQL Server access,
health probes and both custom authentication flows. Ensure the installed Keycloak
Operator supports the selected server version before deploying.

The source repository was reviewed from the supplied Dockerfile screenshot;
its Dockerfile is not modified by this Helm upgrade. Runtime build and deployment
validation must be performed on the customer cluster.

Manual UI/CLI starts remain available for testing. No Keycloak webhook is created
by this change. Production initiation must be connected to the agreed Azure
branch/PR workflow with authenticated requests and an approved source commit;
this implementation does not claim automated source-control triggering is enabled.

Local regression check (from the appdev repository root):

```bash
ruby tests/keycloak-build/validate.rb
```

## Application Foundation chart CI (manual test)

The same values file now enables `application-foundation-ci` in the existing
pipeline Helm release. First source: `RedHat_HelmCharts`, branch `dev`, directory
`app-chart/1.0.0`. This is a single selected-chart test of the foundation CI
workflow; it does not yet detect all modified charts or create PR webhooks.

Flow: **clone → validate-chart → package-chart → publish-chart**.

- Clone uses the existing Git image and credentials.
- Validation copies the selected chart into a separate workspace directory,
  sets the manually approved chart version in that copy, then runs `helm lint
  --strict` and `helm template`. Optional `values-file` is repository-relative
  and affects validation only. Rendered manifests are not printed to logs.
- Packaging produces the versioned `.tgz` from the validated workspace copy.
  `appVersion`, dependency versions, source directory and Git are unchanged.
- Publication uses `helm push` to internal Quay. The chart name is derived from
  `Chart.yaml`; the OCI tag is derived from its approved version. The push logs
  print the published chart reference, version and registry digest.

Prerequisites:

1. Mirror `docker.io/alpine/helm:3.19.0` to internal `devops/helm:3.19.0`, using
   [the image-transfer instructions](../../tools/image-copy/README.md#helm-chart-publishing-image).
   It is the only new task image. The Git image is already configured internally.
2. `git-credentials` must allow read access to the selected repository/branch.
   `registry-auth` must contain `config.json` or `.dockerconfigjson` with Quay
   write access to `devops/app-chart`. Create the Quay repository first if the
   account cannot create it. Keep internal CA trust configured; TLS verification
   remains enabled.
3. Chart dependencies must be vendored under `charts/`. The inspected reference
   has the local `access-control` dependency included. No `helm dependency update`,
   public downloads, proxy Secret, or runtime tool installation is used.
4. The `pipeline` service account must be able to run the existing Git image and
   new Helm image with a writable source PVC. Confirm the actual Azure source
   branch/path and dependency completeness when running on the customer cluster.

Apply the same Helm upgrade documented above. Then use the UI:

1. Select **devops → Pipelines → application-foundation-ci → Start**.
2. Keep `source-url` and `source-revision: dev` unless testing another branch.
3. Set `chart-path: app-chart/1.0.0`.
4. Set `chart-version: 1.0.1-test.1` for the first test; increment for later runs.
   This intentionally differs from source directory `1.0.0` to avoid overwriting
   the existing chart version. Do not reuse an already published version: Helm
   push can replace an existing tag if the registry allows it.
5. Leave `source-commit` and `values-file` empty unless pinning a commit or using
   an environment-specific validation values file.
6. Bind `git-credentials` and `registry-auth` to their matching Secrets. Bind
   `source` to a new **ReadWriteOnce, 1Gi VolumeClaimTemplate** and select service
   account **pipeline**. Start the run.

For a CLI start with the same defaults:

```bash
oc -n devops get configmap foundation-ci-run-template \
  -o jsonpath='{.data.pipelinerun\.yaml}' > /tmp/foundation-ci-run.yaml
# Edit chart-version before repeating a test.
oc create -f /tmp/foundation-ci-run.yaml
```

Expected first-test artifact:

```text
oci://quay-registry-prod.apps.hub-visa-ocp.mofa.gov.sa/devops/app-chart:1.0.1-test.1
```

Check **PipelineRun → Output** for `source-commit`, `chart-name`, `chart-version`,
`chart-reference` and `chart-digest`. From a trusted, authenticated Helm client,
verify it can be retrieved:

```bash
helm pull oci://quay-registry-prod.apps.hub-visa-ocp.mofa.gov.sa/devops/app-chart \
  --version 1.0.1-test.1 --destination /tmp
helm show chart /tmp/app-chart-1.0.1-test.1.tgz
```

This publishes a chart only. It does not update Argo CD, deploy workloads, build
Keycloak images or sign chart artifacts. Foundation Keycloak, 3scale and AMQ
configuration charts can be tested individually later using their actual
`chart-path` and approved version, once those inputs are ready. PR triggering
and multi-chart change detection remain deferred.

Validation references: [Helm 3 OCI registries](https://helm.sh/docs/v3/topics/registries/).
Local check: `ruby tests/foundation-ci/validate.rb` (set `HELM_TEST_BINARY` to a
Helm 3.19.0 binary to match the pipeline image). Registry publication in this
check is mocked; customer Quay publication and UI execution require a live run.

### Shared changes and active PR conflict checks

The selected-service dispatcher supports all affected services in one PR. Its
single combined GitOps update waits for every selected signing lane. Customer
allowlists remain 14 backend services and three frontend portals.

Shared paths are explicit in chart values:

- `backendBuild.dispatch.sharedPaths`: `shared`, `certificates`.
- `frontendRelease.dispatch.sharedPaths`: `libs`, `package.json`.

These cover the shared dependencies listed in the backend/frontend
`service-dev.yaml` reference files (frontend libraries are conservatively grouped
under `libs`). Any matching change selects all enabled services in that scope.
The existing conservative all-services fallback for unmapped/build files remains.
Paths use directory boundaries; this is a Helm-managed mapping, not a live read
of `service-dev.yaml`. Update the values if the application directory layout changes.

PR-created and PR-updated hooks still target active PRs against `test`; reviewer
approval/merge is not required by this mode. Both Azure service hook subscriptions
must be enabled by the Azure administrator. The webhook passes `pr-id`, source
SHA, and target SHA to the dispatcher. After source diff resolution, and before
launching any application build, it queries the configured repository's Azure
PR REST endpoint (API 6.0) using the existing Vault-synchronized Git credential.
Only an active, non-fork PR with matching source/target refs and SHAs and live
`mergeStatus=succeeded` can launch. Conflicts, policy rejection, stale events,
inactive PRs, HTTP/auth errors and unknown states fail closed. Pending evaluation
is polled seven times with ten-second intervals; pending timeout requires a fresh
launcher retry after Azure completes evaluation. The launcher fails with a clear
reason and creates no fanout on rejection; it does not report a successful build.
Manual `selection-mode=manual` builds do not call the PR API. Manual diff runs
must now provide the matching `pr-id`.

Pushing a conflict resolution normally changes the source SHA and emits an updated
PR event, creating a new launcher. Duplicate events for the same PR and source/
target SHA pair retain the existing deterministic launcher name. If no new event
arrives, rerun the launcher after verifying current PR state; no automatic polling
service or scheduler is installed. A successful check is a point-in-time check,
not a lock on further PR changes.

Customer validation after the normal Helm upgrade:

1. PR changing two backend services: both lanes and GitOps entries must be selected.
2. PR changing two frontend portals: both lanes and GitOps entries must be selected.
3. Backend `shared`/`certificates` changes: all 14 enabled lanes must be selected.
4. Frontend library changes: all three enabled portal lanes must be selected.
5. Conflicted PR: launcher fails with merge status; no build fanout is created.
6. Push conflict resolution: updated PR starts a fresh launcher and clean PR builds.
7. Duplicate/stale event: no duplicate launcher or stale build is accepted.
8. Confirm existing manual service selection and versioning still work.

Local regression coverage:

```bash
helm lint pipelines/chart -f customer-transfer/application-build/values.yaml
ruby tests/application-build/validate.rb
ruby tests/backend-build/dispatch-validate.rb
ruby tests/application-build/versioning-validate.rb
node tests/application-build/pr-selection.test.cjs
node tests/application-build/fanout.test.cjs
node tests/application-build/versioning.test.cjs
```

Azure merge status reference:
https://learn.microsoft.com/en-us/rest/api/azure/devops/git/pull-requests/get-pull-request?view=azure-devops-rest-6.0
