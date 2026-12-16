# Helm chart publication

For chart consumption in an application release, follow the [normal, hotfix and PROD release workflows](../release/README.md#release-workflow-quick-reference). Publishing a chart alone does not create a product release approval PR or deploy it.

Start `application-helm-chart-publish` to validate, package and publish one selected
Helm chart to Quay. It launches the existing `application-foundation-ci` pipeline
with the same console inputs and publication stages, followed by central artifact recording.

This follows design V1.3 section 9.2: clone, validate-chart, package-chart,
publish-chart. Configuration deployment remains separate under section 9.3.
This manual entry point does not implement an automatic approved/merged PR trigger.
Use a trusted branch containing reviewed and merged changes.

## Install

The launcher settings are included under `foundationCi.launcher` in the existing
`config/application-build/values.yaml`. No additional values file is needed.
The same file includes the 3scale settings:

```bash
helm upgrade --install release-pipeline ./pipelines/chart -n devops \
  -f config/application-build/values.yaml
```

The base chart leaves the launcher disabled; the application-build values enable
it. It adds only its Pipeline, Role and RoleBinding. Existing Pipeline definitions remain unchanged.
It reuses the already published tools image to launch a run. Actual chart work
uses the existing Git and Helm images from the Foundation CI pipeline.

## Run

In namespace `devops`, start `application-helm-chart-publish` with service account
`pipeline` (or the configured chart service account).

| Input | Meaning |
| --- | --- |
| source-url | HTTPS Git repository containing the chart, without credentials |
| source-revision | Branch containing the reviewed chart |
| chart-path | Chart directory relative to that repository, containing Chart.yaml |
| chart-version | Approved SemVer package version; choose an unused version |
| values-file | Optional repository-relative file for lint/render validation only |

There is no source-commit or mode input. The launcher creates a fresh PVC, binds
`git-credentials` and `registry-auth`, sets a 30-minute child timeout, and returns
the child name in the `pipeline-run` result. Follow that child for completion:
launcher success confirms creation only. Its outputs include the source SHA,
chart name/version, OCI reference and digest.

The existing worker changes the version only in its staging copy, preserving the
source chart and appVersion. Helm derives the registry repository from chart name
and the OCI tag from package version. Dependencies must already be vendored; the
pipeline does not download them. Configure Quay tag immutability and do not reuse
a published version for changed chart contents.

This pipeline runs generic Helm lint/render checks. It does not run 3scale's
source-owned tests/build gates; keep using `application-3scale-run` for that flow.
It performs no GitOps updates, Argo operations, application builds or deployments.

With `foundationVersioning.enabled` in the shared application-build values, the child
worker now finishes with `record-foundation`, writing the captured source commit,
chart version and OCI digest to `uvisa-versioning/master` under `foundation/charts/`.
The existing Git credentials need write access there. Follow the child worker through
this final stage. Console inputs and OCI publication stages are unchanged; this flow
does not update GitOps or deploy a chart. See
[Foundation records](../application-build/README-versioning.md#r2-foundation-records-10-december-2026).
