# Examples

Each example is supplied in three equivalent forms. The OSSIE documents declare version
`0.3.0.dev0`.

| example             | Apache OSSIE                 | Snowflake Semantic View     | Power BI Project                                      |
| ------------------- | ---------------------------- | --------------------------- | ----------------------------------------------------- |
| TPC-H order revenue | `tpch_semantic_model.yaml` | `tpch_semantic_model.sql` | `tpch_semantic_model/TPCH_ORDER_REVENUE_MODEL.pbip` |

The SQL files create only a semantic view. They refer to the same existing source objects as
their OSSIE counterparts and do not create, load, or alter source data; `SNOWFLAKE_SAMPLE_DATA .TPCH_SF1`, the 1 GB-scale TPC-H dataset every Snowflake account has for free, so the example
generates and reconciles in seconds rather than pulling from the multi-terabyte `TPCDS_SF10TCL`
schema. Run each file in the database and schema where you want its unqualified semantic-view
name to live. See [`docs/quickstart/pbip-from-snowflake-semantic-view.md`](../docs/quickstart/pbip-from-snowflake-semantic-view.md)
for a guided walkthrough that builds this example from scratch.

## Regenerate the PBIP projects

The committed projects use `account.snowflakecomputing.com` and `XSMALL` as non-sensitive
connection placeholders. Regenerate them with the target Snowflake host and warehouse before
opening or publishing them against another account:

```bash
python tools/regenerate_examples.py
python tools/regenerate_examples.py --check
```

Or generate one project straight from its OSSIE document, with no Snowflake connection:

```bash
pbipgen generate --ossie examples/tpch_semantic_model.yaml \
    --server <account>.snowflakecomputing.com --warehouse <WAREHOUSE> --output-dir out/tpch
```
