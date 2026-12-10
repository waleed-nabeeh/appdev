# Initial Foundation release preparation

`application-release-prepare` generates the first 3scale Foundation release manifest
and an Azure approval PR targeting **UnifiedVisa-Releases/ocp**. This increment is
explicitly an **initial trial**, as confirmed by the customer. It stops at the PR;
merged-approval verification, BE/FE release builds, deployment and production/DR
promotion remain separate implementation work. Existing Foundation publication
pipelines and their console inputs remain available.

## Install and run

Wait for the current 3scale run to finish before upgrading its shared ConfigMaps.

```bash
cd ~/appdev
git pull origin develop
cd mofa-uvp-pipelines
helm upgrade --install release-pipeline ./pipelines/chart -n devops \
  -f config/application-build/values.yaml
```

1. Run `application-3scale-run` once with `environment=preprod`, `source-revision=dev`
   after this upgrade. Follow its child through `record-configuration`. This records
   configuration source provenance needed by manifest generation, including values-only
   changes. Older `b7566aa` snapshots deliberately fail manifest preparation until refreshed;
   do not manually fill missing source SHAs. A metadata-only refresh may create an empty
   GitOps commit to distinguish provenance while retaining the same generated files/chart.
2. In the `devops` console, start **application-release-prepare**. Enter only
   **base-version**, the agreed product `X.Y.Z`. The product version is not inferred
   from a chart version or existing service counters. The pipeline allocates the next
   `X.Y.Z-rc.N` without requiring a source SHA, mode, PVC or Secret selection.
3. Open the PR URL from the PipelineRun results/logs. Review the exact chart digest,
   source/configuration commits, generated-file hashes, and database dependency flag.
   The proposal contains **releases/X.Y.Z-rc.N/release.yaml**. The manifest becomes
   part of `ocp` only after the PR is reviewed and merged by release management.

If the Release repository still contains only its README, the first proposal also
includes `release-inputs.yaml` seeded from the initial 3scale selection. Existing inputs
and README files are preserved. If an earlier input draft already exists, update it
to [the current seed](seed/release-inputs.yaml), explicitly including `initialBaseline: true`.
No manual Azure checkout or seed commit is required for a README-only repository.

## What the pipeline captures

- Release inputs at an exact `ocp` commit, plus their parsed-content SHA-256. For the
  first seed, the target commit is the input base and the seed itself is included in
  the proposal commit; its hash is recorded in the manifest.
- The current `3scale-gitops/ocp-preprod` commit and its successful central configuration
  record. Generated values/OpenAPI/Vault inventory hashes must match exactly.
- The immutable chart version and OCI digest from `uvisa-versioning/master`, the
  original chart source commit, and the separate source commit that generated the
  selected configuration. The configured source `dev` branch must still match that
  recorded configuration source; otherwise run the full 3scale publication flow for the current source first.
- An explicit empty production baseline for this initial release. Later production
  delta calculation and hotfix preparation are rejected, not silently treated as initial.
- The declared database dependency flag. Tracked `.sql`/`.SQL` files in the Release
  repository also set the generated flag. SQL is never executed by preparation.

Only the confirmed single 3scale Foundation selection is currently accepted.
Application components fail before reservation/PR creation until Test branch mappings
and approved execution wiring are implemented. Foundation charts are reused, not rebuilt.
The trial GitOps branch must remain unwatched by a live automated Argo Application;
Argo integration remains disabled in the shared values.

## Records, retries and permissions

The same versioning repository contains isolated product proposal records under
`releases/requests/<PipelineRun-UID>.yaml` and
`releases/candidates/<X.Y.Z>/<N>.yaml`. Existing `foundation/` records and BE/FE counters
are untouched. Reservations are non-force Git writes with contention handling. Failed
runs can leave reserved numbers; do not reset/reuse them. Retrying the same task/run
reuses its immutable reservation, manifest, proposal branch and active PR. A new
PipelineRun intentionally requests a new candidate.

The pipeline pushes only `release/proposals/<PipelineRun-UID>` in UnifiedVisa-Releases,
then creates a PR targeting `ocp`; it never pushes directly to `ocp`, sets reviewer votes,
enables auto-complete or merges. The existing `git-credentials` Secret is reused with
repository-scoped Basic authentication, as in the working Git transport. It requires:

- Read and contribute access to `uvisa-versioning/master`.
- Read source dev and GitOps ocp-preprod.
- Read, create proposal branches and create PRs in UnifiedVisa-Releases.

Configure the required reviewer/approval policy on the Azure `ocp` branch. Optional
explicit reviewer identity IDs can be set in `releasePreparation.reviewers` within
the same application-build values; the empty default leaves assignment to the Azure
branch policy/release manager. Preparation does not enforce approval itself, because
it has no execution stage. The later execution gate must verify the exact merged PR,
manifest revision and required approval/policies before acting.

REST uses the existing Azure API version **6.0**. References:
[Azure PR API](https://learn.microsoft.com/en-us/rest/api/azure/devops/git/pull-requests/create?view=azure-devops-rest-6.0),
[filtered PR lookup](https://learn.microsoft.com/en-us/rest/api/azure/devops/git/pull-requests/get-pull-requests?view=azure-devops-rest-6.0),
[Git non-fast-forward protection](https://git-scm.com/docs/git-push#_note_about_fast_forwards).
Local tests mock Azure REST; customer API compatibility, policies, permissions and CA
trust still require the first customer run.
