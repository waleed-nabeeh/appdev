# Current flow: Prepare, approve, Run by version

Use `UnifiedVisa-Releases/ocp` as the permanent release history. Existing
`release-inputs.yaml` provides the initial selection; it is not the Run input.

1. Start **application-release-prepare** in devops, service account pipeline.
   Enter `target-environment: preprod` and the agreed product `base-version`,
   for example `1.0.0` for the trial.
2. Prepare reads the selections, pins application source commits and the existing
   published 3scale chart/configuration, reserves the next RC in versioning/master,
   and creates `releases/<RC>/release.yaml` on a temporary proposal branch.
   It opens an approval PR targeting ocp. It does not build or update GitOps.
3. Review the versioned manifest, approve and merge the PR. The ocp branch requires
   a blocking minimum-reviewer policy with at least one independent approval,
   requester votes excluded, and votes reset when the source changes. No bypass.
   After merge the temporary proposal branch may be deleted.
4. Merge automatically starts `release-pr-<PR-ID>-<merge-SHA>` through the
   authenticated release webhook. No release-version copy or manual Run is needed.
   The worker finds the immutable plan from the exact PR, independently verifies
   approval/policies, and checks its merge commit against the event before writes.
   Missing, edited, unapproved or mismatched plans fail before execution.
5. BE/FE build from the approved source commits on their release branches using
   existing checks/signing/GitOps updates. 3scale CI runs from the approved source commit, runs its validation/build scripts,
   and verifies the generated configuration against the approved file hashes. It reuses
   the exact published chart digest and staged configuration. Argo sync stays disabled.
6. Read worker results `release-version` and `execution-record`. Execution is
   recorded in versioning/master at `releases/executions/<RC>/preprod.yaml`.
   The approved release.yaml in ocp remains unchanged. Successful executions are
   reused. A different execution owner is rejected while a release is claimed.

## Target environment

Prepare accepts `target-environment` (default preprod) and records it as
`release.environment` inside the versioned manifest before review. Run uses the
approved environment; the webhook cannot choose or change the destination. Its
execution record also includes environment. Current preprod source/GitOps mappings
and disabled Argo synchronization remain unchanged.

PROD promotion uses the same Prepare and merge-triggered worker:

1. Wait for the preprod release worker to finish successfully and retain its product RC.
2. Start **application-release-prepare** with:
   - `target-environment`: `prod`
   - `source-release-version`: the completed product RC, for example `1.0.0-rc.7`
   - `base-version`: leave empty (or the same base as that RC).
3. Prepare reads the exact completed preprod execution, checks its original merged
   approval, and proposes `releases/X.Y.Z-YYYY-MM-DD/release.yaml` in a new PR to ocp.
   The UTC date is allocated at preparation. One immutable production proposal per
   product base/date is supported; retry the same PipelineRun rather than creating duplicates.
4. Review the artifact references and production targets, independently approve and merge.
   The existing webhook starts the same release worker. No extra Azure hook is required.
5. The worker calls existing backend/frontend promotion pipelines with pinned preprod
   GitOps commits, service tags and digests. Resolved artifacts must match before
   signature verification and GitOps writes. No image rebuild or version allocation occurs.
6. Review `releases/executions/X.Y.Z-YYYY-MM-DD/prod.yaml` in versioning/master.
   Manual recovery uses application-release-run with that dated production version.

Configured application destination: `argocd/production`,
`production/apps/backend.yaml` and `production/apps/frontend.yaml`, `prod-` keys.
Target entries must have `autoSync: false`; confirm the live Argo applications also
have automatic sync disabled before merging a production proposal. Pipeline sync=false
alone does not prevent an independently configured Argo controller from reconciling Git.
Only selected image references are changed; environment-specific settings are preserved.
Existing promotion concurrency/source-change guards remain active and can reject a source
file which moved after its approved revision. Inspect that failure rather than rebuilding.

For this PROD trial, the agreed 3scale mapping reuses `3scale-gitops/ocp-preprod`,
`envs/preprod` and the exact approved chart. Its baseline is checked and recorded as
`approved-baseline-reused`; no separate production 3scale configuration is written.
Argo sync is disabled. Completion means GitOps updated, not deployed/healthy. Source
production tags, deployment health acceptance and combined DR promotion remain separate
completion items; this GitOps-only test does not mark those activities complete.

## Required Azure branch policy

