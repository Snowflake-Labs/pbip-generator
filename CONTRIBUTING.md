# Contributing

Issues and pull requests are welcome. This is a community-supported project: there is no SLA, and
it is not covered by Snowflake Support.

## Issues

Use the issue templates. For a bug, include the `pbipgen` version (`pip show pbipgen`), the
command you ran, and the diagnostics it printed (`PBIGEN###` codes). Redact account names, hosts
and any business data before posting; a minimal semantic view that reproduces the problem is the
most useful thing you can attach. Report security problems privately, as [SECURITY.md](SECURITY.md)
describes, not in an issue.

## Pull requests

- Keep a change to one concern, and say in the description what it changes in the generated
  project, if anything.
- `ruff check .` and `mypy` should stay clean.
- New source files carry the Apache-2.0 header; `python tools/add_headers.py` adds it.
- A few invariants are easy to break without noticing. Each is explained in the docstring where
  it lives:
  - only `pbipgen/genctx.py` may import `uuid`, `datetime`, `random` or `time`; everything else
    takes a `GenerationContext`;
  - never renumber a `Code` member in `pbipgen/diagnostics.py`; `PBIGEN###` codes are stable;
  - `Severity.ERROR` means "this object was not emitted", never "emitted but suspect";
  - line endings in the written project are decided only in `pbipgen/serialize/pbip.py`;
  - the CLI and the stored procedure must produce byte-identical output for the same input;
  - pass ordering in `pbipgen/passes/build.py`'s `build()` is load-bearing.

## Testing

The maintainers keep the test suite, including golden-output checks and live runs against a
Snowflake account and a Power BI workspace, and run it on every pull request before it is merged. You
do not need to add tests here; do describe how you checked the change (for example, a
`pbipgen validate` or `pbipgen generate` run and what you saw in Power BI Desktop), and a
maintainer will add coverage.
