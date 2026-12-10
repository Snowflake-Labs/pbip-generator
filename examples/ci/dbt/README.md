# pbipgen after dbt

Semantic views built with the `dbt_semantic_view` package (`materialized='semantic_view'`) can
have their Power BI projects regenerated as the last step of a dbt job:

```bash
dbt build
python pbipgen_after_dbt.py --warehouse REPORTING_WH --output-dir ../pbip --config ../pbipgen.yml
```

`pbipgen_after_dbt.py` reads `target/manifest.json` and `target/run_results.json`, picks the
semantic views that built successfully in this run (`--all` for every one), and runs
`pbipgen generate --merge-into` for each, so measures and report pages you added in Power BI
Desktop survive the regeneration. It exits non-zero if any view has an ERROR diagnostic
(`--fail-on`), so a CI job fails on a metric pbipgen cannot translate.

`macros/pbipgen_on_run_end.sql` is an optional `on-run-end` hook that logs the views a run built
and the command to regenerate each. A hook can only run SQL, so it reports rather than generates.

In GitHub Actions, run `dbt build` and then the script, or pass the same view names to the
[pbipgen Action](../github-actions/pbipgen-pr.yml) for the PR comment and code scanning.