Before the next Prepare, open Azure Repos → Branches → UnifiedVisa-Releases →
ocp → Branch policies. Enable **Require a minimum number of reviewers**, required
(not optional), minimum **1**. Turn off **Allow requestors to approve their own
changes**. Turn off **Allow completion even if some reviewers vote to wait or reject**.
Enable **Reset all code reviewer votes** when new changes are pushed
(the API setting resetOnSourcePush=true). Do not bypass policies on completion.
These settings are required by the existing release approval check, in addition
to an actual independent human approval. The pipeline does not change Azure policies.

A PR being Completed is insufficient: Azure may permit completion where no Required
policy was configured. After configuring the branch, create a fresh Prepare PR,
approve independently and merge. Old merged PRs might not have the required policy
evidence. Optional or not-applicable policies cannot substitute for the required
reviewer policy. Other applicable Required policies must also be approved.

On failure the worker reports whether applicable Required evaluations are missing,
the number of returned evaluations, or each unapproved policy ID/status. For queued
or running checks, inspect the PR Policies tab and wait for completion. Resolve
rejected or broken checks before execution. If policy evaluations are approved but
reviewer settings fail, the error prints only the policy ID and known count/boolean
flags, including unset fields. Use those actual values to identify the mismatch;
do not repeatedly change the Azure UI based only on the generic approval error. A notApplicable evaluation is ignored,
while the applicable approved required reviewer policy remains mandatory.

## First webhook credential installation

The Prepare pod mounts the webhook Secret, so it must exist before that pod starts.
Put the agreed plain password in `~/webhook-password` on the bastion (one line),
protect it with `chmod 600`, and supply that file once during installation:

```bash
cd ~/appdev
git pull origin develop
cd mofa-uvp-pipelines
chmod 600 "$HOME/webhook-password"
helm upgrade --install release-pipeline ./pipelines/chart -n devops \
  -f config/application-build/values.yaml \
  --set releaseLifecycle.triggers.credentials.create=true \
  --set-file releaseLifecycle.triggers.credentials.password="$HOME/webhook-password"
```

Shared values already set `releaseLifecycle.triggers.credentials.create=true`.
The file path is `$HOME/webhook-password` (equivalently `~/webhook-password`).
The default username is `azure-devops`; Helm builds the Basic header automatically.
Trailing LF/CRLF line endings are ignored. Embedded line breaks are rejected with
a password-specific error; keep only the password in the file, without username or labels. The
complete `credentials.authorization` header input remains supported as an alternative;
do not supply both inputs. Do not put the password or its file in Git.

This creates the existing configured name `backend-pr-webhook-auth`; no separate
`oc create secret` command is required. Later normal Helm upgrades need no credential
arguments: the chart reads and preserves its installed Secret, including when the
release flow is disabled. Supply credentials again only for an intentional rotation.
Helm needs permission to read the named Secret for lookup.

If the Secret already exists outside this Helm release, keep credentials.create=false
and use the normal Helm command; the chart leaves the external Secret untouched.
First creation without credentials fails with an actionable message. Credentials are
not hardcoded or generated with a different password from the agreed one.

## One-time Azure webhook setup

After applying Helm, get the HTTPS endpoint on Hub:

```bash
oc -n devops get route release-merge-webhook -o jsonpath='https://{.spec.host}{"\n"}'
oc -n devops get eventlistener release-merge
```

In Azure DevOps, Project Settings → Service hooks → Create subscription → Web Hooks:

- Event: **Pull request updated**, change **Status changed** (`StatusUpdateNotification`).
- Repository: **UnifiedVisa-Releases**; target branch **ocp**.
- URL: the HTTPS Route above. Resource details: **All**.
- Authentication: same Basic username/password already configured for the backend
  webhook. The listener reuses `backend-pr-webhook-auth`; no new Secret or password
  in values is required. A different existing Secret can be selected with
  `releaseLifecycle.triggers.authSecret`.

