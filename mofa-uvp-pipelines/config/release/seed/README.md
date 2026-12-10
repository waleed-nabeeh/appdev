# Release inputs — ocp

Edit release-inputs.yaml on UnifiedVisa-Releases/ocp. Three sections select backend
services, frontend portals and the 3scale Foundation component. enabled false skips a
section; only explicitly listed services are built. Keep initialBaseline true for this
trial. Declare databaseDependency when external database work is required.

Start application-release-candidate once with the agreed product base-version X.Y.Z.
The coordinator captures BE/FE preprod and 3scale dev revisions, starts selected work
in parallel, waits for actual successful builds and creates one approval PR containing
releases/X.Y.Z-rc.N/release.yaml. No manual SHA/digest/tag entries are needed here.

The existing pipelines retain their configured GitOps updates before that PR. This
is the agreed artifact-first trial, not an approval-before-deployment gate. 3scale
Argo integration remains disabled. Post-merge execution and production/DR promotion
are not implemented by this trial.

Do not change ocp or Helm-upgrade the shared configuration during an active run.
Never store credentials or SQL containing secrets in the Release repository.
See the appdev config/release README for installation, branch mappings and run results.
