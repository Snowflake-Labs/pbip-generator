# Publish to Fabric

Reference: [Publishing to a Fabric workspace](../../../docs/usage.md#publishing-to-a-fabric-workspace)
and [Setting up a service principal](../../../docs/usage.md#setting-up-a-service-principal). Codes
`PBIGEN130`-`PBIGEN138`: [diagnostics](../../../docs/diagnostics.md) and the
[fix table](../../../docs/troubleshooting.md#pbigen130-to-pbigen137).

## Before the first publish

The service-principal setup is done once, in Azure and the Power BI admin portal, by someone with
admin rights; the agent cannot do it. Walk through the five steps and confirm each:

1. App registration (tenant ID, client ID, a client secret's *value*).
2. "Allow service principals to use Power BI APIs" in the tenant settings.
3. The app is Contributor or higher on a workspace on Fabric, Premium or PPU capacity.
4. The user exports `PBIPGEN_PBI_TENANT_ID`, `PBIPGEN_PBI_CLIENT_ID` and
   `PBIPGEN_PBI_CLIENT_SECRET` in their own shell. Do not set or echo them for the user; check only
   that they are set (for example `test -n "$PBIPGEN_PBI_CLIENT_SECRET" && echo set`).
5. Exactly one Fabric Snowflake connection whose server and warehouse match the generated model.

`--auth azure-cli` uses the signed-in `az` account instead of the three variables.

## Publish (gated)

1. `pbipgen publish <project> --workspace "<name>" --dry-run`. Show what would be created or
   updated, and the merge result for a republish.
2. After a yes, run the same command without `--dry-run` (add `--refresh` if asked).
3. Tell the user to commit `.pbipgen/published.json`; without it a later republish reports
   `PBIGEN138` and is less precise about what pbipgen owns.

Only the semantic model is published. The report is opened and published from Desktop.

## Failures

| Symptom | Go to |
| --- | --- |
| `PBIGEN132` | [could not reach the service](../../../docs/troubleshooting.md#pbigen132-could-not-reach-the-service) |
| `PBIGEN136`, `invalid_client`, `AADSTS650057` | [invalid_client](../../../docs/troubleshooting.md#pbigen136-invalid_client) |
| `PBIGEN137`, refresh failed | [Refresh failed](../../../docs/troubleshooting.md#refresh-failed-pbigen137) |
| `DMTS_DatasourceHasNoCredentialError` | [no credential](../../../docs/troubleshooting.md#dmts_datasourcehasnocredentialerror) |

Finish by reminding the user to pause the Fabric capacity if it is pay-as-you-go.
