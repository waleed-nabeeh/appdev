# MOFA Unified Visa Platform Pipelines

Standalone Helm source for MOFA Unified Visa Platform application CI/CD on
Red Hat OpenShift Pipelines. Prepared for Azure DevOps review from appdev commit
`79fe1e7`; see `SOURCE.json` for provenance. The chart is named
`mofa-uvp-pipelines`. Its resource definitions, scripts and customer configuration
are preserved; the existing Helm release name remains **release-pipeline** in
namespace **devops**.

## Repository layout

| Directory | Purpose |
| --- | --- |
| pipelines/chart | Helm chart, Tekton resources and embedded scripts |
| config/application-build | Active customer values, manual run examples, NuGet configuration and operating guides |
| config/application-promotion | Promotion guide, reviewed root Application examples and environment reference values |
| tests/fixtures/application-values | Historical application-value fixtures used only by tests |
| tests | Application, promotion, Vault/ESO, cleanup, Keycloak and Foundation checks |
| scripts | Standalone validation and optional comparison with the source checkout |

Use **config/application-build/values.yaml** for the MOFA installation.
The chart defaults and other example values are not a replacement for this file.
No credentials, copied Secret values or Kubernetes login configuration are included.
Git repository access, feed access and registry access use the existing Secret
names; the six pipeline Secrets are synchronized from Vault through ESO.

## Installed pipelines

- application-backend-build and application-backend-build-fanout
- application-frontend-build and application-frontend-build-fanout
- application-backend-promotion and application-frontend-promotion
- application-keycloak-build (R2 use)
- application-foundation-ci (R2 use)

All 17 backend services and 3 frontend portals are enabled. Legacy validation,
release and DMZ smoke pipelines are disabled. Their unrelated source templates and scripts have been removed; the active customer
rendering contains eight Pipelines.
Temporary environment/application preparation and all automatic Application/file
initialization code are removed, including initial-image builds inside promotion. Shared Tasks required by active pipelines
remain installed. This repository does not implement R2 release-manifest approval
or automatic release-branch orchestration.


## Handover cleanup

Only existing Application definitions may be updated. Missing preprod/PROD/DR
entries or files must be created through a separately reviewed GitOps change.
Normal builds/promotions do not infer application deployment settings or remove
digest pins. Version counters/records still initialize as designed; Vault/ESO
synchronization is retained. One-time Vault migration, image-copy references,
preparation tooling and unused legacy pipelines/Tasks are outside this handover.
The cleanup comparison script permits only the documented initialization/code
changes and removal of the unused backend-gitops-base Task; it is no longer a
claim of byte-identical rendering against the earlier source.

## Branch and repository mapping

All repositories are under `https://azuredevops.mofa.gov.sa/MOFA/UnifiedVisaPlatform/_git/`.

| Purpose | Repository | Branch | Path |
| --- | --- | --- | --- |
| Backend source / PR target | UnifiedVisaPlatform.Backend | preprod | Catalog-defined paths |
| Frontend source / PR target | UnifiedVisaPlatform.Frontend | preprod | Catalog-defined paths |
| Preprod GitOps | argocd | pre-production | pre-production/apps/backend.yaml and frontend.yaml |
| PROD GitOps | argocd | production | production/apps/backend.yaml and frontend.yaml |
| Separate manual DR | argocd | dr | dr/apps/backend.yaml and frontend.yaml |
| Pipeline version records | uvisa-versioning | master | environments/preprod/ |

DR naming follows the configured pattern and needs live confirmation. PR-created
and source-updated events target `preprod`; the dispatcher verifies the live PR
and conflict status. Active clean PRs may deploy before merge; reviewer approval
is not enforced. Shared paths select all enabled services; changes across service
folders select all affected services. Azure service hooks must use the existing
backend/frontend webhook Routes in the actual source repositories.

Promotion accepts existing valid RC, SHA or custom image tags. It resolves their
digests, verifies signatures, rechecks tag movement and updates only selected
services in one selected target environment. PROD and DR are separate runs.
Argo sync is optional and defaults to false. GitOps update success alone does not
prove deployed application health.

## Validate and apply

Requirements: Helm 3 compatible with the existing installation, Ruby with its
standard libraries, and Node.js 24 for JS tests.
No npm install is required; the vendored YAML parser and its license are included.

```bash
ruby scripts/validate.rb
```

Run from the repository root. For a source-checkout comparison:

```bash
ruby scripts/check-parity.rb /path/to/original/appdev
```

Apply after active PipelineRuns finish. Record the current Helm revision and save
its values/manifests before switching source locations:

```bash
helm history release-pipeline -n devops
helm get values release-pipeline -n devops -a > /tmp/mofa-pipeline-values-before.yaml
helm get manifest release-pipeline -n devops > /tmp/mofa-pipeline-manifest-before.yaml

helm lint ./pipelines/chart -f config/application-build/values.yaml
helm upgrade --install release-pipeline ./pipelines/chart -n devops \
  -f config/application-build/values.yaml
```

**Keep the release name and namespace above.** Do not install a second competing
release or use force/take-ownership flags for this relocation. Pipeline resource
names, Secret names, RBAC, repository mappings, image versions and trigger Routes
are unchanged by the source separation. No cluster changes were made during the
export. Separately applied legacy objects are not automatically removed by moving
this repository.

For rollback use `helm rollback release-pipeline <previous-revision> -n devops`.
Helm rollback restores pipeline resources, not Git commits or deployed image tags;
application rollback is a separate reviewed GitOps change.

## Review notes and remaining work

See the [handover review](docs/HANDOVER-REVIEW.md) for prioritized findings, evidence,
acceptance checks and live-validation limits. Portability is verified; production
acceptance remains subject to those open items.

This export preserves the existing configuration rather than silently changing
runtime behavior. Review these retained settings before production handover:

- Frontend/backend unit tests are disabled in customer values.
- Webhook authentication is disabled; live PR checks do not replace authentication.
- DMZ registry TLS verification is false and SSH host-key policy is accept-new.
- Keycloak security-gate failure is currently advisory.
- The signing client is downloaded from the internal RHTAS HTTP service.
- Superseded-run cancellation remains pending (assessment G11).
- One DMZ VM provides 14 shared slots for both scopes; 17 enabled services can queue.
- Helm installs the pipeline CRs; continuous Argo management of this chart is not
  established by this export. Avoid overlapping ownership if GitOps adoption follows.
- Argo root/destination, application Secrets, runtime health and Azure permissions
  require live validation. No production runtime readiness is claimed from local tests.

Detailed operating guides are under `config/application-build` and
`config/application-promotion`. Historical transfer instructions may
mention the earlier appdev checkout; use this README and active customer values
as the entry point for this repository. Reference deployment values are fixtures,
not an instruction to overwrite current application settings.

## Location and publishing

This directory is included in the `appdev` repository on branch `develop`.
It contains no nested `.git` directory or submodule. After pulling appdev, run
installation and validation commands from `mofa-uvp-pipelines/`:

```bash
cd mofa-uvp-pipelines
helm lint ./pipelines/chart -f config/application-build/values.yaml
```

The directory can also be copied into a dedicated MOFA Azure repository later.
Keep all files and relative paths together. Use the approved Azure repository URL
and the normal MOFA review process. No Azure push, service-hook update or cluster
deployment is performed by including this directory in appdev.
