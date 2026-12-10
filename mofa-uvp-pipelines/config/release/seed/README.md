# Current one-Prepare test input

This release-inputs.yaml selects acl-service, admin-portal and 3scale. Commit it to
UnifiedVisa-Releases/ocp, then start application-release-prepare with base-version
1.0.0. Follow its child worker through real builds/validation, GitOps records and one
combined PR. No Execute run, manual SHA, artifact digest or mode is needed.

The current Prepare runs the existing artifact-first coordinator. Current build gates
are retained, including the temporarily disabled application unit tests; 3scale tests
remain enabled. Black Duck analysis is still blocked by its license. Argo stays off.

---

# Release inputs — ocp

Edit release-inputs.yaml on UnifiedVisa-Releases/ocp. Enable backend, frontend and/or
Foundation; list only the desired services/components. Keep initialBaseline true for
this trial and declare database dependencies. No manual SHA/tag/digest is entered here.

Preferred approval-first flow:
1. Publish the selected Foundation chart/configuration using its existing pipeline.
2. Start application-release-prepare with product base-version X.Y.Z.
3. Review and merge the generated release manifest PR with required Azure approval policies.
4. Start application-release-execute with its PR number; follow the worker through actual
   BE/FE builds, existing GitOps updates and versioning execution evidence.

Versioning stays on master; Release inputs/PRs stay on ocp. The product manifest owns
the approved sources and Foundation references; actual BE/FE digests are written after
builds to versioning's execution record, linked to that immutable approved manifest.

The separate application-release-candidate entry retains the earlier artifact-first trial.
Argo sync is disabled and production/DR orchestration is not enabled. SQL execution is
external. Never commit credentials or SQL containing secrets here. Refer to appdev's
config/release/README.md for policies, permissions, branch mappings and recovery limits.
