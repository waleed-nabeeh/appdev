# Starting release inputs

Start application-release-prepare in devops using service account pipeline. With
releasePreparation.initializeInputs=true it creates this selection directly in
UnifiedVisa-Releases/ocp as release-inputs.yaml if missing. Existing valid selections
are preserved. No parameters, manual Git commit, build, version reservation, PR or
deployment is required. Results expose the input path and commit.

The remaining text describes the retained combined PR workflow, available with
releasePreparation.initializeInputs=false.

# Automatic one-Prepare test input

With the current shared values, application-release-prepare automatically stages this
acl-service/admin-portal/3scale selection, runs the existing pipelines and commits the
input and combined release manifest to one PR. Only base-version=1.0.0 is entered in
the console. No manual copy/commit or separate Execute is required.

Existing release settings and unrelated input fields are preserved. For this fixed
trial the component selection is replaced by these three groups. The pipeline never
pushes directly to ocp or auto-merges the PR. All other GitOps/versioning commits are
made by the existing child pipelines; repositories cannot share one atomic Git commit.

Set releasePreparation.seedTestInputs=false later to use manually maintained ocp
selections. Argo is off; existing application unit-test concessions and Black Duck
license limitations remain. See config/release/README.md for scope and recovery.
