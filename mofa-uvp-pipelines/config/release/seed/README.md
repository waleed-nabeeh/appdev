# UnifiedVisa-Releases initial trial

Branch: `ocp`. Inputs initially select the confirmed 3scale Foundation component only.
`application-release-prepare` captures successful Foundation records automatically,
reserves `X.Y.Z-rc.N`, and proposes `releases/<candidate>/release.yaml` through an Azure
PR. No manual source commit, chart digest or GitOps commit is needed in the input file.
The operator supplies the agreed product `base-version` when starting preparation.

`initialBaseline: true` explicitly declares the initial trial, not a production delta.
Set `databaseDependency` from release requirements; tracked SQL files also set the
manifest's generated dependency flag. Database execution remains outside the pipeline.

If only README exists, preparation adds these seed inputs to the proposal itself.
Existing input files are read and preserved, and must conform to this initial schema.
The manifest is a proposal until reviewed and merged; this pipeline never approves,
merges, builds applications, updates GitOps or deploys anything.

BE/FE selection, production-delta handling, hotfix preparation, merged-approval execution
and production/DR promotion are not enabled in this increment. Normal application
release branches must ultimately use confirmed Test mappings from design V1.3.

Never store credentials or SQL containing secrets here. Keep the `ocp-preprod` GitOps
trial branch unwatched by live automated Argo Applications while testing.
