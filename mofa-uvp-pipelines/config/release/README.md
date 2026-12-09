# R2 release repository seed

Destination: existing Azure repository `UnifiedVisa-Releases`, branch `ocp`.
The repository/branch were supplied by the customer; remote access is not available
from the local development machine. No Azure repository content has been pushed here.

Copy the seed from the bastion after pulling `appdev/develop`. If the repository
is already checked out, use that checkout and preserve its existing content.
For a new checkout:

```bash
git clone --branch ocp \
  https://azuredevops.mofa.gov.sa/MOFA/UnifiedVisaPlatform/_git/UnifiedVisa-Releases \
  ~/UnifiedVisa-Releases
cd ~/UnifiedVisa-Releases
cp ~/appdev/mofa-uvp-pipelines/config/release/seed/release-inputs.yaml .
```

Merge the guidance from `seed/README.md` into the existing repository README.
Review the files, then commit only those changes. Do not overwrite an existing
release-inputs.yaml or README containing customer work.

The seed is an input draft for the next implementation stage, not an enforced
approval gate or completed V1.3 release pipeline. The standalone 3scale publishing
pipeline remains separate from release-manifest execution.
