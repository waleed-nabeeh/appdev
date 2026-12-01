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

For a service without a counter, the baseline reads its existing pre-* image from
argocd/pre-production, using pre-production/apps/backend.yaml or frontend.yaml.
A deployed RC tag establishes a minimum: 1.4.0-rc.9 reserves at least 1.4.0-rc.10.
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
helm lint ./pipelines/chart -f config/application-build/values.yaml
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
