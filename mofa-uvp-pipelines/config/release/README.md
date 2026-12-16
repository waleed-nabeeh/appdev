# Release preparation, approval and execution

The currently configured release history is `UnifiedVisa-Releases/ocp`. Existing
`release-inputs.yaml` provides the initial selection; it is not the Run input.

## Release workflow quick reference

All three flows use **application-release-prepare → independent PR approval/merge →
automatic release workflow**. Use the selected components in release-inputs.yaml;
application-release-run is recovery, not an additional normal release step.

| Flow | Prepare inputs | After approval/merge |
| --- | --- | --- |
| [Normal preprod](#normal-preprod-release) | target-environment=preprod; release-type=normal; base-version=X.Y.Z; leave source-release-version and hotfix fields empty | Build selected BE/FE and 3scale from captured commits; record artifacts and update preprod GitOps |
| [Hotfix preprod](#hotfix-release) | target-environment=preprod; release-type=hotfix; production-release-version; a hotfix branch for each selected BE/FE scope; leave base-version and source-release-version empty | Build captured hotfix commits through existing stages; selected 3scale reuses published evidence |
| [PROD promotion](#target-environment) | target-environment=prod; source-release-version=completed RC; leave base-version and hotfix preparation fields empty | Promote the completed normal/hotfix RC's same artifacts; no rebuild |

PROD inherits the source RC's release type. For a hotfix RC, release-type=hotfix is
also accepted. Argo synchronization is disabled; deployment and health acceptance
are performed outside these workflows.

| Destination | Current GitOps mapping |
| --- | --- |
| BE/FE preprod | argocd/pre-production → pre-production/apps/backend.yaml and frontend.yaml |
| BE/FE PROD | argocd/production → production/apps/backend.yaml and frontend.yaml |
| 3scale preprod | 3scale-gitops/preprod → envs/preprod |
| 3scale PROD | 3scale-gitops/prod → envs/prod/chart-reference.yaml; PROD values preserved |
| Versioning and execution evidence | uvisa-versioning/master |

## Normal preprod release

1. Start **application-release-prepare** in devops, service account pipeline.
   Enter `target-environment: preprod` and the agreed product `base-version`,
   for example `1.0.0` for the trial.
2. Prepare reads the selections, pins BE/FE and 3scale source commits, the source chart
   version and current 3scale GitOps baseline, then reserves the next RC in versioning/master,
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
   checks the approved GitOps baseline, builds and publishes the chart, then updates
   preprod configuration. Existing chart versions are reused only when their contents match.
   The resulting digest and configuration commit are recorded after execution. No separate
   3scale publication is required before Prepare. Argo sync stays disabled.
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
5. The worker starts application-3scale-run for selected 3scale and calls the existing
   backend/frontend promotion pipelines with pinned preprod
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

3scale PROD promotion uses the separate `3scale-gitops/prod` branch and `envs/prod`.
Argo deployment is managed outside this pipeline. With applicationFile empty, no Argo
Application file is required. Prepare captures the PROD configuration revision and
values hashes; execution verifies the approved chart digest and records the exact
selected chart reference in `prod:envs/prod/chart-reference.yaml` with status `promoted`. The coordinator waits for the shared
application-3scale-run worker and binds its run identity and validation record to
the combined production execution. It preserves PROD
values and performs no chart rebuild, Application edit or Argo API call. The external
deployment process consumes the reference file and recorded GitOps commit. See
[PROD prerequisites](../3scale/README.md#prod-branch-prerequisites).

Argo sync stays disabled. Completion means GitOps updated, not deployed/healthy.
Production source tags, deployment health acceptance and combined DR promotion remain
separate completion items. Use a fresh production Prepare after changing the target
mapping; old promotion plans which referenced the preprod baseline are not retargeted.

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

## Release recovery

For manual recovery only, start **application-release-run** with the exact
`release-version`. It still verifies the merged approval and reuses a completed
execution. It cannot take ownership from a different in-progress/failed claim;
inspect the original worker before retrying. Do not start manual Run concurrently
with the webhook. No automatic branch deletion is performed.

Argo synchronization remains disabled. Success means GitOps updated and evidence
recorded, not deployed/healthy. Unit testing remains disabled by request. This is
supports normal and hotfix preparation; combined DR and full Foundation deployment
acceptance remain separate work.

## Hotfix release

Use the existing application-release-prepare; no separate hotfix pipeline is needed.
First create the hotfix source branch in each affected BE/FE repository from its
approved production source commit and commit the fix. Select the affected services
in the existing release-inputs.yaml. Normal release inputs may retain type: normal;
the explicit Prepare release-type selects hotfix mode for this run.

Example inputs (replace the production identifier with the actual recorded baseline):

```text
target-environment: preprod
release-type: hotfix
production-release-version: 1.0.0-2026-12-15
backend-hotfix-branch: hotfix/1.0.1
frontend-hotfix-branch: hotfix/1.0.1
base-version: empty
source-release-version: empty
```

Leave the branch empty for an unselected application scope. Backend and frontend
may use different hotfix branch names. Prepare calculates the next production patch,
e.g. 1.0.0 -> 1.0.1-rc.N; an explicit base-version must match that next patch.
It reuses the existing atomic RC counter, so later attempts reserve the next RC.

The production baseline must be the latest completed approved PROD execution in
versioning, must contain source/image evidence for every selected BE/FE service,
and must match those services' current PROD GitOps image references. Missing baseline
evidence is rejected; Prepare does not fabricate a production baseline. Argo is
external, so the release owner must confirm this desired-state baseline is deployed.
Each source branch must be named hotfix/<name>, contain its recorded PROD source
commit in its history, and include at least one additional commit. The ancestry
check does not determine which commits a team intended to include; reviewers must
review the whole captured hotfix revision. General automatic component delta
detection remains separate from these checks.

Prepare pins the exact source commits and production evidence in the approval PR.
After independent approval and merge, the existing release worker rechecks PROD
references and creates release/<patch>-rc.N from those captured commits. Later
commits added to the hotfix branch are not included. The selected BE/FE build,
scan, sign and GitOps stages run normally. If 3scale is selected, hotfix preparation
uses its already-published chart/configuration records and retains exact replay
checks; publish Foundation changes through their established chart process first.
No hotfix branch for Foundation repositories is invented by the release pipeline.

After preprod validation, run Prepare with target-environment: prod and
source-release-version: <completed-hotfix-RC>. Set release-type: hotfix (or retain
the normal default for automatic type selection) and leave all hotfix branch and
production baseline fields empty. The PROD plan inherits the hotfix classification
from the completed RC. Approve and merge. Existing promotion pipelines reuse the
same image/chart digests without rebuilding, and retain the production baseline
reference in the execution record. Argo deployment, post-deployment production tags
and propagation back to normal development branches remain separate activities.

## Component selection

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

Update the existing file through a reviewed PR targeting ocp. Preserve unrelated
release settings and SQL files. The [seed example](seed/release-inputs.yaml) shows the
schema; Prepare does not initialize or overwrite the committed input. Its former
initialization operation/flag have been removed.

Foundation source and GitOps access must be available to Prepare. It captures the
3scale source commit, chart version and current preprod GitOps baseline without
requiring a new standalone publication. After approval, execution runs the source
validation/build scripts, publishes or safely reuses the chart and updates preprod
configuration. Completed chart digests and configuration hashes are retained in
versioning for PROD promotion. Existing artifact-pinned approval plans retain their
exact replay checks. Keep pipeline-driven Argo synchronization disabled as configured.

## Argo owner wiring and remaining production work

The supplied Argo export's root does not load apps/backend.yaml or apps/frontend.yaml.
The proposed [preprod root](../application-promotion/argocd/pre-production-root-app.yaml)
adds those existing files and preserves manual sync. Review current live Application
ownership, then commit that owner-file correction in argocd/pre-production. Helm does
not apply it. No root or live Application is modified by these release pipelines.

The release worker now binds the existing BE/FE promotion pipelines to a separately
approved PROD manifest and the exact completed preprod execution evidence. Argo sync
remains disabled. The separate 3scale PROD target updates envs/prod/chart-reference.yaml
for the external deployment process.
Deployment health acceptance, production source tags and combined DR promotion remain
completion items. GitOps-only success does not establish
application deployment health.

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
