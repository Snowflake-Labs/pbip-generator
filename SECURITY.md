# Security policy

pbipgen is a community-supported Snowflake-Labs project. It is not an official Snowflake
product and carries no SLA, but security reports are taken seriously.

## Reporting a vulnerability

Please **do not** open a public issue for a suspected vulnerability.

- Use GitHub's private vulnerability reporting: the **Security** tab of this repository →
  **Report a vulnerability**.
- Alternatively, report it through Snowflake's vulnerability disclosure programme:
  <https://hackerone.com/snowflake>.

Include the pbipgen version (`pbipgen --version`), the command or procedure call, and a minimal
reproduction. Never include real credentials, account identifiers or customer data; redact them.

## Scope

In scope: the `pbipgen` Python package, the stored-procedure handler and install script, the
GitHub Action, and anything in this repository that handles credentials (connection building,
`pbipgen publish`, CI examples).

Out of scope: Snowflake, Power BI and Microsoft Fabric services themselves. Report those to
their vendors.

## Handling of secrets

pbipgen never logs secrets or tokens; `describe_env` and diagnostics print only whether a
variable is set. If you find output that leaks a secret, that is a vulnerability: report it as
above.
