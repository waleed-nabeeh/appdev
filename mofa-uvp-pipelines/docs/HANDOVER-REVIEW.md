# MOFA UVP pipeline handover review

Reviewed 1 December 2026 against the current files in this repository. This is a
source/configuration review with local execution, not a live cluster assessment.
The directory can be copied independently into an Azure repository. That portability
must not be interpreted as closure of the findings below or production acceptance.
No runtime changes were made as part of this review.

## Findings, ordered by priority

### H01 — Critical: temporary DMZ trust bypasses remain enabled

Evidence: `config/application-build/values.yaml` sets `remoteBuild.tlsVerify: false`
and `remoteBuild.hostKeyPolicy: accept-new`. `files/dmz-build-client.sh` creates an
empty per-run known_hosts file when no verified file is supplied. A new connection
can therefore trust a different host each run; registry certificate verification
is bypassed on build/push. Registry, package and SSH credentials cross this boundary.

Action: obtain the verified SSH host key and registry trust chain, populate the
existing Secret/VM trust configuration, then switch to strict SSH and TLS verification.
Acceptance: valid trust succeeds; incorrect host key and untrusted registry certificate
fail before sending build credentials. Requires the platform team and live testing.

### H02 — Critical: unmerged PR code can update shared preprod and read build credentials

Evidence: the two PR listeners accept active conflict-free PR-created/source-updated
events into preprod, and the fanouts publish GitOps after success. Reviewer votes,
draft state and merge completion are not enforced. The DMZ NuGet credential mount
contains credentials derived from the same Git Secret used for API/GitOps access.
A source-controlled Dockerfile/build can read package credentials mounted into RUN
steps. Secret synchronization and log masking do not isolate those credentials.

Action: agree and enforce the approval/deployment boundary; separate read-only
source/feed credentials from GitOps/versioning write credentials and restrict which
code can execute with privileged credentials. Acceptance: an unapproved PR cannot
alter shared deployment state or access production-capable write credentials.

### H03 — High: webhook authentication is disabled

Evidence: both `dispatch.triggers.authRequired` values are false. The live Azure PR
check mitigates forged commit inputs but does not authenticate the webhook sender.

Action: configure the supported authenticated webhook path and matching Azure hooks.
Acceptance: missing/incorrect authentication is rejected; valid events still pass
repo/branch/PR/conflict checks. Confirm installed Triggers compatibility first.

### H04 — High: disabled tests and no integrated SAST/quality gate

Evidence: backend/frontend testsEnabled are false. Frontend allowTestFailure is true,
so simply enabling frontend tests would still make their failures advisory. The
active fanout has scan/policy/sign stages, but no source SAST or quality stage.

Action: restore tests and the agreed blocking failure policy after application-team
fixes; agree SAST scope and implementation. Acceptance: deliberately failing backend
and frontend tests block GitOps; source-quality failures block where required.

### H05 — High: application initialization is still active after preparation removal

Evidence: both `dispatch.gitops.initializeApplications` flags remain true even though
prepareApplicationValues and prepareEnvironmentFiles are false. In
`pipelines/chart/files/backend-gitops-update.js`, missing Applications can be copied
from application-defaults.yaml, image repositories normalized and existing digest
pins removed after a successful build. In `application-promotion.js`, a missing
target Application can be synthesized from preprod using environmentMappings.

Impact: normal image updates can still introduce deployment configuration using
assumed routes, namespaces, cluster aliases, ports, mounts and Secret references.
Removal of the visible preparation Task did not remove this independent behavior.

Action: after all real application definitions are reviewed and present, consider
setting both initialization flags false through a separately tested change. Until
then document and approve this behavior explicitly. Acceptance: an ordinary update
changes selected images only; a missing application fails clearly instead of creating
an unreviewed production definition. This review does not disable the flags.

### H06 — High: verified digest is not persisted as the deployment identity

Evidence: promotion resolves and verifies sha256 digests and rechecks tag movement,
but `application-promotion.js` writes repository and tag to GitOps. The build updater
also writes a tag and, with initialization enabled, removes an existing digest pin.

Impact: a tag can move after the last verification and before a later image pull.
Allowing legacy/custom tags is supported as requested, but naming does not ensure
immutability. Action: enforce registry tag immutability or implement end-to-end
chart-supported digest pinning, including Argo checks. Acceptance: changing a tag
cannot cause deployment of an image different from the verified artifact.

### H07 — High: production approval and permissions need explicit acceptance

Evidence: promotion can be manually started and reads current preprod values. It
verifies image signatures but does not consume an approved R2 release manifest or
prove a reviewer approved that exact service/version set. The pipeline ServiceAccount
has get/patch on named Argo Applications; patch is not limited to the operation field.

Action: verify who can run promotion and use its ServiceAccount, define the approval
record, and review Git/Argo permissions. Live user RBAC was not inspected; this report
does not assert that every developer currently has production access. Acceptance:
unauthorized users cannot initiate or alter a production deployment.

### H08 — High: superseded-build coordination remains incomplete (assessment G11)

Evidence: live PR validation occurs before dispatch. New pushes do not cancel older
fanouts; final stale-version/file-conflict rejection can happen after build/scan/sign.
There is no complete failed-run version-reservation reconciliation path.

Action: implement agreed supersession and per-service publication coordination,
plus final status handling for failed/abandoned reservations. Acceptance: a newer PR
revision supersedes older work without stale publication or uncontrolled resource use;
independent services can complete without overwriting each other.

### H09 — Medium: no final Azure DevOps build feedback

