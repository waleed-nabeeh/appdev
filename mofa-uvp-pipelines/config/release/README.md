# Current test: one Prepare for ACL, frontend and 3scale

The current shared values set releasePreparation.runSelectedPipelines=true. Start
**application-release-prepare** once; it launches the existing timed combined worker,
which runs selected BE/FE/3scale work together, waits for their real results, then
creates one combined approval PR. **No application-release-execute run is needed.**

Console input: **base-version: 1.0.0** for the current initial product series. Existing
RC counters are respected; this does not reset them to rc.1. Component selection is
read from **UnifiedVisa-Releases/ocp/release-inputs.yaml**, using the supplied
[exact test input](seed/release-inputs.yaml): backend acl-service, frontend admin-portal,
Foundation 3scale, all enabled. No manual source SHA, image tag/digest or mode is entered.

After pulling appdev/develop and applying Helm with the same application-build values,
commit that input file to ocp from the bastion (existing clean checkout on ocp):

```bash
cd ~/UnifiedVisa-Releases
git pull --ff-only origin ocp
cp ~/appdev/mofa-uvp-pipelines/config/release/seed/release-inputs.yaml release-inputs.yaml
git diff -- release-inputs.yaml
git add release-inputs.yaml
git commit -m "Test ACL admin portal and 3scale in one Prepare"
git push origin ocp
```

If it is already identical, no new commit is necessary. In the console, start Prepare
with base-version=1.0.0 and open its **pipeline-run** result. Follow that child worker
through actual backend/frontend fanout completion, 3scale validation/publication,
GitOps updates, versioning records and final **pull-request-url**. Launcher success
alone only confirms worker creation. A failed selected run blocks the combined PR;
inspect the printed child run names. Do not edit ocp during the test.

This is the explicitly requested artifact-first combined test. It retains existing
BE/FE GitOps writes to argocd/pre-production and 3scale writes to ocp-preprod before
creating the final PR. Argo synchronization remains disabled. Current test/scan/sign
settings are reused: application unit tests remain disabled in the current build
values, and Black Duck analysis remains unavailable pending the correct license.
The 3scale source-owned test/build checks run as before. This is not a claim that all
production quality gates or live deployment health have passed.

The existing artifact-first entry and approval-first execution pipelines remain
installed. They do not need to be started for this test. The approval-first route below
is available later by setting runSelectedPipelines=false with releaseLifecycle enabled.

---

# Approval-first route — retained for later

The preferred entry is **application-release-prepare**, followed after Azure PR approval
and merge by **application-release-execute**. Both use the existing shared Helm values.
This implements the initial approval-first flow through **preprod GitOps**. Argo sync
is disabled; success does not claim live deployment, health or production readiness.

| Purpose | Existing mapping retained |
| --- | --- |
| Release inputs and approval PRs | UnifiedVisa-Releases / ocp |
| Versions, Foundation records and execution evidence | uvisa-versioning / master |
| BE and FE source branches | preprod, captured automatically |
| Application GitOps | argocd / pre-production |
| 3scale source and staged configuration | dev; 3scale-gitops / ocp-preprod, envs/preprod |

Normal V1.3 releases ultimately capture Test revisions. The current preprod source
mapping is the explicitly agreed initial trial, not a silent replacement of that design.

## 1. Install and set the approval policy

Wait for active release workers using the shared ConfigMaps to finish, then:

```bash
cd ~/appdev
git pull origin develop
cd mofa-uvp-pipelines
helm upgrade --install release-pipeline ./pipelines/chart -n devops \
  -f config/application-build/values.yaml
```

Keep versioning on master. Do not create/reset branches or copy empty version state.
Existing service counters, build snapshots and metadata remain intact. Product RC
reservation now also respects the existing preprod product snapshot high-water mark:
for example, an issued 1.0.0-rc.2 prevents allocating rc.1 again. Service RC counters
are independent. The canonical product release ID is the approved manifest's release.id;
existing per-build product snapshots are not approval records.

Before preparing/merging the first execution PR, configure the Azure **ocp branch**:

1. Enable a **blocking minimum reviewer policy** requiring at least one reviewer.
2. Enable **reset approvals when new changes are pushed** and disable **requestors
   approving their own changes**. Execution requires an independent individual approval;
   an aggregate group vote alone is insufficient.
3. Assign the release-management reviewer(s), using Azure policy or
   releasePreparation.reviewers identity IDs in the shared values.
4. Reviewers must select **Approve**. The PR author alone cannot satisfy execution.
   Required/configured reviewers must approve, no reviewer may reject, every enabled
   blocking policy must be approved, and a policy-bypassed merge is rejected.

The existing Git credential needs source **Create branch** permission in BE/FE as well
as its current read access. Execution creates release/<product-RC> at the approved
source SHA, with oldObjectId zero; it never force-updates an existing release branch.
It also needs release PR/policy read, versioning read/write, and the existing build,
GitOps, registry/signing permissions. Existing Secrets/images are reused.

Git/PR REST remains 6.0. Policy evaluations use 6.0-preview.1; customer Server support,
policy visibility, CA trust and permissions need runtime validation. Unsupported or
unreadable policy evaluation fails closed; it is not an approval bypass.

## 2. Commit selections to UnifiedVisa-Releases/ocp

Use [release-inputs.yaml](seed/release-inputs.yaml). Edit only the three selection
blocks and database declaration; do not enter source SHAs, digests or image tags:

```yaml
release:
  type: normal
  initialBaseline: true
  databaseDependency: false
components:
  backend:
    enabled: true
    services: [acl-service]
  frontend:
    enabled: true
    services: [admin-portal]
  foundation:
    enabled: true
    components: [3scale]
```

