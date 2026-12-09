# Application pipelines

Install Helm chart `pipelines/chart` as release `release-pipeline` in namespace
`devops`, using this directory's values.yaml. Keep all relative paths together.

## Active configuration

| Purpose | Repository | Branch | Path |
| --- | --- | --- | --- |
| Backend source / PR target | UnifiedVisaPlatform.Backend | preprod | backend service catalog |
| Frontend source / PR target | UnifiedVisaPlatform.Frontend | preprod | frontend service catalog |
| Preprod GitOps | argocd | pre-production | pre-production/apps/backend.yaml and frontend.yaml |
| PROD GitOps | argocd | production | production/apps/backend.yaml and frontend.yaml |
| Manual DR GitOps | argocd | dr | dr/apps/backend.yaml and frontend.yaml |
| Version records | uvisa-versioning | master | environments/preprod/ |

All repository URLs are set in values.yaml. The chart enables 17 backend services,
3 frontend portals, their launchers/fanouts/promotions, Keycloak, Foundation CI,
generic Helm chart publication, and the 3scale pipeline/launcher. All customer
installation settings are in this directory's `values.yaml`; no separate 3scale
or chart-publishing values overlay is needed.
Image build/push runs on the configured DMZ VM; scan, gate, sign and GitOps work
remain in OpenShift. Both build arguments remain dev. Tests are disabled in the
current customer configuration; changing source branch does not change build args.

The backend catalog includes gateway-service, payment-service and authserver-service.
Gateway source is under gateways/web; its GitOps keys remain pre-gateway-service,
prod-gateway-service and dr-gateway-service. Directory and Application names differ.

## Deploy and run

```bash
helm lint ./pipelines/chart -f config/application-build/values.yaml
helm upgrade --install release-pipeline ./pipelines/chart -n devops \
  -f config/application-build/values.yaml
```

Apply after active runs finish. Keep the same Helm release/namespace. From the
OpenShift console start application-backend-build or application-frontend-build:

```text
services: all (or comma-separated enabled services)
source-revision: preprod
selection-mode: manual
image-tag: empty
```

Follow the reported *-build-fanout-* run, not just the launcher result. Successful
selected lanes complete build, RHACS scan/policy gate and RHTAS signing before
GitOps tags and version completion are published. Existing application configuration
is required; the pipeline never creates a missing Application or target file.
Unexpected repositories or digest pins fail rather than being rewritten.

For PR mode configure Azure hooks in the actual source repositories, targeting
preprod. Created/source-updated active clean PRs build affected services; shared
paths rebuild all enabled services. Conflict checks use the live Azure API.
This remains an open-PR/preprod flow, not R2 release-manifest orchestration.

## Add a service

### Exact files to change for pipeline inclusion

A new service requires changes in two files, relative to this repository root:

| Scope | Service definition | Enablement |
| --- | --- | --- |
| Backend | `pipelines/chart/files/backend-services.json` | `backendBuild.selectedServices` in `config/application-build/values.yaml` |
| Frontend | `pipelines/chart/files/frontend-services.json` | `frontendRelease.selectedServices` in `config/application-build/values.yaml` |

If the service already exists in the catalog, only append its name to the enabled
list in values.yaml. Preserve all existing entries. Changes take effect after a
Helm upgrade, not merely after committing the files.

For a new backend service, append an object to the catalog JSON array:

```json
{
  "name": "new-service",
  "project": "services/new/MOFA.New/MOFA.New.csproj",
  "containerfile": "services/new/MOFA.New/Dockerfile",
  "context": ".",
  "paths": ["services/new/"]
}
```

Replace the example with the actual source layout. `paths` determines which PR
file changes select this service; `containerfile` and `context` determine the image
build. Keep valid JSON commas between objects. For frontend, follow an existing
portal entry: `project` is the frontend build project name, not a .csproj path.

Append the matching name to the existing values list:

```yaml
backendBuild:
  selectedServices:
    # Retain all existing service names, then append:
    - new-service
```

