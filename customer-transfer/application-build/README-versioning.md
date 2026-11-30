# Release 1 application versioning

Scope: V1.0 application CI/CD plus the user-approved frontend/backend versioning
addition. This does not implement V1.3 release-input manifests, approval PRs,
release-branch creation, Foundation orchestration or automatic Prod/DR release
tagging. Existing source repositories and reference snapshots are not modified.

## Customer configuration

Use the same `values.yaml` and Helm release as application builds. It enables:

```yaml
versioning:
  enabled: true
  repository: https://azuredevops.mofa.gov.sa/MOFA/UnifiedVisaPlatform/_git/uvisa-versioning
  revision: master
  directory: environments/preprod
  environment: preprod
  initialVersion: 1.0.0
  createTags: true
  bump: AUTO
  apiVersion: "6.0"
```

Version records are written to `uvisa-versioning/master`, beneath
`environments/preprod/`. Its existing sibling environment/product/snapshot records
are preserved. The new nested structure includes `state.yaml`, `environments/`,
`product/`, `runs/` and `releaseNotes/`, using the existing pipeline schema.

For a service without a counter, the configured baseline reads its existing
`pre-*` image in `argocd/pre-production/pre-production/apps/{backend,frontend}.yaml`.
A valid RC tag is used as a floor, so `1.4.0-rc.9` reserves at least `1.4.0-rc.10`.
No historical source commit or successful build is invented. Legacy SHA tags use
initial seed `1.0.0-rc.1`; existing reservation counters take precedence. This floor
covers deployed RC tags, not all unpublished historical registry tags. Ensure those
do not occupy the next version before the migration build. Concurrent reservations
still use compare-and-swap updates on master. Existing new-format state is reused.
Missing or mismatched Application entries fail before building.

Sources are `UnifiedVisaPlatform.Backend` and `UnifiedVisaPlatform.Frontend`, branch
`preprod`. GitOps builds write only `argocd/pre-production` values. Build argument
`env=dev` remains unchanged. Version lineage remains preprod/rc; product snapshots
start independently from `initialVersion`. A successful build records source URL,
source SHA, image versions/digests and GitOps commit. Older RedHat_HelmCharts/ocp
records are not modified or silently imported across repository histories.

Leave the UI `image-tag` parameter empty. Manual tags and alternate source URLs
are rejected while automatic versioning is enabled. Other chart installations
default to versioning disabled and retain their previous SHA/manual tag behavior.

## Existing access and prerequisites

- Both customer source repositories use `test` for manual builds and PR targets.
  Before using this configuration, create the frontend `test` branch from the
  intended `pre-prod` baseline in Azure Repos. Update any Azure frontend service
  hook target-branch filter from `pre-prod` to `test`; Helm changes the Tekton
  listener filter, not Azure service hook registration. Current hooks still run
  on active PR created/updated events, not post-merge events.
- `RedHat_HelmCharts/ocp` must already exist. The pipeline does not create or
  reset this branch, alter branch policies or bypass approvals.
- Existing `git-credentials`, key `.git-credentials`, is reused. Its Azure PAT
  needs Code Read/Write and permission to contribute to `ocp`, plus **Create tag**
  for metadata tags. Working GitOps writes to `dev` do not prove `ocp` permission.
- Source history needs read access. No write access to backend/frontend source
  branches is introduced. Source Git tags and binary/package.json version
  injection are not performed by this metadata/image-version implementation.
- The existing mirrored Node.js 24 image is used with system CA trust. The Hub
  Node Task must reach internal Azure HTTPS directly and trust its certificate.
  No insecure TLS flags, public tooling downloads or new container images are
  added. API version 6.0 endpoints are used; customer server compatibility and
  branch policy enforcement still require a live test.
- Keep the existing image-signing/gate and GitOps requirements. Configure Quay
  tag immutability through approved registry policy; the pipeline does not change
  registry policy. Do not overwrite previously signed version tags manually.

## Task graph and version rules

```text
dispatch-service-selection
  -> reserve-versions
  -> selected clone/[test]/build/scan/gate/sign lanes
  -> update-gitops
  -> record-versions
```

The first Task remains the existing source resolver. `reserve-versions` captures
one version per selected service before builds begin, using the PipelineRun UID.
It writes the reservation to Git atomically with counters, guarded by the old
branch commit ID. If another run moves the branch, the transaction is recalculated
against the new state. Bounded retries never force-push or reuse an uncommitted
allocation. Retrying the same reservation preserves its versions. Failed batches
leave reservations rather than reusing their tags; gaps are expected.

After the first successful version, AUTO examines commits since each service's
last successful source SHA. Azure commit changes are matched against catalog
service paths. Shared/unmapped changes conservatively affect selected services.
The highest Conventional Commit bump wins, including Azure squash-merge prefixes:

| Change | Bump |
| --- | --- |
| Breaking `!` or `BREAKING CHANGE` footer | MAJOR |
| `feat` | MINOR |
| `fix`, `hotfix`, `perf`, `revert` | PATCH |
| Maintenance, unrecognized or unchanged source | BUILD |

As in the legacy scripts, BUILD increments N; PATCH/MINOR/MAJOR reset the suffix
to `.0`. Examples: `1.0.0-rc.1` -> `1.0.0-rc.2` for a rebuild, or
`1.0.1-rc.0` for a fix. `versioning.bump` can explicitly select BUILD, PATCH,
MINOR or MAJOR after review; explicit mode does not query commit history.

The product snapshot combines the last successful backend and frontend service
records. Its version advances once per successful scope batch, using that batch's
highest bump. Service versions and the product version are separate identities;
a subset build does not renumber unchanged services. PI/sprint information from
the older `release.pi.sprint` implementation is not used to replace the approved
semantic version format.

