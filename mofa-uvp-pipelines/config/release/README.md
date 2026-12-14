## Current manual release setup

Start **application-release-prepare** in `devops` with service account `pipeline`.
No parameters, workspaces or separate Git commands are needed. It creates
`release-inputs.yaml` directly on `UnifiedVisa-Releases/ocp`, selecting ACL backend,
admin-portal frontend and 3scale if the file is missing. Existing valid selections
are preserved; edit those in the release repository to change them. Results expose
`inputs-path` and `inputs-commit`. Repeat runs do not create duplicate commits.
Direct write permission on `ocp` is required; no force push or PR-policy bypass is used.

This input preparation does not build, reserve versions, deploy or create a PR.
After Prepare, start **application-release-run** using service account `pipeline`.
Enter the agreed `base-version` (for example 1.0.0 for the existing trial series).
It captures the committed ocp inputs and selected source SHAs, starts the selected
BE/FE/3scale pipelines, validates actual build completion, reserves the next RC,
and commits `releases/<RC>/release.yaml` directly to ocp without a PR. Source branches
and GitOps targets stay as configured. No manual SHA or digest is required.
The launcher result gives the coordinator run to follow. Successful worker results
include release-version, manifest-path and manifest-commit; PR results are empty.
Argo sync remains disabled: completion means GitOps updated, not deployed/healthy.
If ocp changes during builds, recording stops rather than committing stale inputs.
Use application-release-resume with the original failed coordinator name to reuse
existing successful child runs. It does not rerun failed child builds. Existing
Candidate/Resume and approval execution pipelines remain installed. To restore the
previous combined Prepare behavior, set `releasePreparation.initializeInputs=false`.

The sections below describe those retained PR-based flows.

# Current test: one Prepare, all commits automatic

After pulling appdev/develop and upgrading Helm with the same application-build
values, start **application-release-prepare** with only **base-version: 1.0.0**.
No input-file copy, local Git commit, separate validation or Execute run is needed.

Current shared values enable runSelectedPipelines and seedTestInputs. Prepare uses
the supplied test selection: **acl-service + admin-portal + 3scale**. It:

1. Reads the ocp base safely, stages the three-component test input locally and captures
   exact source commits before starting work. README-only repositories are supported.
2. Starts the existing BE/FE entries and 3scale worker together. Waits for actual fanout
   builds and 3scale checks, not just launcher success.
3. Lets those existing pipelines commit their scoped GitOps and versioning records.
4. Reserves the next product RC and makes **one proposal commit containing the test
   release-inputs.yaml and combined releases/<RC>/release.yaml** in UnifiedVisa-Releases.
5. Creates/reuses one PR targeting ocp. It does not push directly to ocp, auto-approve or
   merge. The input and manifest reach ocp together when that PR is merged.

Open Prepare's **pipeline-run** result and follow the worker through its final
**pull-request-url**. A launcher success means only worker creation. Different repositories
necessarily get separate Git commits, all managed by the same run; there is no atomic
cross-repository commit. Task retry reuses pinned selections/children and the same
reserved proposal rather than starting duplicate builds or committing another proposal.

The existing input file's release settings (including databaseDependency) and unrelated
fields are preserved. For this fixed test, the obsolete changes selector is replaced
by the requested three-group components selector. Non-initial/hotfix inputs are rejected
rather than overwritten. Input origin is recorded as proposal with its base commit and
content hash; it is not claimed that the staged content already existed on the old ocp SHA.

Versioning stays master, BE/FE source preprod, application GitOps pre-production and
3scale source dev/GitOps ocp-preprod. Existing GitOps updates happen before the final PR
in this artifact-first trial. Argo sync remains off. Existing BE/FE unit-test concessions
and Black Duck license limitation remain; 3scale source tests/build validations and the
configured application build/scan/sign stages are reused. This does not establish live
health or production-gate completion.

## Recover the coordinator UID-check failure

If all component runs passed but the coordinator reported `Actual build run does not
belong to this pinned launcher`, pull the fix and apply the same Helm upgrade, then
start **application-release-resume**. Its only input is **resume-run**, the original
failed worker name (the release-candidate-... PipelineRun, not its launcher or a component).
Copy that exact failed worker name from the console into the resume-run field.

Open the recovery entry's pipeline-run result. Recovery reads the original worker's
base version, UID and immutable checkpoint, verifies and waits for its existing runs,
then finishes the input/manifest commits and combined PR. It will not create replacement
component PipelineRuns. Keep the original worker, checkpoint, launchers and dispatcher
TaskRuns until recovery finishes; keep ocp and shared values unchanged. Missing/pruned
state, changed settings or changed ocp fail rather than silently rebuild.

Root cause: the existing dispatcher labels its fanout with context.taskRun.uid;
coordinator code had compared it to the launcher PipelineRun UID. The fix follows
fanout dispatcher name/UID -> completed dispatcher TaskRun -> launcher owner reference,
and checks the dispatcher results and pinned source commit. Namespaced permissions
add only get for taskruns. This does not change the BE/FE pipelines or their versions.
See [Tekton context variables](https://tekton.dev/docs/pipelines/variables/) and
[Kubernetes owner references](https://kubernetes.io/docs/concepts/overview/working-with-objects/owners-dependents/).

## Frontend update-gitops reports a stale version

`Refusing stale GitOps version: admin-portal` means the run's reserved tag is lower
than the desired tag already on the selected GitOps Application. The comparison now
prints both reserved/current values. The December10 export had GitOps admin-portal
1.0.0-rc.3 but versioning's frontend counter only 1.0.0-rc.1. The old reservation
logic checked GitOps only when no counter existed; it now refreshes this minimum
for every new reservation while preserving higher counters and successful history.

Pull/apply the fix, then start a **new application-release-prepare** with the same
product base-version. It reserves the frontend version above both its counter and
the current GitOps RC tag; do not reuse the stale run's immutable version reservation.
The read-only Resume entry cannot repair an actual failed frontend build/update.
Concurrent newer builds can still legitimately overtake an older reservation; the
existing downgrade guard remains enabled and no GitOps rollback is performed.

For future manually maintained selections, set seedTestInputs=false and edit the input
on ocp. The seed is [here](seed/release-inputs.yaml). All controls remain in the same
application-build values; no extra console input or values file was added. Do not edit
ocp or upgrade shared ConfigMaps during an active run.

The existing artifact-first entry and approval-first execution resources remain installed.
They need not be started for this test. The approval-first alternative below is retained
for later with runSelectedPipelines=false (and manually maintained inputs).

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
