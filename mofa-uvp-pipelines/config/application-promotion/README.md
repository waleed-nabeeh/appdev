# PROD and separate manual DR promotion

Normal and hotfix releases share the [approved release workflows](../release/README.md#release-workflow-quick-reference). A [hotfix](../release/README.md#hotfix-release) is built and validated in preprod first; PROD promotion consumes that completed RC without rebuilding.

Use the existing release-pipeline/devops Helm installation with
`config/application-build/values.yaml`. For an approved combined PROD release, use
[Release Prepare → approval/merge](../release/README.md#target-environment).
The release worker supplies the completed preprod RC's exact artifacts automatically.

For an independent manual promotion, start **application-backend-promotion** or
**application-frontend-promotion** in devops using service account pipeline:

| Input | Manual value |
| --- | --- |
| services | One or more comma-separated catalog services, or all |
| target-environment | prod, or dr for a separate manual DR promotion |
| sync-argocd | false for the current GitOps-only operation |
| gitops-commit | Leave empty to capture current preprod GitOps, or an approved full source GitOps SHA |
| approved-images | Leave empty for standalone use; the combined release supplies exact service=tag entries |
| approved-digests | Leave empty for standalone use; the combined release supplies corresponding digests |

Standalone runs do not independently provide the combined release's approval PR gate.
Use the release process when that gate and immutable product-release evidence are required.
Follow read-release-manifest → get-approved-artifacts → verify-image → update-gitops
→ argocd-sync. Check gitops-commit and deployment-status results for completion.

| Purpose | argocd branch | Backend file | Frontend file |
| --- | --- | --- | --- |
| Preprod source | pre-production | pre-production/apps/backend.yaml | pre-production/apps/frontend.yaml |
| PROD target | production | production/apps/backend.yaml | production/apps/frontend.yaml |
| Manual DR target | dr | dr/apps/backend.yaml | dr/apps/frontend.yaml |

All application definitions and files must already exist and be reviewed in Git.
Preprod keys are pre-*, PROD prod-* and DR dr-*. Missing entries, mismatched image
repositories, existing digest overrides or custom conflicting Application identities
fail clearly. The pipelines do not copy a preprod Application to create a PROD
Application, infer destinations, rewrite Secrets/Routes, remove digest pins or create
new target files. Application configuration is maintained directly in Git.
Version-record creation during builds remains intentional and is separate from
application configuration initialization.

Promotion reads the preprod source SHA and the selected target branch independently,
resolves image digests, verifies signatures, rechecks tag movement and updates only
selected existing image repository/tag fields. Valid SHA, RC and custom tags are
accepted. Existence/signature verification still applies; a tag name alone does not
prove an image is built. Source or target races fail rather than overwrite changes.
PROD and DR remain separate runs. Promotion never rebuilds an application.

With sync-argocd=false, success means GitOps update only. With true, the pipeline
uses the devops/pipeline Kubernetes ServiceAccount and configured get/patch rights
on named Applications in visa-argocd. No Argo user token is needed. It validates
root/source/permissions, syncs selected child Application CRs through the root at
the written Git commit, checks child image identities, then syncs/waits for child
health. Repository credentials and AppProject destinations remain prerequisites.
The prepared root Application examples under argocd/ are reviewed separately and
are not applied by the pipeline Helm upgrade.

Start one known-built service first, then expand selection. The configured PROD
root is production-uvisa-root-application; DR follows dr-uvisa-root-application and
still needs live confirmation. No root or environment is bootstrapped by promotion.

Git push or Argo failure does not automatically undo an earlier Git commit. Restore
prior image values through a reviewed GitOps change for application rollback.
Helm rollback restores pipeline resources only. Installed Argo/operator compatibility,
actual destinations/Secrets and live application health need platform validation.

Validation: ruby tests/promotion/validate.rb covers graph references and real local
Git branch/race cases; promotion.test.cjs, argocd.test.cjs and
no-initialization.test.cjs cover artifact checks and strict image-only updates.