## First-run setup and maintained records

The first reservation creates missing files without installing any applications:

```text
versioning/
  state.yaml
  environments/
    dev/environment.yaml
    test/environment.yaml
    preprod/environment.yaml
    preprod/acl-service.yaml          # only after successful GitOps update
    preprod/admin-portal.yaml         # only after successful GitOps update
  product/dev.yaml                    # initialized, no release fabricated
  product/test.yaml
  product/preprod.yaml
  runs/preprod/<scope>-<run-uid>.yaml
  releaseNotes/preprod/<scope>-<run-uid>.md
```

Canonical service IDs match the current catalogs and pipeline inputs. Each file
records scope/owner repository, version, source SHA, tag, exact digest, run identity
and GitOps commit. No previous registry/domain references are copied from the
historical repository. Missing unbuilt services are not presented as deployed.

`record-versions` runs only after every selected lane signs successfully and
GitOps commits. It validates that all image tags/digests match the reservation,
updates only selected service records, preserves the other scope, writes a full
product snapshot, and creates release notes. It creates an immutable metadata
Git tag `<environment>/<productVersion>` on RedHat_HelmCharts, pointing at that
record's completion commit. It does not retag application images during promotion.
Existing metadata tags are never moved.

Status is **gitops-updated**, not deployed/approved: Argo CD health and application
validation are separate checks. Disabled unit tests are not recorded as passed.
Raw RHACS vulnerability counts are not fabricated when unavailable as Task results.

The GitOps file and versioning metadata live on different branches, so those
updates are not one transaction. A metadata or tag failure after a GitOps push
fails the run and is visible in `record-versions`; it does not automatically roll
back application values. Finalization retries are idempotent, and reservations
retain the exact artifacts for reconciliation. Investigate that failure before
rebuilding. Older semantic versions cannot overwrite newer ones in the GitOps
updater, and stale metadata finalization is rejected.

## Install and first customer tests

From the updated appdev checkout:

```bash
git pull --ff-only origin develop
helm lint ./pipelines/chart -f customer-transfer/application-build/values.yaml
helm upgrade --install release-pipeline ./pipelines/chart -n devops \
  -f customer-transfer/application-build/values.yaml
oc -n devops get tasks backend-version-reserve backend-version-complete \
  frontend-version-reserve frontend-version-complete
```

1. Start `application-backend-build` with `services=acl-service`; leave image-tag
   empty. Check the actual `backend-build-fanout-...` run, not only the launcher.
2. Confirm reservation, image tag `1.0.0-rc.1` for a new ACL lineage, normal scan/
   gate/sign stages, and only `pre-acl-service` changed in the GitOps file on dev.
3. Check `uvisa-versioning/master` for initialized environments, ACL record, product snapshot, notes
   and metadata Git tag. The recorded digest must match the build result.
4. Start `application-frontend-build` with `services=admin-portal`; confirm its
   first tag is `1.0.0-rc.1` and the product snapshot still includes the ACL record.
5. Rebuild the same source: a new run reserves the next BUILD version. A task
   retry within the same run must retain its existing reservation.
6. Try two selected services, then the full configured 14 backend and 3 frontend
   sets. Confirm only selected image fields change. Verify disk capacity on the
   DMZ VM before a full run; versioning does not solve VM storage exhaustion.

Inspect PipelineRun results without yq:

```bash
oc -n devops get pipelineruns --sort-by=.metadata.creationTimestamp
oc -n devops get pipelinerun <actual-build-run> \
  -o jsonpath='{range .status.results[*]}{.name}={.value}{"\n"}{end}'
```

Do not add the old `image-tag` override when retrying versioned builds. A policy
or credential error stops reservation before application builds. Product version
is returned only after successful finalization. Source/digest results remain.

## Local checks and rollback

```bash
ruby tests/application-build/versioning-validate.rb
node tests/application-build/versioning.test.cjs
ruby tests/application-build/validate.rb
helm lint pipelines/chart -f customer-transfer/application-build/values.yaml
git diff --check
```

The versioning tests use mocked Azure responses/state transactions and real Helm
rendered graphs; they do not contact the customer Git, Quay, RHTAS or cluster.
Existing GitOps/promotion tests separately exercise real local Git push races.

Rollback: set `versioning.enabled: false` in the customer values and upgrade Helm
before launching fresh runs. Existing prepared runs retain their graphs and must
finish or be deliberately cancelled. Do not delete version records, rewind the
ocp branch, move release tags, or reset counters to roll back. Changing the
versioning environment/seed does not move or roll back a deployed application.

References: [Azure atomic branch updates](https://learn.microsoft.com/en-us/rest/api/azure/devops/git/pushes/create?view=azure-devops-rest-6.0),
[Tekton Task results](https://tekton.dev/docs/pipelines/tasks/).

## Production versioning boundary

The existing scope-specific production/DR promotion pipelines consume approved
preprod image versions unchanged. For example, `1.0.0-rc.3` remains
`1.0.0-rc.3` in the selected PROD or DR GitOps file; each service retains its own version.
Promotion does not rebuild, reserve another version, strip the RC suffix, or
retag images. Do not change `versioning.environment` to `prod`: the build
versioning engine supports dev/test/preprod only.

Production release records, stable-version metadata tags such as `prod/1.0.0`,
and production release notes are not generated by the current promotion flow.
If required, those need an explicit promotion-finalization implementation using
the approved source versions and verified digests, separate from build counters.
A stable release label must not be fabricated by removing an RC suffix from an
image reference: that would reference a tag the current pipeline never created.

The promotion tests cover RC versions for one, two and all 14 backend/three
frontend selections, distinct service versions, isolated destinations, unselected
image preservation, Task-result round trips, and retry stability. These are local
tests, not live signature verification or production deployment evidence.
