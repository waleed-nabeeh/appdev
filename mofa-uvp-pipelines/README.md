# MOFA Unified Visa Platform Pipelines

Helm chart and configuration for Unified Visa Platform CI/CD on Red Hat OpenShift
Pipelines, integrated with Azure DevOps, OpenShift GitOps, Quay, RHACS and RHTAS.

For end-to-end delivery, use the [release workflow quick reference](config/release/README.md#release-workflow-quick-reference):
[normal preprod release](config/release/README.md#normal-preprod-release),
[hotfix release](config/release/README.md#hotfix-release), and
[PROD promotion](config/release/README.md#target-environment).

## Repository structure

| Directory | Contents |
| --- | --- |
| pipelines/chart | Helm chart, Tekton resources and runtime scripts |
| config/application-build | MOFA values, build examples, NuGet configuration and operating guides |
| config/application-promotion | Promotion examples and Argo root Application configuration |
| config/3scale | 3scale validation, publication, promotion and prerequisites |
| config/release | Release selections and approved BE/FE/Foundation workflows |
| tests | Automated checks and application-value test fixtures |
| scripts | Repository validation commands |

Use `config/application-build/values.yaml` for the MOFA installation. The chart
name is `mofa-uvp-pipelines`; its Helm release is `release-pipeline` in namespace
`devops`. Keep this release name and namespace when upgrading an existing installation.

## Pipeline run guide

Start manual runs in OpenShift console → project **devops** → Pipelines → select
an entry below → Start, using service account **pipeline**. Use the shared
`config/application-build/values.yaml`. For launchers, follow the child name in the
`pipeline-run` or `build-pipeline-run` result; launcher success confirms creation only. 3scale PROD promotion completes directly in application-3scale-run.

| Pipeline | How to run / purpose | Detailed instructions |
| --- | --- | --- |
| application-backend-build | Manual entry: services, source-revision=preprod, selection-mode=manual; other defaults retained | [Application builds](config/application-build/README.md#deploy-and-run) |
| application-frontend-build | Manual entry: services, source-revision=preprod, selection-mode=manual; other defaults retained | [Application builds](config/application-build/README.md#deploy-and-run) |
| application-backend-build-fanout | Worker created by backend entry; follow its scan/build/sign/GitOps tasks | [Application builds](config/application-build/README.md#deploy-and-run) |
| application-frontend-build-fanout | Worker created by frontend entry; follow its scan/build/sign/GitOps tasks | [Application builds](config/application-build/README.md#deploy-and-run) |
| application-release-prepare | Preprod: normal base-version or hotfix branches and PROD baseline; PROD promotes a completed RC | [Release process](config/release/README.md) |
| application-release-run | Recovery entry: exact prepared RC or dated production release-version; merged approval required | [Release recovery](config/release/README.md#release-recovery) |
| application-release-run-workflow | Worker started by merge webhook or Run; not a separate manual release step | [Release process](config/release/README.md) |
| application-backend-promotion | Called by approved PROD release; standalone services/target-environment/sync-argocd also supported | [Promotion](config/application-promotion/README.md) |
| application-frontend-promotion | Called by approved PROD release; standalone services/target-environment/sync-argocd also supported | [Promotion](config/application-promotion/README.md) |
| application-3scale-run | Manual and release PROD entry: promotes the recorded preprod chart; dev/test/preprod starts CI | [3scale](config/3scale/README.md#install-and-validate) |
| application-3scale-ci | Worker for 3scale launcher and approved preprod release; follow its results | [3scale flow](config/3scale/README.md#flow) |
| application-helm-chart-publish | Manual entry: source-url/revision, chart-path/version, optional values-file | [Chart publication](config/helm-chart-publish/README.md#run) |
| application-foundation-ci | Worker created by chart publisher; validates/packages/publishes and records chart artifact | [Chart publication](config/helm-chart-publish/README.md) |
| application-keycloak-run | Manual entry: source-revision=keycloak-custom; image-tag optional | [Keycloak](config/application-build/README.md#keycloak-and-foundation-r2-use) |
| application-keycloak-build | Worker created by Keycloak entry; builds/scans/signs an image, without deployment | [Keycloak](config/application-build/README.md#keycloak-and-foundation-r2-use) |

For a combined release, use Prepare → independently approve/merge its PR → automatic
release worker. Preparation does not build or update GitOps. The selected components
come from the existing `UnifiedVisa-Releases/ocp/release-inputs.yaml`.
The installed release entries are Prepare, Run and Run Workflow.
Argo sync stays disabled; GitOps success is distinct from deployment health.

## Installed pipeline inventory

The shared values install exactly **15 Pipelines**. Manual entries, their workers,
and the release workflow have distinct responsibilities:

| Entry or caller | Required Pipeline(s) |
| --- | --- |
| Backend build | application-backend-build → application-backend-build-fanout |
| Frontend build | application-frontend-build → application-frontend-build-fanout |
| 3scale run | application-3scale-run → application-3scale-ci for dev/test/preprod; PROD runs directly |
| Chart publication | application-helm-chart-publish → application-foundation-ci |
| Keycloak image build | application-keycloak-run → application-keycloak-build |
| Release preparation | application-release-prepare creates the approval PR |
| Release merge or recovery entry | application-release-run-workflow executes; application-release-run is the recovery launcher |
| Approved BE/FE PROD promotion | application-backend-promotion and application-frontend-promotion |

Keep the workers: launchers and approved releases call them automatically.

The following superseded Pipeline names are not generated by this chart. If they
remain in the live namespace, review active runs and resource ownership before
removing the definitions:

- application-release-candidate
- application-release-candidate-workflow
- application-release-resume
- application-release-execute
- application-release-execute-workflow
- application-3scale-promotion
- application-3scale-prod
- application-coverity-server-check

Current release definitions are in release-prepare.yaml and release-run.yaml.
Shared Python component selection/build/evidence helpers remain in release_candidate.py;
that module does not define or start a Candidate Pipeline. PipelineRun history and
unrelated applications are outside this cleanup.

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

The shared values reuse the installed webhook Secret with
releaseLifecycle.triggers.credentials.create=false. No password argument is needed.
For first-time credential provisioning, use the documented secure Secret process
before installing these resources.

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

## Managing this chart through Argo CD

The bootstrap Application is [config/argocd/mofa-pipelines-application.yaml](config/argocd/mofa-pipelines-application.yaml).
It points to RedHat_HelmCharts/test-repo with the mofa-uvp-pipelines folder retained
at repository root, uses the visa-argocd namespace and infra-platforms AppProject,
and keeps synchronization manual. These settings match the customer installation
selection; confirm repository access and controller permissions before applying.
After publishing the package to that repository, apply from the package directory:

```bash
oc apply -f config/argocd/mofa-pipelines-application.yaml
```

Review the first diff and leave Prune unchecked for the initial manual sync.
The Application is outside the Helm templates and is bootstrapped separately.

Argo manages the pipeline installation here; the separate pipeline setting for
application Argo synchronization remains disabled. Publish the package with both
pipelines/chart and config/application-build/values.yaml; chart defaults alone do
not enable the customer configuration. Use these source settings:

| Argo setting | Value |
| --- | --- |
| Destination | Existing Hub cluster, namespace devops |
| Git path if this package is the repository root | pipelines/chart |
| Git path if the repository contains the package folder | mofa-uvp-pipelines/pipelines/chart |
| Helm release name | release-pipeline |
| Helm values file, relative to chart | ../../config/application-build/values.yaml |
| Initial sync | Manual; automated pruning and self-heal off during handoff |

Use the actual reviewed repository URL and revision when creating the Argo
Application. Keep the release name to preserve listener RoleBinding names and
other generated resource identities. Do not point Argo at the configuration
directory or raw templates as a plain YAML directory.

Before the first sync:

1. Finish active PipelineRuns. Retain the current Helm values, manifest and revision.
2. Confirm the Argo AppProject and controller can manage the rendered resources in
   devops and the named promotion Roles/RoleBindings in visa-argocd, plus the three
   cluster-scoped Trigger ClusterRoleBindings. The chart references the existing
   Tekton Trigger ClusterRoles; it does not install Operators or grant the Argo
   controller its own administrative permissions.
3. Confirm Pipelines/Triggers, OpenShift Routes and the served ExternalSecret API
   (currently external-secrets.io/v1) exist. Reuse the existing pipeline ServiceAccount,
   vault-backend SecretStore and credential Secrets. The six ExternalSecrets use
   Merge/Retain: their target Secrets must already exist. Existing webhook and
   Coverity Secrets remain separate; no credentials are committed to Git.
4. Preview the Argo diff. It should update the existing installation. It must not
   create PipelineRuns/TaskRuns/Jobs or replace the webhook/Coverity credential Secrets.
   The existing weekly PVC cleanup CronJob remains enabled.
5. Perform the first manual sync and check listeners, Routes, ExternalSecrets and
   pipeline definitions. Test a normal release afterward before enabling automated
   management according to the team's operating policy.

Argo uses Helm template rendering and cannot recover credentials through live
Helm lookup. Keep webhook credentials.create=false and coverity.credentials.create=false
for this handoff; the shared values are configured accordingly. A plain offline
render must succeed without credential files:

```bash
helm template release-pipeline ./pipelines/chart -n devops \
  -f config/application-build/values.yaml > /tmp/pipeline-manifests.yaml
```

If sync reports that the Argo application controller cannot patch resources in
devops, the platform administrator must authorize namespace management. Changing
AppProject membership does not grant Kubernetes ServiceAccount permissions.
For an Operator-managed Argo instance in visa-argocd, inspect existing ownership:

```bash
oc get namespace devops --show-labels
```

If the namespace has no other Argo owner, the administrator can configure it with:

```bash
oc label namespace devops argocd.argoproj.io/managed-by=visa-argocd
```

The GitOps Operator provisions namespace-management RBAC. Preserve any existing
different managed-by value until the platform owner approves the ownership change.
Refresh the Application and retry manual sync with Prune unchecked. Namespace
management does not grant cluster-scoped binding permissions; the three Trigger
ClusterRoleBindings require the controller's approved cluster-level access too.
See [Red Hat namespace management](https://docs.redhat.com/en/documentation/red_hat_openshift_gitops/1.20/html/multitenancy/multitenancy-support-in-gitops).

After Argo takes ownership, stop Helm upgrades/rollbacks for these same resources.
Do not run helm uninstall: it can delete the live installation. Keep Helm history
as a reference and use reviewed Git revisions for Argo rollback. Do not assign a
second Argo Application to resources already owned by another one. Live adoption,
controller permissions and CRD compatibility must be verified on the customer cluster.

## Operating configuration

| Setting | Configured value |
| --- | --- |
| Backend/frontend unit tests | Disabled |
| Webhook authentication | Enabled for application and release hooks; live Azure checks also enforced |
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
