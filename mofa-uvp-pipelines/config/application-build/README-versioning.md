# Application release versioning

Frontend and backend builds reserve service-specific image versions and publish
version records after successful GitOps updates. Production/DR promotion reuses
those images; it does not allocate new build versions or rebuild applications.

## Configuration

The active settings in config/application-build/values.yaml are:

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

Sources are UnifiedVisaPlatform.Backend and UnifiedVisaPlatform.Frontend, branch
preprod. Successful builds update argocd/pre-production values and then complete
the version record. Leave the image-tag input empty when versioning is enabled.
The configured source URL must match the selected source repository.

The master branch must exist and allow the service account to read, contribute
and create tags. Its existing version directories outside the configured path are
preserved. The Git Secret is synchronized through Vault/ESO; credentials are not
stored in version records or chart values.

## Version selection

The environment determines the suffix: dev uses alpha, test beta and preprod rc.
The configured build argument env=dev is separate from this version lineage.

For every new reservation, the enabled baseline reads the selected service's current pre-* image from
argocd/pre-production, using pre-production/apps/backend.yaml or frontend.yaml.
The desired GitOps RC tag establishes a minimum: 1.4.0-rc.9 reserves at least 1.4.0-rc.10.
An existing higher counter remains the floor; a lagging counter is raised before
reserving. For example, counter 1.0.0-rc.1 with GitOps 1.0.0-rc.3 reserves at least
1.0.0-rc.4. Retrying the same run retains its original immutable reservation.
Other valid image tags use the configured semantic seed. A missing Application,
invalid image configuration or mismatched repository fails without creating an
application definition. Confirm registry tags do not conflict with the next version.

Existing counters and successful records take precedence over the seed. AUTO uses
relevant conventional commits since the successful source baseline:

| Commit/change | Bump |
| --- | --- |
| Breaking change or conventional commit with ! | MAJOR |
| feat | MINOR |
| fix, hotfix, perf, revert | PATCH |
| Other changes | BUILD |

BUILD increments the suffix counter. PATCH/MINOR/MAJOR increments the respective
semantic component and starts its suffix counter at zero. A new service without
an RC baseline starts at 1.0.0-rc.1. Reservations remain monotonic even when earlier
runs fail; gaps are expected and versions are not reclaimed. Explicit BUILD, PATCH,
MINOR or MAJOR can be configured instead of AUTO when required by release policy.

## Build stages and records

The fanout reserves versions before selected build lanes start. Each lane uses its
reserved tag through build, scan, policy gate and signing. Only a successful batch
can update GitOps and complete version metadata. Concurrent reservations use a
compare-and-swap update against the versioning branch head.

The configured directory contains:

```text
environments/preprod/
  state.yaml
  environments/
    preprod/environment.yaml
    preprod/<service>.yaml
    dev/environment.yaml
    test/environment.yaml
  product/<environment>.yaml
  runs/preprod/<scope>-<run-id>.yaml
  releaseNotes/preprod/<scope>-<run-id>.md
```

Service completion records include source repository/SHA, image tag/digest,
PipelineRun, GitOps commit and timestamps. Product snapshots combine the latest
successful service records. Metadata tags use <environment>/<product-version>.
A gitops-updated record means the values were written; it does not establish
Argo synchronization or application health.

GitOps and metadata writes span separate repositories and are not one transaction.
If record-versions fails after update-gitops succeeded, inspect the recorded run
before rebuilding. Finalization retries are idempotent. Existing newer versions
and conflicting reservations are rejected rather than overwritten.

## Verification and operation

From the repository root:

```bash
helm lint ./pipelines/chart -f config/application-build/values.yaml \
  --set releaseLifecycle.triggers.credentials.create=false
oc -n devops get tasks backend-version-reserve backend-version-complete \
  frontend-version-reserve frontend-version-complete
```

Run one backend and one frontend service first, leaving image-tag empty. Follow
reserve-versions, the selected lanes, update-gitops and record-versions. Verify
reserved versions match the published images, service records, product snapshot
and application values. Repeat with multiple selected services and concurrent runs.

Maintain an archive/retention procedure: state documents have a 1 MiB write limit.
Failed reservations require operational reconciliation; do not reset counters or
reuse an allocated version. Disabling versioning does not roll back images or Git
records and should be treated as a separate configuration change.

