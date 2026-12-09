# UnifiedVisa-Releases

Working branch for the R2 trial: `ocp`.

`release-inputs.yaml` is the initial release input draft, starting with 3scale.
It is not an approved manifest and does not launch builds or deployments.
The release-manifest preparation, Azure approval verification, execution and
promotion pipelines are still to be implemented and validated.

## Fill the first trial input

1. Run the standalone 3scale Foundation pipeline against source `dev` and GitOps
   `ocp-preprod` with Argo integration disabled.
2. After a successful publication, take chart version/digest and source commit from
   `envs/preprod/release.yaml` on that GitOps branch. Record the exact resulting
   GitOps commit under `configuration.commit`.
3. Fill `release.baseVersion` from the agreed product release baseline. Do not
   reset counters or guess a production version.
4. Set `databaseDependency` only from the actual release input. Database execution
   and verification remain external to these pipelines.
5. Confirm the backend/frontend Test branches before adding application changes.
   Current standalone application builds using preprod do not establish that mapping.

## Required V1.3 flow

Release preparation must capture exact source/configuration commits, compare the
selected changes with the production baseline, reserve the release-candidate
version, and create a manifest approval PR targeting `ocp`. Execution must verify
approval and merge at the specified revision before starting release builds.

Foundation charts are published before release preparation. Release execution and
promotion reuse their approved versions and digests without repackaging. Promotion
reuses the application image digests validated in preprod. Environment-specific
values remain environment-specific. Production approval and DR are separate steps.

The initial 3scale GitOps branch is an isolated trial and must not be watched by
any live Argo Application. Disabling sync in the pipeline does not disable an
existing Application's automated sync policy.

No credentials or database scripts containing secrets belong in this repository.