Set enabled false to skip a group; add names to its list to select more services.
Frontend names are admin-portal, applicant-portal and operational-portal. Backend
names come from the [installed catalog](../../pipelines/chart/files/backend-services.json).
Only 3scale is currently integrated as Foundation. Unknown/disabled/duplicate names
fail before builds. The existing build environment remains dev; the coordinator does
not change its configuration merely because the source branch is named preprod.

From a clean customer checkout already on ocp:

```bash
cd ~/UnifiedVisa-Releases
git pull --ff-only origin ocp
cp ~/appdev/mofa-uvp-pipelines/config/release/seed/release-inputs.yaml release-inputs.yaml
# Edit selections as needed, then review:
git diff -- release-inputs.yaml
git add release-inputs.yaml
git commit -m "Select initial approval-first release"
git push origin ocp
```

The internal Azure hostname is unavailable locally; these Azure operations are performed
from the customer bastion. Preserve existing README/work in that repository.

Foundation prerequisite: publish/validate the selected 3scale chart/configuration using
its existing pipeline first. Its component metadata remains in versioning. For this
trial, configuration is already staged on the isolated ocp-preprod branch before the
release plan. Execution checks and reuses that exact staged revision/chart; it does not
rebuild/repackage Foundation. Keep that branch unwatched by live automated Argo apps.
A changed Foundation source/configuration requires refreshing its publication and plan.

## 3. Prepare the one manifest

Start **application-release-prepare** in devops. Input: **base-version**, the agreed
product X.Y.Z. No manual SHA, mode or workspace binding is required.

Preparation captures selected BE/FE source commits, deployment/build settings and
Foundation chart/configuration revisions. It reserves the next product X.Y.Z-rc.N
and proposes **releases/X.Y.Z-rc.N/release.yaml** through an Azure PR to ocp.
It does not start BE/FE builds, create release branches, update their GitOps files,
approve or merge the PR. BE/FE digests do not exist yet, so the manifest approves their
source revisions; actual produced digests are recorded afterwards in execution evidence.
Tracked SQL files set databaseDependency; SQL execution remains external.

The Release repository owns this single combined approval manifest. Versioning owns
component artifact/configuration records, reservations and execution evidence. The
immutable reserved manifest copy is retry/audit state, not a second editable authority.

## 4. Review/merge, then execute by PR number

Review and merge the proposal using the configured approval policies. Start
**application-release-execute** with only **pr-id**, for example 1234.
Follow its pipeline-run result to **application-release-execute-workflow**; launcher
success only means that worker exists. It has a five-hour timeout automatically.

The worker:

1. Re-reads the completed PR and live blocking policy evaluations. Requires independent
   approval, correct repository/ocp target, no fork/draft/policy bypass, exact source/merge
   commits and a generated proposal branch.
2. Compares the merged manifest bytes with the approved source and its immutable
   reservation. Rejects artifact-first trial manifests or changed source/build/GitOps mappings.
3. Verifies that staged Foundation configuration and its published chart digest remain
   exactly approved. No 3scale chart rebuild, live Application patch or Argo sync occurs.
4. Creates/reuses BE/FE release branches at approved source SHAs. Existing branches
   pointing elsewhere fail; no force push or rebuilding branch HEAD is allowed.
5. Starts selected BE/FE build entries together using those branches and captured SHAs.
   Waits for their actual fanouts, not just launcher success. Existing tests/scans/signing
   and scoped pre-production GitOps updates run with their current configured policies.
6. Validates exact completed run-level versioning records, checks Foundation again, and
   writes **releases/executions/<product-RC>/preprod.yaml** in uvisa-versioning/master.
   This includes actual image tags/digests, GitOps commits, approved manifest hash/revision
   and worker identity. The approved manifest is never edited after the build.

Final worker results are release-version and execution-record. gitops-updated with
health not checked is intentionally different from deployed/healthy. Database work must
be coordinated externally before executing a release that declares a DB dependency.
Existing disabled tests/advisory policies are not silently strengthened by orchestration;
Black Duck analysis remains blocked until the correct Analysis license is supplied.

One worker owns execution of an approved candidate. Automatic task retries reuse its
child names and completed work; a repeat after recorded success returns that record.
A different worker cannot claim a partially executed candidate. On permanent failure,
retain the original run and inspect child/GitOps outcomes; do not delete claims or reset
counters to bypass the conflict. Fix and recover the original attempt or prepare a new
candidate/approval. A failed worker may leave other child builds running.

## Argo owner wiring and remaining production work

The supplied Argo export's root does not load apps/backend.yaml or apps/frontend.yaml.
The proposed [preprod root](../application-promotion/argocd/pre-production-root-app.yaml)
adds those existing files and preserves manual sync. Review current live Application
ownership, then commit that owner-file correction in argocd/pre-production. Helm does
not apply it. No root or live Application is modified by these release pipelines.

The new flow does **not** write production/DR, synchronize Argo or assert deployment
health. Existing manual BE/FE promotion pipelines remain unchanged; they are not yet
automatically bound to this new approved execution record. Full production orchestration
still needs the confirmed 3scale PROD mapping, validated preprod health and a separate
production approval. SAST licensing must also be resolved. Do not call the current
GitOps-only trial a completed production release cycle.

## Existing artifact-first trial

application-release-candidate remains available as previously agreed: select work,
start BE/FE/3scale together, then propose one combined PR after existing GitOps updates.
Its manifests are marked by their existing format and are rejected by the new approval-first
executor. Use application-release-prepare followed by application-release-execute for the
preferred initial approval-first path. Both entries share the same input file and values.
