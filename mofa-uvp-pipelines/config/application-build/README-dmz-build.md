# DMZ build and unit test operation

The active frontend/backend pipelines use unit-test-dmz and build-image-dmz.
Unit tests and image build/push execute on the VM through encrypted SSH; TLS is
not part of the SSH protocol. Source selection, scanning, image security gating,
signing, GitOps and version records remain on OpenShift.

The configured build account uses rootless Podman with isolated per-slot
storage under the configured workRoot. Customer values allow 14 shared slots
across frontend/backend runs. Selecting 17 services can queue; it does not create
17 simultaneous VM slots. Required Podman/Buildah/Skopeo packages, disk capacity,
base images and network access are platform prerequisites.

## Credentials

The Task mounts dmz-build-ssh (ssh-privatekey and verified known_hosts), registry-auth,
optional npm-auth, git-credentials for NuGet and the approved pipeline-proxy Secret.
Private per-job files are copied to the VM outside the source build context and
cleaned on normal exits. NuGet credentials are mounted read-only for build RUN
steps. Source-controlled build code can still read credentials made available to
it; separate read-only package credentials from GitOps writers as a security action.

Existing configuration retains hostKeyPolicy=accept-new and tlsVerify=false.
SSH host-key validation and registry HTTPS certificate verification are separate
controls. A verified known_hosts entry enables strict SSH host identity checking;
the registry CA enables HTTPS certificate verification.
The runner must not be pointed at a guessed replacement host with these settings.

## Troubleshooting

Follow the selected fanout's build Task logs and distinguish slot wait, SSH,
package restore, container build, registry push and digest-result errors.
A completed launcher alone does not prove the image was published or signed.

Have the platform operator check disk/inodes and the configured account's storage
while preserving active builds. No automatic force-prune, VM package installation,
image-copy pipeline, storage reset or VM initialization is included here. Do not
remove Podman slot storage or change the shared slot count while builds use it.

The shared registry/package trust, proxy bypass and timeout settings are in
config/application-build/values.yaml and the chart defaults. Network prerequisites
are listed in README-network-access.md. Credential values belong in Vault, never
in chart values, Dockerfiles, logs or this repository.
