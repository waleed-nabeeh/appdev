# PROD and separate manual DR promotion

Use the existing release-pipeline/devops Helm installation with
config/application-build/values.yaml. The two promotion pipelines expose exactly
services, target-environment (prod or dr) and sync-argocd (false by default).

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
new target files. All temporary preparation and initialization code has been removed.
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
