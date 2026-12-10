# Install

For PBIP Studio, the numbered scripts in `skills/pbipgen/scripts/install/` and
[docs/install.md](../../../docs/install.md) are the install. For the other paths the commands are in [Installation](../../../docs/usage.md#installation); the guided version is the
quickstart's [Set up your environment](../../../docs/quickstart/pbip-from-snowflake-semantic-view.md#set-up-your-environment).

## Which install each path needs

| Path | Local install | In Snowflake |
| --- | --- | --- |
| CLI, offline (`validate`) | clone, venv, `pip install -e .` | nothing |
| CLI, live (`describe`, `generate`) | plus the `snowflake` extra | a role that can `DESCRIBE` the view, a warehouse |
| `pbipgen publish` | the CLI install | nothing; a Fabric service principal ([publish.md](publish.md)) |
| Stored procedures from a checkout | the clone, `snow` (no extra) | the procedures ([stored-procedures.md](stored-procedures.md)) |
| Stored procedures from Snowflake alone | none | a Git repository object, `install.sql` |
| PBIP Studio | `uv`, node, `snow` 3.34 or later | procedures, grants, egress, secrets ([app-runtime.md](app-runtime.md)) |
| Sync | `uv` | `sql/sync.sql` ([sync.md](sync.md)); with PBIP Studio, step `65-sync.sh` |

## Order

1. Ask which path, then check the prerequisites:
   `python skills/pbipgen/scripts/diagnose.py --path <path>`.
2. Clone, create a venv and install the extra the path needs. Installing into a fresh venv is
   safe to run; installing into a venv the user already uses for something else needs a yes.
3. Verify offline: `pbipgen validate examples/corpus/full_order_chain.json` must exit 0.
4. For anything live, the user needs a named connection in `connections.toml`. If they have none,
   tell them to run `snow connection add` themselves (it asks for credentials interactively; in
   Claude Code they can type `! snow connection add`). Never write `connections.toml` for them.
   Every pbipgen tool, `tools/deploy_sproc.py` included, accepts key-pair `private_key_path`.
   When a step needs another role, pass `--role`; do not add a second connection.
5. Re-run the diagnose script with `--connection <name>`.

## Egress hosts (PBIP Studio, sync)

Before `40-egress.sh`, check the [Egress hosts](../../../docs/install.md#egress-hosts) list with the
user: `login.microsoftonline.com`, `api.fabric.microsoft.com` and `api.powerbi.com` (port 443) are
always added and are enough, because the app polls Fabric operations by id. A regional
`wabi-*-redirect.analysis.windows.net` host (the Cluster URI in Power BI > Help > About) goes in
`PBIPGEN_EXTRA_HOSTS` only if a `PBIGEN132` names it or their network team wants it up front. Show
the `-- egress hosts (N)` line from the printed SQL before asking for the yes. Sync shares the rule
and integration; `65-sync.sh` runs after `60-secrets.sh` because it adds the `PBIPGEN_FABRIC_SP`
secret to the integration.

`ModuleNotFoundError: No module named 'sqlglot'` means the wrong interpreter:
[fix](../../../docs/troubleshooting.md#modulenotfounderror-no-module-named-sqlglot).
