# 3scale Foundation pipeline

For coordinated releases see the [workflow quick reference](../release/README.md#release-workflow-quick-reference). Normal preprod releases build 3scale after approval; [hotfix releases](../release/README.md#hotfix-release) use its already-published chart/configuration evidence. PROD promotion uses application-3scale-run automatically; no separate manual 3scale run is needed in the release cycle.

Use **application-3scale-run** for standalone validation/publication and scoped GitOps
updates. Its worker is **application-3scale-ci**. The approved preprod release also
starts this worker with the pinned source/artifact/configuration from its manifest;
see [the release process](../release/README.md). Standalone publication should use
reviewed source. Argo synchronization is currently disabled.

## Repositories and branches

| Purpose | Repository | Branch / directory |
| --- | --- | --- |
| Dev CI | unifiedVisa3scaleSource/dev → 3scale-gitops/dev | envs/dev |
| Test CI | unifiedVisa3scaleSource/dev → 3scale-gitops/test | envs/test |
| Preprod CI/release | unifiedVisa3scaleSource/dev → 3scale-gitops/preprod | envs/preprod |
| PROD promotion | Approved preprod chart → 3scale-gitops/prod | envs/prod |

The source branch is configured independently for each CI environment. Current dev,
test and preprod source mappings remain dev. Change these mappings in the existing
shared values file; a console source-revision is an optional confirmation and cannot
override the configured branch. Leave it empty for automatic selection.

```yaml
threeScaleCi:
  environments:
    dev: {sourceRevision: dev, branch: dev, valuesDirectory: envs/dev}
    test: {sourceRevision: dev, branch: test, valuesDirectory: envs/test}
    preprod: {sourceRevision: dev, branch: preprod, valuesDirectory: envs/preprod}
  promotionTargets:
    prod:
      reuseEnvironment: ""
      branch: prod
      valuesDirectory: envs/prod
      applicationFile: ""
```

Merge these fields into the existing values; preserve the Application names and other
settings. Apply the normal Helm upgrade after active runs finish. Use a fresh Prepare
when changing mappings so the approval captures the new target. Branches must already
exist; the pipeline never falls back to another branch or initializes a missing baseline.

The first resolve-environment task prints source repository/branch and GitOps
repository/branch/directory. It resolves the source branch before cloning and pins a
mapping hash for the remaining tasks. A changed mapping or conflicting source branch
fails. The selected environment also determines the source-owned build.py environment.
The source checkout URL is checked against the resolved repository before validation.

The direct CI worker application-3scale-ci rejects prod/dr. PROD uses the shared
application-3scale-run pipeline, started manually or by the approved
production release. It does not rebuild or publish a chart. DR is not enabled.

## Standalone PROD promotion

In devops, start **application-3scale-run** with service account pipeline:

```text
environment: prod
source-revision: empty
```

PROD promotion executes directly in **application-3scale-run**. Its pipeline-run result is the current run name.
Follow the run-3scale task to completion. No build PVC, backend or frontend
run is started. The worker independently resolves the chart from the current preprod GitOps commit
and its completed Foundation publication/configuration records. It verifies the exact
published chart digest and the configured PROD values. A product release manifest, RC
or Release repository API call is not required for this standalone path. New source
commits do not force a rebuild of the existing published artifact.
It commits the selected chart reference to `prod:envs/prod/chart-reference.yaml`,
then records a promoted result in versioning under
`releases/component-runs/3scale/prod/<run-UID>.yaml`.

Its results are status, source-release-version, chart-version, chart-digest,
gitops-commit and validation-record. A successful result confirms the PROD chart reference was written or already matches.
Argo deployment remains outside the pipeline. For manual runs, set environment and optionally source-revision. Leave the source
revision empty for PROD. Product release references are passed internally by the release
coordinator. Leave source-release-version, release-version and execution-id empty for manual runs.

The production release workflow starts **the same application-3scale-run pipeline**
alongside its selected backend/frontend promotion children. It supplies source RC,
approved production release version and owning execution UID automatically. The worker
revalidates the production approval and execution claim; the coordinator waits for
its success, verifies its exact component-run evidence and records promotionRun in
the combined execution. No additional manual 3scale run is needed for that flow.
The default path updates the chart-reference file without requiring an Argo Application.
An explicitly configured existing Application path instead receives the chart reference
update. Neither mode performs live Argo synchronization.

## PROD branch prerequisites

The production target uses 3scale-gitops/prod and envs/prod. Argo deployment is
managed externally; applicationFile is empty, so no Application definition or Argo
access is required by Prepare or promotion. Commit these reviewed files before PROD Prepare:

- envs/prod/values.yaml
- envs/prod/openapi.yaml
- envs/prod/vault-inventory.yaml, when generated by the source build

PROD values/OpenAPI files allow up to 16 MiB each. Release manifests and Application
definitions retain their 1 MiB limit. Missing files and size violations have separate errors.

For the first production baseline, use the approved source revision containing
values/overlays/prod. Run the source-owned tests and generate the production files
with the existing tools image/toolchain:

```bash
python3 values/tests/run_tests.py
bash charts/threescale-crs/tests/run.sh
python3 values/tools/build.py prod --out /tmp/3scale-prod-output
```

This generates and validates environment configuration; it does not package/push a
chart. Place its values.yaml, openapi.yaml and vault-inventory.yaml into envs/prod
in the PROD GitOps branch through the normal review process. Do not copy preprod
values as production configuration. Later values changes use the existing production
baseline and the source-owned baseline/deletion gates.

PROD Prepare captures the configuration branch commit, production values hashes and
existing chart-reference hash when present. The shared promotion worker verifies the
exact chart digest and refuses concurrent PROD edits. It creates or updates only
`envs/prod/chart-reference.yaml` on branch prod, commits and pushes that change,
and records its resulting GitOps SHA and artifact identity in versioning. Values,
OpenAPI and Vault inventory files are preserved. No chart is rebuilt or republished.

The generated deployment reference has this schema:

```yaml
schemaVersion: 1
chart: threescale-crs
registry: oci://quay-registry-prod.apps.hub-visa-ocp.mofa.gov.sa/devops
version: <selected preprod chart version>
digest: sha256:<verified chart digest>
valuesFiles:
  - envs/prod/values.yaml
  - envs/prod/openapi.yaml
```

This is the PROD chart-selection file for the external deployment process. That
process must consume its chart/version/digest and the PROD values from the recorded
GitOps commit. Argo CD does not automatically consume this data file or synchronize
as a result of this pipeline. The worker reports `promoted`; deployment health is
not asserted. The immutable audit record remains in versioning, separate from this
GitOps desired-state reference.

The first promotion creates the reference file; it does not require a pre-existing
Argo Application definition. An identical reference is reused without a duplicate
Git commit. Standalone retries keep their original source/target selection in an
immutable component plan; an interrupted push can be recovered by the same run.
Concurrent target edits and push races are rejected without force-push or overwrite.

If Git-managed chart Application updates are required later, explicitly configure
applicationFile to an existing reviewed PROD Application YAML path. That mode captures
the Application hash, validates chart/values sources and disabled automatic sync,
and updates only its chart reference. It preserves project, destination and values;
live Argo synchronization remains outside the pipeline.

## Flow

1. Resolve the environment mapping, then clone its configured source revision/commit using the existing clone Task.
2. Clone the selected GitOps branch. Render its current baseline, using either the
   legacy Git chart or the previously recorded OCI chart and verified digest.
3. Run `python3 values/tests/run_tests.py` and `bash charts/threescale-crs/tests/run.sh`.
4. Run `python3 values/tools/build.py <env> --baseline <baseline> --out <workspace>`.
   Keep the runbook's layout, secret, placeholder, schema, environment-leak,
   deletion and rename gates. No bypass flags are supplied.
5. In publish mode, package the source chart's approved `Chart.yaml` version and push
   it to Quay. An existing version must contain identical chart files to be reused.
   Configure registry tag immutability to prevent competing publishers overwriting a version.
6. Record the chart in `uvisa-versioning`, then commit `values.yaml`, `openapi.yaml`
   and `vault-inventory.yaml` under the selected values directory. Import and remove
   the legacy `release.yaml` when present; record the resulting GitOps commit centrally. With `threeScaleCi.argocd.enabled: false`
   (the configured default), Application YAML is not read or changed,
   no Application mapping is required, and no Argo API calls are performed.
7. When Argo integration is explicitly enabled later, validate the configured
   existing Application before any publication and update its OCI chart/external
   Git values references. Unexpected chart paths or values files are rejected.
   Optionally request Argo sync and wait for the exact chart/Git revisions to be
   Synced/Healthy. The existing Application must first be reconciled from its Git
   definition by its managing root/process. The pipeline only patches its sync
   operation; it does not patch its spec or create Applications.

The pipeline reuses the logic of `bootstrap/publish.sh`, but does not execute that
script: it always clones `main` and publishes a shared chart directory, whereas this
flow requires environment branches and versioned OCI publication. Generated values
are not bundled into the chart. Values-only changes reuse an identical chart version.
No Vault initialization, namespace/tenant bootstrap or direct CR deployment is run.
Git trusts only this run's source/GitOps checkout paths across Task UIDs, not every
directory. Failed Git operations report the subcommand and a credential-safe error
category instead of raw output that might contain a PAT.
Git authentication follows the application build pipelines: copy the existing Git
Secret files into the private Task HOME, restrict their permissions, and enable
the global `store` credential helper. Existing `.gitconfig` settings are retained.
The 3scale GitOps clone/fetch/push reads the matching credential through Git and
sends an explicit Basic Authorization header, as documented for Azure DevOps PATs.
The header is scoped to the exact HTTPS repository and passed only through the
Git subprocess environment; it is never saved in Git, arguments, state or logs.
This avoids relying on automatic selection among the server's authentication schemes.
The `validate-source` Task currently enables credential-safe Git diagnostics before
the baseline clone. Logs between `3scale Git diagnostics v1` and `End 3scale Git
diagnostics` show file availability, helper configuration flags, credential-field
presence, and read-only source/GitOps access results with HTTP status codes and
authentication scheme names. An additional `explicit-basic` probe reports whether
the same credential works with the explicit PAT header. Raw credentials, URLs,
headers and server messages are never printed. Each probe uses a disposable HOME
copy so rejected credentials
cannot remove the actual Task's credential-store entries. Commands time out after
25 seconds each. These extra reads do not enable publication or deployment.
The chart itself can create Tenant CRs: review adoption of existing 3scale tenants
before the first sync. `Synced/Healthy` is not a substitute for functional API testing.

## Tools and prerequisites

- Existing OpenShift Pipelines installation and `pipeline` service account.
- Existing Vault/ESO-managed `git-credentials` and `registry-auth` Secrets.
  Git needs source read and selected GitOps branch write access. Quay needs chart pull/push.
- A prebuilt image containing Bash, Git, Python >=3.9 with PyYAML, Helm 3,
  Kustomize 5 and `oc` matching the supported cluster client version. The runbook
  tested Helm 3.18.6 and Kustomize 5.8.3. Build and maintain this image in the separate
  `3scale-pipeline-tools` project; image build files are not part of this chart package.
  Supply an approved CLI/base image and mirror dependencies for restricted networks.
  No package installation, sudo or public downloads occur inside Tasks.
- `config/application-build/values.yaml` references the separately published internal tools
  image `3scale-pipeline-tools:1.0.0`; prefer pinning its registry digest once recorded.
  The base chart leaves the image empty: the existing Helm image alone cannot execute the Python checks.
- Replace source `CHANGE-ME` and unconfirmed endpoints; fix test hosts still targeting dev.
- The real Operator must watch the destination namespace; confirm its CRDs match
  the source chart's 3scale 2.16 schemas. Existing Vault entries/store, health checks,
  Keycloak clients/audience and Argo repository access must be ready.
- For later Argo integration, Argo must support OCI Helm charts and Git-hosted external values. Verify the
  installed OpenShift GitOps version before enabling the OCI Application transition.
- When `threeScaleCi.argocd.enabled` is true, configure `applicationFile` per environment: an existing single-document Argo
  Application YAML inside that GitOps branch. No guessed path or Application seed
  is generated. It must track the selected branch. Use manual synchronization for release-controlled deployments.
- The parent/root or agreed GitOps process must actually load that Application file.
  Merely committing an Application to Git does not apply its spec to the cluster.
  Set its real name/Argo namespace in values; defaults are configurable mappings.

## Install and validate

Set the tools image in `config/application-build/values.yaml`. This shared file explicitly
disables Argo integration and its RBAC, and selects GitOps branch `preprod`.
Publishing in this configuration does not require an Application file.
Keep the same Helm release/namespace:

```bash
helm lint ./pipelines/chart -f config/application-build/values.yaml \
  --set releaseLifecycle.triggers.credentials.create=false
helm upgrade --install release-pipeline ./pipelines/chart -n devops \
  -f config/application-build/values.yaml
```

For easier manual runs, open **Pipelines → application-3scale-run → Start** in
namespace `devops`. Select service account `pipeline` (or the configured chart
service account), and use these inputs:

```text
environment: preprod
source-revision: ""
```

No workspace selection is needed. The launcher binds the existing Git/registry
Secrets, requests a fresh PVC using `threeScaleCi.workspaceSize` (default 3Gi),
and starts `application-3scale-ci` with a one-hour timeout. It always runs the
full flow: clone source once, run both test suites and the environment build,
package/push or reuse the chart, then commit the selected environment files in
the same run. The optional source-revision must match its environment mapping. The launcher has no mode or source-commit input; the run resolves the
selected branch, records its SHA automatically, and uses that checkout throughout.
A separate validation run and manual SHA copying are not required. The launcher always sets
`first-deployment=false` and `sync-argocd=false`.
For dev/test/preprod, follow the child name in the launcher's `pipeline-run` result/logs; launcher success
only confirms creation, not successful validation/publication. The child runs independently
and is not cancelled by stopping the completed launcher. Existing PVC retention
behavior is unchanged. For a YAML-based standalone run, use `oc -n devops create -f config/3scale/pipelinerun.yaml`
instead of starting the launcher.

The example runs the full **preprod** publication flow against `preprod`.
Validation failures block publication and GitOps updates. The underlying
`application-3scale-ci` retains a read-only mode for direct diagnostic runs;
it is not exposed by the launcher. Generated output remains in the run workspace PVC.
Set `first-deployment: "true"` only after reviewing a genuinely absent environment;
it never ignores an incomplete existing baseline. Empty or nonexistent branches fail.

After the run, inspect the `preprod` Git diff and OCI reference/digest.
Changes are scoped to generated environment files and their catalog metadata migration while Argo integration is disabled.
The existing Application files and legacy Git chart remain unchanged. Success
means chart publication and Git update, not deployment. A no-change rerun reuses
the chart and Git commit. Existing Argo automated sync policies are not changed by
this setting; the deployment owner controls reconciliation for the target branch.

For later pipeline-driven sync, explicitly enable `threeScaleCi.argocd.enabled`,
configure the existing Application file, and set `threeScaleCi.argocdRbac.enabled: true` and its actual
namespace (must match the configured Applications). Helm installs only get/patch
permissions on the named 3scale Applications; Kubernetes RBAC cannot limit patch to
the operation field. Use an authorized Helm installer for the cross-namespace Role.
The launcher continues to request no sync; an explicitly reviewed direct run is
required for synchronization. A sync request is rejected while integration is disabled.

If publication races with another Git update, the run fails without force pushing;
rerun all baseline gates. A chart may remain in Quay if the later Git update fails.
Never delete/reuse a published version to hide a configuration mismatch.

## Validation and rollback

```bash
ruby tests/3scale/validate.rb
python3 tests/3scale/test_flow.py
oc -n devops get pipelineruns
oc -n visa-argocd get applications.argoproj.io
```

For pipeline rollback, use the previous Helm release revision. For deployment
rollback, review/revert the selected GitOps commit and reconcile through Argo.
Reverting Git cannot restore externally deleted 3scale objects, tenants or keys;
keep the runbook's deletion protections and operational recovery procedures.

### R2 central Foundation catalog

With `foundationVersioning.enabled` in the existing application-build values,
`record-chart` imports the previous valid `release.yaml` and records the published
artifact in `uvisa-versioning/master` before GitOps changes. `update-gitops` then removes
the migrated metadata file; `record-configuration` stores the resulting desired-state
snapshot against its GitOps commit. The baseline is subsequently read from versioning.
Writing `release.yaml` applies only when central recording is disabled. Keep recording enabled after migration.

Run `application-3scale-run` with environment `preprod` and source revision `dev` as
before; GitOps target remains `preprod`. No approved SHA or extra run is required.
Argo remains disabled. Follow the child run through `record-configuration`; launcher
success only means creation. Recovery and repository permissions are documented in
[Foundation records](../application-build/README-versioning.md#r2-foundation-records-10-december-2026).

### 3scale in an approved preprod release

Prepare captures the current source commit, source Chart.yaml version and current
preprod GitOps baseline. The approval manifest marks this entry with
`buildAfterApproval: true`; chart digest and generated configuration hashes are
execution outputs, recorded in the completed release evidence. No standalone
3scale run is required first. After PR approval/merge, the release starts 3scale CI
with the pinned source and baseline, runs the existing validation/build scripts,
publishes or safely reuses the chart, and updates GitOps. A changed baseline or
a reused chart version containing different chart files stops execution. Increment
Chart.yaml version when chart content changes. Existing artifact-pinned approved
plans retain their original exact-digest replay checks. PROD continues promoting
the digest from the completed preprod execution without rebuilding.
