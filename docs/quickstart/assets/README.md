# Quickstart screenshots

Screenshots referenced by
[`pbip-from-snowflake-semantic-view.md`](../pbip-from-snowflake-semantic-view.md), captured
against a real Snowsight session, Power BI Desktop, and the Fabric portal. Every filename in the
table below is referenced by exactly one `![image](assets/<name>)` in the quickstart;
a test asserts the two lists match in both directions, so add or
remove a row here in the same change that adds or removes the corresponding image reference.

The quickstart uses `<!-- screenshot-placeholder: <filename> -->` comments until a redacted image
has actually been captured. This keeps the published guide free of broken image links while making
the remaining capture work explicit. Replace a placeholder with `![image](assets/<filename>)` only
when the corresponding PNG is added.

| filename | captured where | shows |
| --- | --- | --- |
| `semantic-view-created.png` | Rendered headlessly from real `snow sql` output | Successful semantic-view creation |
| `agg-total-revenue-oracle.png` | Rendered headlessly from real `snow sql` output | `TOTAL_REVENUE` grand-total oracle |
| `desktop-fields-pane.png` | Power BI Desktop on Windows | Both generated tables, columns, and measures |
| `desktop-import-cross-table-chart.png` | Power BI Desktop on Windows | Working Import `O_ORDERSTATUS` chart |
| `fabric-publish-dialog.png` | Power BI Desktop on Windows | Workspace selection; redact workspace/user names |
| `stored-procedure-zip-result.png` | Rendered headlessly from real `snow sql` output | Successful CALL result, presigned URL host, path ids and signature obscured |

## Capturing a new screenshot

1. Follow the quickstart step the image illustrates, on a real Snowflake account and Fabric
   workspace; every value pinned in the doc (`XSMALL`, `default`, `SEMANTIC_VIEW_TESTS`, ...) is
   safe to use verbatim on a scratch/trial account.
2. Crop to the relevant pane or dialog only; do not capture the full screen or any account name,
   tenant ID, email address, or workspace name outside what's already public elsewhere in this
   repository.
3. Save as PNG, add the row above in the same commit, and confirm
   the quickstart doc test still passes (it checks the two lists agree).
