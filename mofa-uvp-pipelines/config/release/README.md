# Combined BE, FE and Foundation trial — UnifiedVisa-Releases/ocp

Edit **release-inputs.yaml on the ocp branch** to select the work. Then start
**application-release-candidate** once in the OpenShift devops console. Enter only
**base-version**, the agreed product X.Y.Z. Do not enter source SHAs, chart digests,
image tags, Secret bindings or PVCs.

This is the customer-approved initial trial: use the existing BE/FE **preprod**
sources, prepare all selected artifacts together, then create one approval PR.
It is not yet the V1.3 approval-before-deployment release execution flow. Existing
BE/FE build pipelines retain their configured GitOps updates to argocd/pre-production;
3scale retains its isolated 3scale-gitops/ocp-preprod update. Existing Argo automation
watching those application branches can still reconcile them. This coordinator does
not change those policies; the 3scale Argo integration remains disabled.

## 1. Put the input file on ocp

Pull appdev/develop first. From the customer bastion, use the existing
UnifiedVisa-Releases checkout. If it is not checked out yet:

```bash
git clone --branch ocp \
  https://azuredevops.mofa.gov.sa/MOFA/UnifiedVisaPlatform/_git/UnifiedVisa-Releases \
  ~/UnifiedVisa-Releases
```

In a clean checkout on ocp:

```bash
cd ~/UnifiedVisa-Releases
git pull --ff-only origin ocp
cp ~/appdev/mofa-uvp-pipelines/config/release/seed/release-inputs.yaml release-inputs.yaml
```

Edit that file as required, then review and commit **only** the selected inputs:

```bash
git diff -- release-inputs.yaml
git add release-inputs.yaml
git commit -m "Select initial combined BE FE and Foundation trial"
git push origin ocp
```

The ready-to-copy [input template](seed/release-inputs.yaml) contains:

```yaml
release:
  type: normal
  initialBaseline: true
  databaseDependency: false

components:
  backend:
    enabled: true
    services:
      - acl-service
  frontend:
    enabled: true
    services:
      - admin-portal
  foundation:
    enabled: true
    components:
      - 3scale
```

| What to change | Meaning |
| --- | --- |
| backend.enabled | true starts the backend build entry; false skips it |
| backend.services | Only these backend services are built |
| frontend.enabled | true starts the frontend build entry; false skips it |
| frontend.services | Select admin-portal, applicant-portal and/or operational-portal |
| foundation.enabled | true starts the 3scale pipeline; false skips Foundation |
| foundation.components | 3scale is the currently integrated Foundation component |
| release.databaseDependency | Declare external database preparation; tracked SQL files also set the generated flag |

At least one group must be enabled. Selected names must be in the installed build
catalog. Unknown/disabled/duplicate services fail before any child is started.
Backend names are listed in [the existing catalog](../../pipelines/chart/files/backend-services.json).
To build another service, add its name as another YAML list item. Keep unused
selections in a disabled group if useful. Do not specify all as a service name.

## 2. Install the coordinator

Wait for active runs using these shared ConfigMaps to finish before Helm upgrade.

```bash
cd ~/appdev
git pull origin develop
cd mofa-uvp-pipelines
helm upgrade --install release-pipeline ./pipelines/chart -n devops \
  -f config/application-build/values.yaml
```

All settings remain in the same application-build values file. The coordinator
reuses existing source URLs, allowed service lists, task images, storage settings,
versioning repository, service account and Secrets. It does not edit BE/FE build
Pipeline definitions or change their application version counters.

| Scope | Existing entry/worker reused | Source | Existing GitOps target |
| --- | --- | --- | --- |
| Backend | application-backend-build, then its actual fanout | preprod | argocd/pre-production, pre-production/apps/backend.yaml |
| Frontend | application-frontend-build, then its actual fanout | preprod | argocd/pre-production, pre-production/apps/frontend.yaml |
| Foundation | application-3scale-ci | dev | 3scale-gitops/ocp-preprod, envs/preprod |

