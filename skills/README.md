# Agent skills

| Skill | Covers |
| --- | --- |
| [`pbipgen`](pbipgen/SKILL.md) | installing, using and troubleshooting pbipgen: the CLI, the stored procedures, PBIP Studio on App Runtime, the Python library, publishing to Fabric, and sync |

The skill runs read-only checks on its own (`pbipgen validate`, `SHOW`, and
[`scripts/diagnose.py`](pbipgen/scripts/diagnose.py)). It shows you every command or SQL statement
that changes something, such as a deploy, a grant, a publish or a merge, and runs it only after you
say yes. It never prints a secret value or reads `.env`.

The skill links to the files in [`docs/`](../docs/) by relative path, so use it from a clone of
this repository: put a symlink in place rather than copying the folder somewhere else.

## Claude Code

From the root of the clone, for this project only:

```bash
mkdir -p .claude/skills
ln -s ../../skills/pbipgen .claude/skills/pbipgen
```

For every project, link it into `~/.claude/skills/` instead:

```bash
mkdir -p ~/.claude/skills
ln -s "$PWD/skills/pbipgen" ~/.claude/skills/pbipgen
```

Start a new session. The skill loads when you ask about pbipgen (for example, "deploy PBIP
Studio" or "my sync job says SKIPPED"), or when you type `/pbipgen`.

## Cortex Code

Cortex Code reads the same `SKILL.md` format. From the root of the clone, for this project only:

```bash
mkdir -p .cortex/skills
ln -s ../../skills/pbipgen .cortex/skills/pbipgen
```

For every project, link it into `~/.snowflake/cortex/skills/` instead:

```bash
mkdir -p ~/.snowflake/cortex/skills
ln -s "$PWD/skills/pbipgen" ~/.snowflake/cortex/skills/pbipgen
```

Check that it is listed with `/skill list`, then invoke it with `$pbipgen`. If Cortex Code has a
Snowflake SQL tool connected, the skill runs read-only SQL through it; otherwise it uses
`snow sql -c <connection>`.

## Checking your setup without an agent

The diagnose script needs only Python 3.11 or later:

```bash
python skills/pbipgen/scripts/diagnose.py --path all --connection <connection>
```

It prints `PASS`, `FAIL` or `SKIP` for each check, with the
[troubleshooting](../docs/troubleshooting.md) section for each failure.
