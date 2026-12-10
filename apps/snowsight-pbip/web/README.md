
## Run locally

Against a real account, using a profile from `~/.snowflake/connections.toml` (the procedures from
`sql/install.sql` must already exist in `PBIPGEN.EXPORTS`, or set `PBIPGEN_DATABASE`/`PBIPGEN_SCHEMA`):

```
cd web && PBIPGEN_DEV_CONNECTION=demo npm run dev     # http://localhost:3000
```

`PBIPGEN_DEV_CONNECTION` runs every query as that profile instead of the caller, so it is honored
only when `NODE_ENV` is not `production` (`next dev`); a production build refuses it. For Fabric
sign-in locally, also set `PBIPGEN_TENANT_ID`, `PBIPGEN_CLIENT_ID` and `PBIPGEN_SESSION_KEY`; for the service principal, point `PBIPGEN_SP_SECRET_DIR` at a directory holding a `secret_string` file. See `.env.example`.

A dev connection runs `USE SECONDARY ROLES NONE` when it connects, so the profile's primary role alone decides what it may do (a viewer cannot decide sync review items). Set `PBIPGEN_DEV_SECONDARY_ROLES=ALL` to keep the profile's secondary roles. The deployed app is unaffected.
