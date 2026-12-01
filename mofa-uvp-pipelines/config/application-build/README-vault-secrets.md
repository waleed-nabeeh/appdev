# Pipeline credential synchronization

The chart consumes the existing Vault/External Secrets Operator integration.
Vault installation, initialization, unsealing, authentication configuration and
one-time credential migration are platform responsibilities outside this repository.

Customer values enable six ExternalSecrets in namespace devops using the existing
SecretStore `vault-backend`. Each refreshes every minute and targets an existing
Secret with Merge/Retain behavior. Helm does not upload values into Vault.

| Kubernetes Secret | Vault logical key |
| --- | --- |
| git-credentials | devops/pipelines/git-credentials |
| registry-auth | devops/pipelines/registry-auth |
| npm-auth | devops/pipelines/npm-auth |
| rhacs-auth | devops/pipelines/rhacs-auth |
| pipeline-proxy | devops/pipelines/pipeline-proxy |
| dmz-build-ssh | devops/pipelines/dmz-build-ssh |

The SecretStore defines the KV mount/version and authentication. Remote property
names/formats must match the existing Secret keys; data are raw values, not a
second layer of base64. Do not commit credentials or decoded Secret output.

```bash
oc -n devops get secretstore vault-backend
oc -n devops get externalsecrets
oc -n devops describe externalsecret pipeline-vault-git-credentials
```

Use the actual ExternalSecret name from the list if it differs. Ready=True and a
recent refresh confirm reconciliation, not credential authorization. Validate a
fresh build after rotation. Existing Pods may retain earlier environment values.

Update pipeline credentials through the approved Vault administration process.
The service-account PAT needs repository/feed permissions as well as appropriate
PAT scopes and an assigned expiry/rotation owner. Do not edit the managed Kubernetes
Secret as a permanent change: ESO can restore the Vault value on its next refresh.

If reconciliation fails, inspect its status and the SecretStore readiness. Escalate
Vault availability, seal or authentication issues to the platform owner. Helm
success does not prove Vault or registry/Git authentication is operational.

Disabling `externalSecrets.enabled` removes the mappings, leaving existing target
Secrets in place through the configured Merge behavior; it does not restore an
older credential. Restore approved values through Vault and allow a new refresh.

Validation: `ruby tests/application-build/external-secrets-validate.rb` checks
rendering, store/namespace mappings, raw property handling and retention behavior.
