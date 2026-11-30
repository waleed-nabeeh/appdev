Promotion accepts SHA, RC and custom tags, including `initial`, provided registry
tag syntax is valid. Naming alone is not evidence of build success or failure.
The registry digest resolution, signature verification and tag-movement checks
remain mandatory. A nonexistent or unsigned image still fails promotion.

Preparation is now **disabled** in customer values. After Helm upgrade, both
promotion pipelines start with `validate-deployment`; preparation Tasks and their
automatic initial-build step are absent. Preprod builds are started through the
normal backend/frontend build pipelines. Existing GitOps values are retained.
The opt-in procedure below is historical and is not active in the installation.

## Temporary preprod and PROD preparation

Customer `applicationPromotion.prepareApplicationValues: true` temporarily adds
`prepare-application-values` as the first Task in both promotion pipelines when
`target-environment=prod`. It requires `sync-argocd=false` and never changes DR.
It fills missing definitions for all enabled services (17 backend / 3 frontend),
repairs selected catalog image repository mappings and preserves existing tags,
resources, routes and environment-specific settings. Missing backend defaults
follow the established preprod pattern; authserver uses its reference Dockerfile's
port 80, payment port 8080. Required runtime Secrets/DNS are not created.

Preprod and PROD files must already exist. Preprod definitions are committed first,
then PROD in a separate Git commit. A later failure does not undo preparation.
Concurrent edits fail rather than overwrite. Re-running unchanged preparation is
a no-op. New image slots use `initial` until a real build succeeds; promotion
does not reject a tag based on its name: registry existence and signature checks
determine whether it is promotable. The temporary Task starts the existing
preprod build launcher for selected services still tagged `initial`, waits for
the actual fanout to succeed (not just launcher success), then allows promotion
to read the fresh values. Scan, gate, signing and signature verification remain
required. Existing digest pins need a successful build. The wait is bounded at
45 minutes; a timed-out or cancelled promotion does not cancel the independent
preprod build. Follow its logged run name and retry after it succeeds.

1. Upgrade Helm with the customer values.
2. Run backend promotion with `target-environment=prod`, `sync-argocd=false`.
   The first Task commits definitions and builds selected placeholder services
   through the existing build launcher. Do the same for frontend if needed.
3. Run the backend/frontend **preprod build** for newly initialized services.
   The successful build's updater writes its verified image and can fill missing
   entries from the controlled defaults. Failed builds cannot update values.
4. Review the actual preprod/PROD diffs and runtime Secret/route settings.
5. Set `applicationPromotion.prepareApplicationValues: false` in values and
   upgrade Helm again. The temporary Task disappears. Promote built services
   normally; enable Argo sync only after reviewing actual deployment mappings.

# Production and separate manual DR promotion

Use the customer values in `../application-build/values.yaml` with Helm release
`release-pipeline`, namespace `devops`. Backend/frontend promotions each expose
only `services`, `target-environment` (`prod` or `dr`) and `sync-argocd` (false by default).
`prod,dr` is rejected. No application rebuild occurs during promotion.

## Repository mapping

All promotion values now live in the actual `argocd` repository:

| Purpose | Branch | Backend file | Frontend file |
| --- | --- | --- | --- |
| Approved preprod image source | pre-production | pre-production/apps/backend.yaml | pre-production/apps/frontend.yaml |
| PROD target | production | production/apps/backend.yaml | production/apps/frontend.yaml |
| Manual DR target | dr | dr/apps/backend.yaml | dr/apps/frontend.yaml |

DR branch/path/root names follow the agreed analogous pattern and still need live
verification. Preprod Application keys are `pre-*`; PROD keys `prod-*`; DR keys `dr-*`.
Every enabled service needs its target Application definition before promotion.
No environment settings, Secret data, DNS, cluster registrations or namespaces
are created by the normal promotion. Only selected image repositories/tags change.

The read Task captures the preprod source SHA and selected target branch SHA
separately. Repositories can have independent branch histories. The update Task
rechecks the source file and target branch before publishing; stale source values
or concurrent target-file changes fail rather than overwrite another promotion.
Image digests are resolved, signatures verified and tag movement rechecked before
writing. RC tags are retained; promotion does not allocate release versions.

## Argo CD wiring

Configured namespace: `visa-argocd`. PROD root:
`production-uvisa-root-application`. DR root: `dr-uvisa-root-application`.
The pipeline uses its Kubernetes ServiceAccount (`devops/pipeline`), not an Argo
user token. Helm installs get/patch permissions for exactly the two roots and the
40 selected PROD/DR child Applications. Source repository access is separate from
these Kubernetes permissions; Argo must be able to read the argocd repository and
its AppProjects must permit the source and destination.

Root manifests in `argocd/` now use a single source in the actual argocd repository,
branch/path `production` or `dr`, with `apps/backend.yaml` and `apps/frontend.yaml`
loaded after the existing values. No RedHat_HelmCharts external-values source is
needed. Commit the reviewed root definition to its source repository before live
application. Check rendered Applications for duplicate definitions inherited from
`apps/core-apps.yaml`, and confirm the intended final values.

```bash
oc -n visa-argocd get application production-uvisa-root-application -o yaml \
  > /tmp/production-root-before-wiring.yaml
oc apply --dry-run=server -f customer-transfer/application-promotion/argocd/production-root-app.yaml
oc apply -f customer-transfer/application-promotion/argocd/production-root-app.yaml
```

With `sync-argocd=false`, neither preflight nor final Task calls the Argo/Kubernetes
API. With true, preflight checks get/patch permissions, configured root source and
selected children. It refuses automated sync and an active operation. After the
Git update, the root is synchronized at the target Git commit, restricted to the
selected child Application CRs. The children are checked for the promoted image,
then synchronized at their own chart revisions and waited for Synced/Healthy.
Sync/health failure fails the run but does not automatically revert the Git commit.
Restore the prior image values through a reviewed Git commit for rollback.

Start one service first, with `target-environment=prod`. DR remains a separate
manual run. Root/project names, application image configuration, destinations,
repository credentials and health are not verified by local tests.

## Installation and cleanup

```bash
git pull --ff-only origin develop
helm lint ./pipelines/chart -f customer-transfer/application-build/values.yaml
helm upgrade --install release-pipeline ./pipelines/chart -n devops \
  -f customer-transfer/application-build/values.yaml
```

Run the upgrade after active runs finish. Back up Helm values/manifests and record
the previous Helm revision before the switch. Helm removes disabled resources it
owns; separately installed legacy validation Pipelines need an ownership review.
The chart installs only the two build launchers, two fanouts, two promotions,
Keycloak and Foundation CI. Shared Tasks and the DMZ runner required by active
flows remain. No PipelineRun, PVC or Secret cleanup is performed by this upgrade.

Temporary environment preparation is disabled and is not supported across these
source/target branches. Provision reviewed PROD/DR files in Git, preserving their
actual environment settings; never seed production from an assumed destination.
Versioning writes to `uvisa-versioning/master/environments/preprod/` during builds;
this promotion still does not implement the R2 release-manifest orchestrator.

## Local validation

```bash
ruby tests/application-build/validate.rb
ruby tests/application-build/versioning-validate.rb
ruby tests/promotion/validate.rb
```

The tests cover rendered references, all 17 backend services, branch/repository
filters, selected-only graphs, shell syntax, real local Git source pinning,
independent source/target branch histories and stale-source/target rejection.