The launcher reports child-run creation; the fanout's final result is not posted as
an Azure PR status. Operators must inspect the child run. Add pending/final status
reporting tied to the actual source SHA and build, including failure/cancellation.

### H10 — Medium: policy and signing guarantees need end-to-end evidence

Application image checks depend on the actual RHACS build enforcement policies,
which were not available. Keycloak allowSecurityGateFailure remains true. Signing
uses one pipeline ServiceAccount identity; provenance/SBOM attestations are absent.
The cosign client is downloaded over internal HTTP without an explicit pinned
checksum. Agree scope, make required gates blocking, pin the trusted client and
run a negative security test. No cryptographic/FIPS compliance claim is established.

### H11 — Medium: storage and state retention are incomplete

The weekly PVC cleaner is enabled in source; live suspension and successful runs
were not checked. It conservatively covers labeled fanout-owned PVCs only, skips
absent owners/active pods and does not remove all historical legacy PVCs, prune
PipelineRuns/TaskRuns, or prune DMZ slot caches. Version state grows and the adapter
rejects a document at 1 MiB. Define retention, capacity thresholds and an operational
archive/cleanup procedure. Do not force-remove PVC finalizers as a routine fix.

### H12 — Medium: new repository mappings still require live validation

Source repos/branch and GitOps branches are configured correctly against the supplied
screenshots. Local tests cannot prove all 17 actual branch Dockerfiles build, all
20 live application entries exist, feed/Quay/PAT permissions are sufficient, service
hooks moved to the real repositories, or Argo roots load the files. DR mappings and
PROD runtime values include assumptions. Both build arguments remain dev; validate
backend certificate selection and frontend compiled endpoints for intended runtime.
Argo sync defaults false, so successful promotion may mean GitOps-only completion.

Acceptance: single-service, multi-service, shared-path and conflict PR tests; all
17 backend/3 frontend builds; selected-service PROD sync/health test; separate DR
exercise; documented namespaces, Routes, Secrets and cluster destinations.

### H13 — Medium: chart GitOps ownership and reproducible publication remain pending

The chart is Helm-installed; copying it into Azure does not configure an Argo
Application to reconcile pipeline CRs. No repository CI file validates chart changes
automatically. Chart version remains 0.1.0 across the inherited revisions and several
execution images use mutable tags. Establish review/validation automation, compatible
OpenShift/Pipelines/GitOps/ESO version inventory and a chart version/publication policy.
Do not add a second competing Helm release or Argo owner during migration.

### H14 — Low: three documentation links are not self-contained

`config/application-build/README.md` contains two links, and README-network-access.md
one link, to `../../tools/image-copy/README.md`; that tool directory is not in this
repository. Supply the approved platform image-mirroring guide or replace those
links before polished handover. Runtime chart rendering is not affected.

### H15 — Operational: Vault/PAT lifecycle and builder availability

The service-account-owned PAT is a user-confirmed improvement and Vault/ESO wiring
is configured. Expiry/rotation still needs an owner. The recent manual-unseal incident
shows the need for an unseal/recovery runbook and health monitoring; auto-unseal is
an architecture/platform decision, not something supplied by this chart. One DMZ
builder remains a single point of failure. Confirm actual available disk capacity
and an escalation owner before full parallel build testing.

## Scope distinction

All 17 backend catalog lanes, three frontend lanes, shared-path/multi-service
selection, repository migration, separate PROD/DR promotion and the disabled
preparation graph are present in source. This does not establish all three original
blockers closed: live service coverage needs evidence, automatic release/* strategy
remains R2 scope, and superseded-build handling remains open. Do not represent the
preprod-branch interim agreement as implemented release-manifest orchestration.

## Validation executed for this review

- Helm lint passed; source/new chart render comparison remained identical: 86 resources,
  including eight Pipelines, using release-pipeline/devops.
- Ruby checks passed for application graph, versioning, ESO, PVC cleanup, promotion,
  actual local Git race/cross-branch scenarios, Keycloak and Foundation.
- Python synthetic-secret migration checks passed.
- Eight JavaScript suites passed through the available Node runtime: fanout,
  PR selection, versioning, cleanup, promotion, Argo, preparation and onboarding.
- `ruby scripts/validate.rb` reached its Node CLI prerequisite and exited nonzero
  because no Node executable is on this host's shell PATH. It was not a full script
  pass; the JS suites were run separately. Reviewers need Node.js 24 to run it as-is.
- Three unresolved Markdown link occurrences were found. No customer cluster,
  Azure repository permissions, policies or application health was accessed.

## Handover decision

Suitable for source inspection and controlled preprod validation with the open items
above. Not an unconditional production-readiness sign-off. Prioritize H01-H08 and
agree owners, dependencies, exceptions and acceptance evidence before final handover.
Prepare the copy from appdev/mofa-uvp-pipelines (which has no nested Git directory),
not from the older sibling checkout that contains its own local Git history.

## Official references

- [Red Hat OpenShift Pipelines security](https://docs.redhat.com/en/documentation/red_hat_openshift_pipelines/1.21/pdf/securing_openshift_pipelines/Red_Hat_OpenShift_Pipelines-1.21-Securing_OpenShift_Pipelines-en-US.pdf) — credential/access principles; installed version still needs confirmation.
- [Tekton interceptors](https://tekton.dev/docs/triggers/interceptors/) and [CEL secret comparison](https://tekton.dev/docs/triggers/cel_expressions/) — authenticated event filtering capabilities; verify the installed Triggers version.
- [Argo CD automated sync](https://argo-cd.readthedocs.io/en/stable/user-guide/auto_sync/) — Git reconciliation and deployment behavior are distinct from a CI Git push.
