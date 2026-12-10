# Python library

Reference: [As a library](../../../docs/usage.md#as-a-library), which has the imports.

Say this first: the CLI and the stored procedures are the supported interfaces. The Python API is
not stable: `pbipgen` exports only `__version__` at the top level, and module paths may change
between releases. If the user only needs files, steer them to [cli.md](cli.md).

## Pattern

`extract` → `build` → `create_pbip`:

1. Get the rows of `DESCRIBE SEMANTIC VIEW <view>` however the caller already queries Snowflake
   (connector, Snowpark, `snow sql`). The library runs no SQL except through the explicit session
   helpers.
2. `extract(rows, view_fqn="MY_DB.MY_SCHEMA.MY_SEMANTIC_VIEW")` turns them into an extraction.
3. `build(extraction, storage_mode=..., overlay=...)` runs the passes and returns a `Model`;
   `model.diagnostics` holds every finding and `model.errors()` the refused ones.
4. `create_pbip(model, output_dir=Path("out"), account=..., warehouse=...)` writes the project.

Same rules as the CLI: writing into a new or empty `output_dir` is fine, and anything else needs
a yes. For an OSSIE file, `pbipgen.adapters.ossie.reader.load_ossie_file(path)` replaces step 1
and 2 ([From an Apache OSSIE model](../../../docs/usage.md#from-an-apache-ossie-model)).

## Checks when it fails

- Run `pbipgen validate examples/corpus/full_order_chain.json` in the same interpreter. If that fails,
  it is an install problem ([install.md](install.md)).
- Print `model.errors()` before writing; an `ERROR` means a measure was refused, not a bug.