For frontend use the existing `frontendRelease.selectedServices` list instead.
Do not replace the full list with this illustrative snippet.

Helm generates the dispatch catalog, clone/build/scan/gate/sign lanes, optional test
lanes, workspaces, version result declarations and default service lists. **Do not
edit Task or Pipeline templates or rendered OpenShift objects for each service.**
The existing scope webhook discovers the service through its catalog paths; a new
webhook is not needed for another service in the same source repository.

From the repository root:

```bash
helm lint ./pipelines/chart -f config/application-build/values.yaml
helm upgrade --install release-pipeline ./pipelines/chart -n devops \
  -f config/application-build/values.yaml
```

Start `application-backend-build` (or `application-frontend-build`) with only the
new service selected, source-revision=preprod and selection-mode=manual. Leave
image-tag empty. Follow the reported child fanout run, then test PR path detection.

### Separate deployment prerequisites

Pipeline inclusion does not create deployment configuration. Add and review the
service's Application entries in the actual argocd repository before building or
promoting: preprod branch pre-production under pre-production/apps/, PROD branch
production under production/apps/, and DR branch dr under dr/apps/, as required.
Use the scope's backend.yaml or frontend.yaml and the established pre-/prod-/dr-
Application naming. Confirm image repository, destination, runtime Secrets, Routes,
resources, chart version, registry/feed/source access and RHACS policy coverage.

If promotion will sync Argo, append the PROD/DR Application names to the existing
`applicationPromotion.argo.permissions[].applications` list in the same values.yaml.
No extra pipeline template file is required for this permission change. Missing
application entries fail clearly; there is no automatic onboarding/preparation.

## Credentials and dependencies

Existing Secret names are git-credentials, registry-auth, npm-auth, rhacs-auth,
pipeline-proxy and dmz-build-ssh. See [credential synchronization](README-vault-secrets.md).
The NuGet.Config file is credential-free and belongs in the backend source checkout.
The DMZ runner supplies per-job NuGet credentials using the existing Git Secret;
it does not require Dockerfile edits. Maintain the approved package sources/proxy
bypass and feed permissions. Credential separation remains a security review item.

See [DMZ operation](README-dmz-build.md), [network dependencies](README-network-access.md),
[versioning](README-versioning.md) and [promotion](../application-promotion/README.md).
Platform installation, image mirroring, Vault lifecycle and one-time credential
migration are not part of this pipeline chart's operations.

## Keycloak and Foundation (R2 use)

For a simple manual Helm chart publication run, start
**Pipelines → application-helm-chart-publish → Start** in `devops` using service
account `pipeline`. Enter `source-url`, `source-revision`, `chart-path`,
`chart-version`, and optionally `values-file`. The existing values file enables
this launcher under `foundationCi.launcher`; no extra Helm overlay is needed.
It automatically binds the Git/registry Secrets and a fresh workspace, then runs
clone → validate → package → publish through the existing Foundation CI worker.
Follow the child PipelineRun shown in its `pipeline-run` result for completion.
There is no mode or commit input, and it performs no GitOps/Argo operations.
See [chart publishing instructions](../helm-chart-publish/README.md).

application-keycloak-build validates existing provider/JDBC inputs, builds a
candidate image, scans/gates, publishes the final digest and signs it. It does not
install or deploy Keycloak. Keycloak policy failures are currently advisory through
allowSecurityGateFailure=true; restore blocking enforcement when approved.

application-foundation-ci validates/packages/publishes one selected Helm chart to
OCI. Dependencies must be available/vendored. It does not install infrastructure or
orchestrate releases. Its configured repository is still RedHat_HelmCharts/dev until
a separately reviewed Foundation source mapping is supplied. Required base images,
CLI images and registries must already be provisioned by the platform owner.

## Verification

Run `ruby scripts/validate.rb` from the repository root with the documented tool
prerequisites. Local checks cannot establish live Azure hooks, registry policies,
Argo health, runtime Secrets or application flows; verify these in the target
environment after installation.
