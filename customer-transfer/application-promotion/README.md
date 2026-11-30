# Production and manually selected DR promotion

Install through the existing Helm release and customer values:

```bash
git pull --ff-only origin develop
helm lint ./pipelines/chart -f customer-transfer/application-build/values.yaml
helm upgrade --install release-pipeline ./pipelines/chart -n devops \
  -f customer-transfer/application-build/values.yaml
```

This installs the pipelines, code and configured namespace-scoped Argo RBAC. It
does not start a promotion, create production workloads or create Argo roots.
Actual promotion starts from the OpenShift console after entering the inputs below.

## Destination files

All files remain in **RedHat_HelmCharts, branch dev, directory app-chart/**.

| Pipeline | Source | PROD destination | Manual DR destination |
| --- | --- | --- | --- |
| application-backend-promotion | backend.yaml | prod-backend.yaml | dr-backend.yaml |
| application-frontend-promotion | frontend.yaml | prod-frontend.yaml | dr-frontend.yaml |

Production is the default `target-environment`. DR is updated and synchronized
only by explicitly starting a promotion with `target-environment=dr`. A run never
updates both environments. Backend and frontend remain separate runs.
Customer target Application prefixes are `prod-` and `dr-`; preprod stays `pre-`.

## Temporary first-task preparation

`applicationPromotion.prepareEnvironmentFiles` is now disabled after the temporary
preparation succeeded. The Task is no longer installed or included in the normal
promotion graph. It is available only when explicitly re-enabled through Helm.
The first `prepare-environment-values` Task commits BOTH target files for its scope
before image verification/promotion. Backend prepares prod-backend.yaml and
dr-backend.yaml; run frontend promotion separately to prepare its two files.

- If absent, a target is copied from the captured preprod source values.
- Existing target files keep their own environment configuration.
- `pre-*` Application map keys and their `name` fields become `prod-*`/`dr-*`.
- Auto-sync is disabled in prepared target application definitions.
- Image tags, registry references, resource limits and chart versions are preserved.
- Explicit assumed environment mappings convert preprod namespaces/projects,
  inherited cluster destinations, route domains, environment Secret references,
  appsettings Secret names and config mount filenames. No global replacement is used.
- Existing custom environment values that do not match the preprod patterns are
  preserved rather than overwritten.
- Already prepared files create no new change; conflicting old/new keys fail.

This remains temporary Git-only preparation. The user authorized assumed PROD/DR
mappings in `applicationPromotion.environmentMappings`; these are not verified
cluster registrations, DNS records or existing Secrets. Names and references are
updated, but no Secret contents, Vault records, DB/SSO settings or DNS records are
created. The common `pullsecret` name is retained separately in each namespace.
It requires `sync-argocd=false` and refuses to run with Argo synchronization enabled.
Disable `prepareEnvironmentFiles` after reviewing the files and before enabling
Argo sync. After preparation, the normal promotion updates only the selected
environment's images; ongoing DR promotion remains manual. This first Task's Git
commit persists even if subsequent image verification/promotion fails.

## Assumed PROD and DR environment values

The four complete review files are in `customer-transfer/application-promotion/values/`.
They derive from the checked-in preprod references; their starter image tags must
not overwrite current live tags. The first pipeline Task applies the same mapping
to live files and preserves their current image references.

| Setting | PROD assumption | DR assumption |
| --- | --- | --- |
| Argo cluster alias | prod | dr |
| AppProject | production-core-apps | dr-core-apps |
| Namespaces | prod-backend / prod-frontend | dr-backend / dr-frontend |
| Route domain | apps.int.prod-visa-ocp.mofa.gov.sa | apps.int.dr-visa-ocp.mofa.gov.sa |
| Route hostname suffix | -prod | -dr |
| Environment Secret | <service>-prod-external | <service>-dr-external |
| Configuration Secret | <service>-prod-appsettings | <service>-dr-appsettings |
| Runtime environment | Production | Production |
| Configuration key/mount | appsettings.Production.json | appsettings.Production.json |

Backend Secrets must contain `appsettings.Production.json` and, where mounted,
`appsettings.json`. Setting both runtime variables to Production matches the
configuration mount and preserves standard production-mode behavior. Volume names
are changed consistently with volumeMount names. This assumes the installed app
chart's existing `env.plain` convention. Secret **data** must be environment-correct;
references alone do not provide credentials or database/auth endpoints.

Frontend image contents remain unchanged. The existing images were built with
`BUILD_ENVIRONMENT=dev`; verify compiled API/auth URLs or an established runtime
configuration mechanism before using them for real PROD/DR traffic. Values-file
renaming does not rewrite an Angular bundle.

## First run: create a missing file once

Supply the complete reviewed target Helm values YAML through the `initial-values`
pipeline input. It must contain `argocd-applications.applications` and every enabled
service for that scope, with the target prefix, destination namespace and
`autoSync: false`. Fill actual cluster destinations, AppProjects, routes, chart
versions, resources and Secret **references** for the selected environment. Do
not paste passwords, private keys or Secret data into pipeline parameters.

If the file is absent, the pipeline initializes it from these values, inserts the
selected verified preprod image references, and commits it after verification.
If it already exists, `initial-values` is ignored and only selected image fields
are updated. A missing target without initial values fails without a Git commit.
A PROD run creates only its scope's PROD file; the first explicitly started DR
run creates its DR file. The preprod source file is never changed.

Alternatively, supply the same reviewed YAML at Helm installation time:

```bash
helm upgrade --install release-pipeline ./pipelines/chart -n devops \
  -f customer-transfer/application-build/values.yaml \
  --set-file applicationPromotion.backend.initialValues.prod=/path/to/reviewed-prod-backend.yaml \
  --set-file applicationPromotion.frontend.initialValues.prod=/path/to/reviewed-prod-frontend.yaml \
  --set-file applicationPromotion.backend.initialValues.dr=/path/to/reviewed-dr-backend.yaml \
  --set-file applicationPromotion.frontend.initialValues.dr=/path/to/reviewed-dr-frontend.yaml
```

The four seed documents are configuration, not secrets, and are held in
Helm/ConfigMaps. Their contents are not deployment-ready merely because they can
be rendered: do not copy preprod namespaces, routes or appsettings into PROD.

## Temporary GitOps-only mode

Customer values currently set `applicationPromotion.argo.syncEnabled: false`.
New promotion runs therefore default `sync-argocd=false`: leave Argo namespace
and root inputs empty. The GitOps SHA may be left empty to snapshot branch HEAD at the read stage.
No Argo/Kubernetes API calls are made in this mode. Image lookup, signature
verification, target initialization and GitOps updates still run. Final status
is `gitops-updated`, not deployed or healthy. DR remains explicitly selected.

Existing missing-file requirements remain: supply reviewed `initial-values` if
there is no target file/Helm seed. Disabling Argo does not invent environment
configuration. To deploy through Argo, set `sync-argocd=true` on the run and supply
valid Argo inputs/RBAC, or restore `argo.syncEnabled: true` in Helm values.

## Filled Argo settings and one-time root wiring

Customer values now contain namespace `visa-argocd`, observed PROD root
`production-uvisa-root-application`, and assumed DR root
`dr-uvisa-root-application`. Runtime root/namespace overrides remain optional.
Helm grants named get/patch access to those two roots and the 34 enabled PROD/DR
backend/frontend child Applications; it does not grant namespace-wide admin.
Temporary file preparation is disabled. GitOps-only promotion remains the default;
set `sync-argocd=true` on a run only after the root wiring and environment checks.

The screenshot root reads repository `argocd`, branch/path `production`, not the
HelmCharts repository. Therefore changing permissions alone is insufficient.
Prepared complete root definitions are in:

- `argocd/production-root-app.yaml`: observed PROD root, with external values added.
- `argocd/dr-root-app.yaml`: equivalent DR pattern, assumed branch/path `dr`.

Commit the PROD definition to **argocd / production /
production/root-app/root-app.yaml**, and the DR definition to the equivalent
**argocd / dr / dr/root-app/root-app.yaml**. Preserve any additional live settings
not present in the supplied screenshot. These root definitions are separate from
the pipeline Helm release; installing that release does not modify live Argo roots.
Use your existing root bootstrap/reconciliation process to load the updated CRs.
A namespace administrator can validate schema first:

```bash
oc explain application.spec.sources --api-version=argoproj.io/v1alpha1
oc apply --dry-run=server -f customer-transfer/application-promotion/argocd/production-root-app.yaml
oc apply --dry-run=server -f customer-transfer/application-promotion/argocd/dr-root-app.yaml
```

The two-source layout preserves the existing argocd chart and its original values
files, adding `$promotion/app-chart/prod-backend.yaml` and
`$promotion/app-chart/prod-frontend.yaml` from RedHat_HelmCharts/dev. DR adds its own
two files. Neither repository is mirrored or relocated. Argo must have read
credentials for both repositories, and each root AppProject must allow both URLs
in `spec.sourceRepos` while retaining its other approved repositories.
Multi-source external Helm values require compatible installed Argo CD support;
validate the installed CRD/server before applying. This has not been tested on the
customer server. An unwired old root is rejected before promotion Git writes.

For sync, the root's chart revision is pinned to its already resolved Git SHA,
while the values source is pinned to the new HelmCharts commit. The pipeline
checks both completion revisions and synchronizes only selected Application
resources, without pruning. The children then use their own chart revisions.
The pipeline does not rewrite root specs or automatically enable auto-sync.

## Argo configuration and least-privilege access

The complete `applicationPromotion.argo.permissions` list is filled in customer
values. The following illustrates a subset; retain the complete list in the file:

```yaml
applicationPromotion:
  argo:
    permissions:
      - namespace: visa-argocd
        applications:
          - actual-prod-backend-root
          - prod-acl-service
          # Add every other permitted backend/portal and root.
          # Add DR roots/children in a separate namespace/Argo instance when names match.
```

Helm creates get/patch access only for those names and binds it to the pipeline
ServiceAccount. Empty permissions grant no new Argo access; external existing
RBAC may already provide it. The installer must be authorized to grant these
permissions in the listed namespace. Runtime inputs cannot grant themselves RBAC.

Each root must be Git-backed and load the selected target values file. The supplied
customer root definitions use the two-source layout described above. A direct
HelmCharts root remains supported for installations using that layout. Automatic
sync must be disabled on the root and selected children. Child Applications must
be in the configured Argo namespace. Plugin roots and multi-source children are
not supported. No Argo controller configuration is changed.

## Runtime inputs

| Input | Required value |
| --- | --- |
| target-environment | prod (default), or explicitly dr for manual DR |
| services | Allowed service CSV or all; begin with acl-service/admin-portal |
| gitops-commit | Optional full GitOps source SHA; empty captures branch HEAD once and pins that snapshot throughout the run |
| sync-argocd | false for temporary GitOps-only mode; true to synchronize and wait for health |
| argo-namespace | Required only with sync-argocd=true |
| argo-root-application | Required only with sync-argocd=true; existing root loading the target file |
| initial-values | Complete reviewed YAML, only required when the target is missing and no Helm seed is configured |

Use ServiceAccount `pipeline`; no workspace/PVC inputs are required. Git and
registry credentials are the existing Vault/ESO-synchronized Secrets. Starting
this run is an authorized deployment action, not a business approval workflow.
The included PipelineRun YAML files contain the observed PROD root and namespace.
GitOps-only mode remains the default. DR automatically selects its configured root
when argo-root-application is empty; do not pass the PROD root for a DR run.

## Execution

```text
validate-deployment
  -> read-release-manifest
  -> get-approved-artifacts
  -> verify-image
  -> update-gitops
  -> argocd-sync
```

Preflight validates inputs, root repository/branch/value-file mapping, isolation,
and get/patch permissions before any Git changes. The read step snapshots the
approved preprod GitOps values, not a V1.3 release manifest. Selected image tags
are resolved to digests and verified using RHTAS. A fresh checkout rejects
concurrent source/selected-target changes, rechecks tags, and updates the selected
file only. Unrelated environment changes do not block the selected environment.

Argo sync first synchronizes only selected child Application definitions from the
root at the resulting Git commit, then the
selected children at their own configured chart revisions. It checks child image
repositories/tags against promoted results. Sync requests use resourceVersion
checks, refuse active operations, and do not request pruning or force. Root synchronization wait is bounded to 15 minutes; selected-child wait to 30
minutes. The root must finish this Task's scoped operation at the pinned source revisions
before children start. Unrelated root resources may remain OutOfSync. Root health is not awaited first because an
app-of-apps health check can depend on its children. Selected children must finish
this Task's operation and be Synced and Healthy.
Argo sync failure fails the pipeline, but the Git commit remains: inspect before
retrying. There is no automatic rollback and no automatic DR deployment.

Promotion preserves RC image versions and contents; stable production release
metadata/tags and Foundation orchestration are separate work. Chart deployment
still uses image tags, so Quay tag immutability remains required.

## Verification

Confirm the selected file's Git diff and unchanged other-environment/source files.
Inspect `deployment-status=synced-healthy`, Argo operation logs, deployed image
identity and application connectivity. Application health is not a substitute for
functional testing by the application owner.

```bash
helm lint pipelines/chart -f customer-transfer/application-build/values.yaml
ruby tests/promotion/validate.rb
node tests/promotion/promotion.test.cjs
node tests/promotion/argocd.test.cjs
node tests/promotion/prepare-values.test.cjs
git diff --check
```

Tests cover isolated targets, first-run initialization/no overwrite, version
preservation, Git races, Argo mapping/RBAC failures, failed/time-out sync, correct
parent versus child revisions, and health gating. Local tests mock Argo and do not
prove customer API/Operator compatibility or a live deployment. Confirm the
installed Application CRD and Argo root structure before the first live run.