The existing BE/FE build environment remains dev as configured in application-build
values; this coordinator does not change the build configuration merely because the
source branch is preprod. A branch/build-environment change belongs in those existing
values, not in the Release input file.

## 3. Start once from the console

1. In devops, start **application-release-candidate** with the agreed **base-version**.
2. Open its **pipeline-run** result: the child **application-release-candidate-workflow**.
   The launcher succeeding means only that this worker was created.
3. Follow the worker's logs. It prints the selected child run names. BE/FE launchers
   are followed through their actual fanout builds; launcher success alone is insufficient.
4. After all selected actual pipelines succeed, open **pull-request-url** in the worker
   results. The PR targets UnifiedVisa-Releases/ocp and contains
   **releases/X.Y.Z-rc.N/release.yaml**, covering only the selected changes.

The worker gets a five-hour PipelineRun timeout automatically. Selected scopes start
before waiting for completion, and existing build concurrency/storage controls apply.
No manual source pinning or separate 3scale validation/publication run is required for
this entry point; its fresh 3scale child performs the full existing flow.

Keep ocp unchanged while a combined run is active. Changing its commit during builds
blocks proposal creation instead of silently mixing new selections with old artifacts.
A failed selected child blocks the approval PR. Other children may still be running;
inspect them rather than assuming the coordinator cancelled them.

## What goes into the one manifest

- The exact ocp input commit and parsed-input SHA-256.
- The BE/FE source preprod commits captured before launching, selected service names,
  actual successful fanout names/UIDs, per-service image tags/digests and GitOps commits.
  Evidence comes from the exact completed versioning run records, not a mutable latest
  product snapshot or an image tag lookup.
- The exact 3scale source commit, published chart version/digest and the generated
  configuration commit/file hashes returned by this coordinator's successful child.
  Foundation charts are reused by manifest preparation; it never repackages them.
- The declared/detected database dependency. SQL is never executed here.
- A new product X.Y.Z-rc.N reservation under uvisa-versioning/master releases/, separate
  from existing service counters and the foundation/ artifact catalog.

A non-secret immutable checkpoint ConfigMap pins inputs/sources per worker UID. A task
retry reuses that checkpoint and deterministic child run names; it does not start duplicate
builds. The checkpoint is owned by the worker PipelineRun for normal pruning. Existing
child builds have independent lifetimes. A new manual run intentionally starts fresh work.
Completed candidate reservations and proposal retries retain their established immutability.

The pipeline pushes only a proposal branch in the Release repository, creates/reuses its
active PR and stops. It never votes, enables auto-complete or merges. Configure Azure ocp
reviewer/approval policies; optional reviewer identity IDs stay in releasePreparation.reviewers.
Post-merge execution/approval verification, Test-based normal releases, hotfix/production
baseline handling and production/DR promotion remain separate work.

## Foundation-only preparation remains available

application-release-prepare still prepares a proposal from an already completed 3scale
publication without starting builds. With the grouped input format, disable backend and
frontend to use it. Existing legacy changes inputs for 3scale remain accepted. For combined
selections, use application-release-candidate; direct preparation rejects unbuilt applications.

The existing Git Secret needs Release ocp read, proposal branch/PR creation, source reads,
GitOps access already needed by child pipelines, and uvisa-versioning read/write. The new
namespaced coordinator role adds only get/create for PipelineRuns and ConfigMaps; it has
no patch/delete or cluster-wide permissions. No new scanner image or Secret is required.

The Azure repository is internal: this package supplies the input template and automation;
customer-side execution/push installs inputs on ocp. Local checks do not establish live
Azure permission, CA trust or cluster success. REST remains version 6.0, as in the existing
release PR implementation. See [Azure PR API](https://learn.microsoft.com/en-us/rest/api/azure/devops/git/pull-requests/create?view=azure-devops-rest-6.0)
and [Tekton PipelineRuns](https://tekton.dev/docs/pipelines/pipelineruns/).