Local checks: tests/application-build/versioning-validate.rb and
versioning.test.cjs cover references, reservation races, bump rules, idempotence,
stale updates, REST payloads and selected-service records.

## R2 Foundation records (10 December 2026)

`foundationVersioning.enabled: true` in the same application-build values enables
an isolated `foundation/` catalog in `versioning.repository` / `versioning.revision`
(currently `uvisa-versioning/master`). Existing application counters, reservations,
service records and product snapshots are unchanged. The existing Git Secret must
permit read and non-force push to that branch; its existing README is sufficient
for the first run. No manual repository seed, new Secret or tools image is needed.

- Chart records: `foundation/charts/<chart>/<registry-hash>/<version>.yaml`.
  Records contain the captured source repository/commit, chart version and OCI digest.
  A registry/name/version identity retains its first provenance; a different digest
  fails instead of replacing the catalog record. Registry-side tag immutability is
  still a Quay setting; this catalog is not a registry admission policy.
- 3scale desired configuration: `foundation/configurations/3scale/<target-hash>/<GitOps-commit>.yaml`.
  The target hash covers GitOps repository, branch and values directory. Records
  link chart identity/digest and SHA-256 hashes of generated files to an exact GitOps
  commit. A chart-only change receives an empty GitOps commit when generated files
  are identical, giving that desired-state snapshot a distinct revision. `gitops-updated` means desired state was committed, not deployed or healthy.
- `catalog.yaml` in that target directory marks migration and preserves the original
  bootstrap commit. After migration, an unrecorded GitOps HEAD fails closed; manual
  commits, including unrelated edits on that same branch, require baseline reconciliation.

The generic `application-helm-chart-publish` launcher still starts
`application-foundation-ci`. Its new final `record-foundation` stage records successful
publication. The 3scale launcher still runs one flow:

```
clone-source -> validate-source -> publish-chart -> record-chart
             -> update-gitops -> record-configuration -> argocd-sync (disabled)
```

Validation reads the central baseline and verifies/pulls its chart digest. A valid
legacy GitOps `release.yaml` is imported before its removal. On the first migration,
a repository-vendored chart remains an allowed bootstrap baseline if no OCI metadata
exists. Subsequent GitOps changes contain the existing generated values/OpenAPI/Vault
inventory files; release history belongs to versioning. With Argo enabled later,
its explicitly configured Git-managed Application would also be updated.

Both metadata tasks retry twice; each write handles up to three competing non-force
pushes by re-reading the latest branch. A publication can exist in Quay even if its
metadata task fails. GitOps and versioning are separate repositories: if GitOps succeeds
but `record-configuration` exhausts retries, retain that run's PVC and state file and
recover that metadata stage using the same workspace after fixing access. Do not start
a fresh run or delete the PVC to bypass a missing-baseline error. The stage is idempotent;
it can be executed as `python3 /configuration/threescale-ci.py record_configuration
--config /configuration/config.yaml --workspace <original-source-workspace>` in a TaskRun
with the original PVC, the Helm-managed `threescale-ci-config` mounted at `/configuration`,
`TARGET_ENVIRONMENT=preprod`, and the same Git Secret/HOME/store initialization as the
installed recording task. It does not rebuild, publish a chart or change GitOps.

This increment supplies Foundation evidence. `UnifiedVisa-Releases/ocp` remains the
release input and future approval-manifest repository. Approval PR preparation,
merged-approval verification, release execution and production promotion orchestration
remain separate work. Argo integration stays disabled in the current trial.

References: [Red Hat task and pipeline documentation](https://docs.redhat.com/en/documentation/red_hat_openshift_pipelines/1.20/html-single/creating_cicd_pipelines/creating_cicd_pipelines),
[Tekton task retries](https://tekton.dev/docs/pipelines/pipelines/#using-the-retries-field),
[Git non-fast-forward protection](https://git-scm.com/docs/git-push#_note_about_fast_forwards).
The customer Operator version has not been freshly inspected; these changes retain
existing `tekton.dev/v1` inline Tasks and standard `retries` fields.

The next initial-release increment adds configuration `sourceRepository` and
`sourceCommit` to Foundation snapshots, separately from the original chart provenance.
A refresh with the updated 3scale pipeline may create an empty GitOps commit for
unchanged generated files so that older snapshots remain immutable. Initial product
candidate reservations use the separate `releases/` root, leaving both application
counters and the `foundation/` catalog intact. See [release preparation](../release/README.md).
