# Initial component selection

The existing `UnifiedVisa-Releases/ocp/release-inputs.yaml` is the selection source
for application-release-prepare. This sample selects ACL, admin-portal and 3scale.
Current shared values preserve that file rather than replacing the selection.

Start Prepare with base-version, review and merge its versioned release.yaml PR
into ocp. The configured merge webhook then starts the approved release automatically.
See [the current release flow](../README.md). No manual input copy is required
when the previously prepared input already exists on ocp.
