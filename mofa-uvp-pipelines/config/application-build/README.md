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
3 frontend portals, their launchers/fanouts/promotions, Keycloak and Foundation CI.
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

1. Define the actual source paths/project/Dockerfile in backend-services.json or
   frontend-services.json under pipelines/chart/files.
2. Enable its service name in the relevant selectedServices list in values.yaml.
3. Add and review its preprod/PROD/DR Application values in the actual GitOps files;
   confirm image repository, destination, runtime Secrets, Routes and chart version.
4. Confirm Quay/feed/source permissions and RHACS policy coverage. Extend named
   Argo Application permissions if promotion will synchronize it.
5. Validate Helm and run the single service before shared/multi-service tests.

Helm generates the catalog, lanes, workspaces and version result references. Do
not hand-edit rendered Tasks or introduce guessed deployment settings. Missing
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
Argo health, runtime Secrets or application flows. The handover review lists the
remaining security/operational findings; cleanup does not resolve those findings.
