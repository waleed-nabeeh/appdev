# MOFA Unified Visa Platform Pipelines

Helm chart and configuration for Unified Visa Platform CI/CD on Red Hat OpenShift
Pipelines, integrated with Azure DevOps, OpenShift GitOps, Quay, RHACS and RHTAS.

## Repository structure

| Directory | Contents |
| --- | --- |
| pipelines/chart | Helm chart, Tekton resources and runtime scripts |
| config/application-build | MOFA values, build examples, NuGet configuration and operating guides |
| config/application-promotion | Promotion examples and Argo root Application configuration |
| config/3scale | Opt-in R2 3scale validation/publication trial and prerequisites |
| config/release | ocp selections and combined BE/FE/Foundation trial instructions |
| tests | Automated checks and application-value test fixtures |
| scripts | Repository validation commands |

Use `config/application-build/values.yaml` for the MOFA installation. The chart
name is `mofa-uvp-pipelines`; its Helm release is `release-pipeline` in namespace
`devops`. Keep this release name and namespace when upgrading an existing installation.

## Pipelines

| Pipeline | Purpose |
| --- | --- |
| application-backend-build | Select backend services and launch their build |
| application-backend-build-fanout | Build, scan, gate, sign and publish selected backend services |
| application-frontend-build | Select frontend services and launch their build |
| application-frontend-build-fanout | Build, scan, gate, sign and publish selected frontend services |
| application-backend-promotion | Promote existing backend images to PROD or DR |
| application-frontend-promotion | Promote existing frontend images to PROD or DR |
| application-keycloak-build | Build, scan and sign the custom Keycloak image |
| application-foundation-ci | Validate, package and publish a selected Foundation Helm chart |
| application-3scale-ci | Opt-in source checks, OCI chart publication and branch-scoped 3scale GitOps updates |
| application-release-prepare | Start the selected BE/FE/3scale combined test and propose one approval manifest |
| application-release-candidate | Start selected BE, FE and 3scale work together from ocp inputs, then one approval PR |
| application-release-resume | Finish a failed coordinator using its retained checkpoint and existing component runs |
| application-release-candidate-workflow | Timed artifact-first trial worker; follow its results for the combined PR |
| application-release-execute | Start approved release execution using the merged PR number |
| application-release-execute-workflow | Verify approval, build approved application revisions and record preprod GitOps evidence |

For the current combined test, pull/upgrade and start `application-release-prepare`
with base-version 1.0.0. It stages acl-service, admin-portal and 3scale inputs automatically,
runs the selected pipelines and commits the input plus combined manifest in one PR.
No manual input commit or Execute run is needed. Versioning stays master; Argo stays off.
See [the automatic flow and run guide](config/release/README.md).

The enabled catalog contains 17 backend services and 3 frontend portals. A launcher
result identifies the child fanout run; follow that run for the actual build result.

## Repository and branch configuration

Repositories are under `https://azuredevops.mofa.gov.sa/MOFA/UnifiedVisaPlatform/_git/`.

| Purpose | Repository | Branch | Location |
| --- | --- | --- | --- |
| Backend source / PR target | UnifiedVisaPlatform.Backend | preprod | Backend service catalog paths |
| Frontend source / PR target | UnifiedVisaPlatform.Frontend | preprod | Frontend service catalog paths |
| Preprod GitOps | argocd | pre-production | pre-production/apps/backend.yaml and frontend.yaml |
| PROD GitOps | argocd | production | production/apps/backend.yaml and frontend.yaml |
| Manual DR GitOps | argocd | dr | dr/apps/backend.yaml and frontend.yaml |
| Version records | uvisa-versioning | master | environments/preprod/, foundation/, releases/ |
| Release inputs and manifest PRs | UnifiedVisa-Releases | ocp | release-inputs.yaml, releases/<candidate>/release.yaml |

Active conflict-free PR-created/source-updated events targeting preprod select
services through catalog paths. Shared-path changes select all enabled services.
This flow can update preprod before the PR is merged; reviewer approval is not
currently enforced by the dispatcher.

Promotion reuses existing images, resolves their digests, verifies signatures,
rechecks tag movement and updates selected image references. PROD and DR are
separate runs. Application entries and values files must already exist in Git;
the pipelines do not create deployment definitions or infer environment settings.
Version counters and records are created during builds as part of release versioning.

## Installation

Requirements include the OpenShift Pipelines/Triggers APIs, existing pipeline
Secrets, registry/feed access, RHACS/RHTAS services and the configured DMZ builder.
Argo synchronization additionally requires the configured roots, repository access,
AppProjects, destinations and named Application permissions.

Run from the repository root after active PipelineRuns finish:

```bash
helm lint ./pipelines/chart -f config/application-build/values.yaml
helm upgrade --install release-pipeline ./pipelines/chart -n devops \
  -f config/application-build/values.yaml
```

Verify the installation:

```bash
helm status release-pipeline -n devops
oc -n devops get pipelines
oc -n devops get externalsecrets
```

Record the existing Helm revision and retain its values/manifests before upgrades.
Do not create a second Helm release or overlapping Argo owner for the same resources.
For pipeline rollback use `helm rollback release-pipeline <revision> -n devops`.
Application rollback is a separate GitOps change; Helm rollback does not undo image
updates already committed to the application repository.

## Operating configuration

| Setting | Configured value |
| --- | --- |
| Backend/frontend unit tests | Disabled |
| Webhook authentication | Disabled; live PR identity/conflict checks enabled |
| DMZ registry TLS verification | Disabled |
| DMZ SSH host-key policy | accept-new |
| Keycloak policy-gate failure | Advisory |
| Promotion Argo synchronization | Optional; false by default |
| DMZ build slots | 14 shared slots across backend/frontend |

TLS verification and strict SSH host checking require the trusted registry CA and
verified host key. Test enforcement, webhook authentication, deployment approvals
and registry tag immutability must follow the agreed operating policy. Argo sync
set to false reports a GitOps update, not application health. Source/build arguments,
cluster destinations, runtime Secrets and Routes must match the target environment.

Pipeline credential values are stored outside Git and synchronized through the
existing Vault/ESO integration. Vault lifecycle, platform installation and image
mirroring are managed separately. Do not commit passwords, PATs, private keys,
Secret dumps or kubeconfig files.

## Service onboarding and operation

See [application builds](config/application-build/README.md) for the exact catalog
and values files needed to add a service, including backend/frontend examples.

- [Promotion](config/application-promotion/README.md)
- [Versioning](config/application-build/README-versioning.md)
- [DMZ build operation](config/application-build/README-dmz-build.md)
- [Network requirements](config/application-build/README-network-access.md)
- [Pipeline credential synchronization](config/application-build/README-vault-secrets.md)

## Tests

Repository checks require Helm 3, Ruby with its standard libraries and Node.js 24.
The YAML parser and its license are included; no npm installation is required.

```bash
ruby scripts/validate.rb
```

The tests cover graph references, parameters, workspaces, selection, versioning,
Git concurrency, signature/Argo control flow and strict image-only updates. Runtime
permissions, service-hook delivery, RHACS enforcement and application health require
separate testing in the target environment.