This uses the documented Azure [PR status update event](https://learn.microsoft.com/en-us/azure/devops/service-hooks/events#pull-request-updated).
The listener filters completed/succeeded generated proposal PRs only. Approval
votes, active/abandoned PRs, failed merges, other repositories/branches and forks
cannot start a release. Duplicate deliveries use one deterministic run name;
a repeated delivery may report AlreadyExists without starting another build.
Azure must reach and trust the Route. A synthetic Azure test event can be filtered;
validate with a real prepared/approved/merged PR and inspect service-hook history.

The installed release Pipelines are **application-release-prepare**,
**application-release-run**, and its internal **application-release-run-workflow**.
Old Candidate/Resume and Execute names are not installed by the shared values.
Helm removes its obsolete managed Pipeline resources during upgrade. Existing
PipelineRun history is not explicitly deleted by this change.

For manual recovery only, start **application-release-run** with the exact
`release-version`. It still verifies the merged approval and reuses a completed
execution. It cannot take ownership from a different in-progress/failed claim;
inspect the original worker before retrying. Do not start manual Run concurrently
with the webhook. No automatic branch deletion is performed.

Argo synchronization remains disabled. Success means GitOps updated and evidence
recorded, not deployed/healthy. Unit testing remains disabled by request. This is
still the initial normal-release trial; combined DR, hotfix and full Foundation deployment
acceptance remain separate work.

The sections below describe retained older modes, not the current shared settings.

# Retained combined artifact-first trial



After pulling appdev/develop and upgrading Helm with the same application-build
values, start **application-release-prepare** with only **base-version: 1.0.0**.
No input-file copy, local Git commit, separate validation or Execute run is needed.

That older mode requires runSelectedPipelines=true and seedTestInputs=true. Prepare uses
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
release plan. Execution runs pinned 3scale CI and reuses that exact staged revision/chart.
Generated configuration must match the approved hashes; missing or mismatched approved
charts fail without publishing a replacement. Keep that branch unwatched by live automated Argo apps.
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

## 4. Review/merge, then execute

Review and merge the proposal using the configured approval policies. The Azure webhook
starts the release worker automatically. For recovery, use **application-release-run**
with the product release version; it independently verifies the merged approval.

The worker:

1. Re-reads the completed PR and live blocking policy evaluations. Requires independent
   approval, correct repository/ocp target, no fork/draft/policy bypass, exact source/merge
   commits and a generated proposal branch.
2. Compares the merged manifest bytes with the approved source and its immutable
   reservation. Rejects artifact-first trial manifests or changed source/build/GitOps mappings.
3. Verifies that staged Foundation configuration and its published chart digest remain
   exactly approved. Argo sync remains disabled.
4. Creates/reuses BE/FE release branches at approved source SHAs. Existing branches
   pointing elsewhere fail; no force push or rebuilding branch HEAD is allowed.
5. Starts selected BE/FE entries and pinned 3scale CI together after approval.
   3scale rejects source, chart digest or configuration changes against the approved plan.
   Waits for their actual fanouts, not just launcher success. Existing tests/scans/signing
   and scoped pre-production GitOps updates run with their current configured policies.
6. Validates exact completed run-level versioning records, checks Foundation again, and
   writes **releases/executions/<product-RC>/preprod.yaml** in uvisa-versioning/master.
   This includes actual image tags/digests, GitOps commits, approved manifest hash/revision
   and worker identity, including the actual 3scale child run. The approved manifest is
   never edited after the build. Previously completed releases without 3scale execution
   evidence require a fresh Prepare.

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

The release worker now binds the existing BE/FE promotion pipelines to a separately
approved PROD manifest and the exact completed preprod execution evidence. Argo sync
remains disabled. The agreed 3scale target currently reuses the preprod baseline;
a distinct PROD mapping, deployment health acceptance, production source tags and
combined DR promotion remain completion items. GitOps-only success does not establish
application deployment health.

## Existing artifact-first trial

The disabled application-release-candidate implementation retains its earlier flow: select work,
start BE/FE/3scale together, then propose one combined PR after existing GitOps updates.
Its manifests are marked by their existing format and are rejected by the new approval-first
executor. Use application-release-prepare followed by application-release-execute for the
preferred initial approval-first path. Both entries share the same input file and values.

## Database dependencies

Prepare reads `release.databaseDependency` from the committed release inputs. Tracked
`.sql` or `.SQL` files in the Release repository also set this flag and are listed in
`release.databaseScripts`. This scans tracked SQL files; it does not calculate a
production-baseline database delta or discover application migration classes.

When true, the dependency is carried into the approved manifest, preprod execution
record and production promotion. Records state `databaseExecution: external`.
It does not run SQL, connect to the database, wait for DBA completion, add a database
approval gate or automatically roll back a database. Application execution continues
through its normal approval and pipeline checks. Release management must coordinate
the database prerequisites with the DBA team before approving/merging the applicable
release or production promotion PR.

Prepare reads the existing `release-inputs.yaml` from ocp. The initialization operation
and its flag have been removed; a missing committed input now fails before reservation
or proposal creation. Keep source input selection under normal repository review.
