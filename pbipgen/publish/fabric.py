# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""`pbipgen publish`: push a generated semantic model to a Fabric workspace, merge-aware.

The flow, all over the public Fabric and Power BI REST APIs (stdlib only, no extra):

1. Find the workspace by name; it must sit on a capacity (Fabric, Premium or PPU).
2. Find the semantic model by name. If it exists, fetch its definition (`getDefinition`, a
   long-running operation) and merge the local project into it with the same ownership rules as
   `generate --merge-into`, so objects added in the service survive a republish.
3. `updateDefinition` (or create the item), polling the operation until it settles.
4. Bind the model's Snowflake datasource to the workspace's Fabric cloud connection for the
   project's server and warehouse (`Default.TakeOver`, then `Default.BindToGateway`).
5. Optionally refresh it and wait for the refresh to finish.

Ownership in the service comes from `<project>/.pbipgen/published.json`, keyed by
`<workspace>/<model>`: the hashes of the objects pbipgen published, as the service itself
re-serializes them (Fabric rewrites TMDL, so the hashes of what was sent would always "drift").
Commit it alongside the project; a dry run never writes it.

Secrets and tokens never reach output: every message passes through `Redactor`, which knows the
client secret and every token this run obtained.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.genctx import GenerationContext
from pbipgen.merge.merge import (
    MANIFEST_PATH,
    Manifest,
    manifest_for,
    merge_trees,
    normalize,
)

FABRIC_API = "https://api.fabric.microsoft.com/v1"
POWERBI_API = "https://api.powerbi.com/v1.0/myorg"
FABRIC_SCOPE = "https://api.fabric.microsoft.com/.default"
POWERBI_SCOPE = "https://analysis.windows.net/powerbi/api/.default"
TOKEN_URL = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"  # noqa: S105

RECORD_PATH = ".pbipgen/published.json"
RECORD_VERSION = 1

ENV_TENANT = "PBIPGEN_PBI_TENANT_ID"
ENV_CLIENT = "PBIPGEN_PBI_CLIENT_ID"
ENV_SECRET = "PBIPGEN_PBI_CLIENT_SECRET"  # noqa: S105
AUTH_ENV = (ENV_TENANT, ENV_CLIENT, ENV_SECRET)

_SNOWFLAKE_SOURCE = re.compile(r'Snowflake\.Databases\(\s*"([^"]*)"\s*,\s*"([^"]*)"')


# ---------------------------------------------------------------------------
# Errors and redaction
# ---------------------------------------------------------------------------


class PublishError(Exception):
    """A publish step failed; carries the diagnostic to report. Nothing after it ran."""

    def __init__(self, diagnostic: Diagnostic) -> None:
        super().__init__(diagnostic.format())
        self.diagnostic = diagnostic


class Redactor:
    """Replaces every secret it has been told about with `***`."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        self._secrets: set[str] = set()
        for secret in secrets:
            self.add(secret)

    def add(self, secret: str | None) -> None:
        # Very short values would redact ordinary words; real secrets and tokens are long.
        if secret and len(secret) >= 8:
            self._secrets.add(secret)

    def __call__(self, text: str) -> str:
        for secret in sorted(self._secrets, key=len, reverse=True):
            text = text.replace(secret, "***")
        return text

    def diagnostic(self, diagnostic: Diagnostic) -> Diagnostic:
        return Diagnostic(
            diagnostic.code,
            diagnostic.severity,
            self(diagnostic.subject),
            self(diagnostic.message),
            self(diagnostic.detail),
            self(diagnostic.remedy),
        )


def _error(
    code: Code, subject: str, message: str, *, detail: str = "", remedy: str = ""
) -> PublishError:
    return PublishError(Diagnostic(code, Severity.ERROR, subject, message, detail, remedy))


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Response:
    status: int
    headers: Mapping[str, str]  # lower-cased names
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body) if self.body.strip() else None

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


Transport = Callable[[str, str, Mapping[str, str], bytes | None], Response]
Sleep = Callable[[float], object]


def urllib_transport(
    method: str, url: str, headers: Mapping[str, str], body: bytes | None
) -> Response:
    """The default transport: an HTTP error status is a `Response`, not an exception."""
    request = urllib.request.Request(  # noqa: S310
        url, data=body, method=method, headers=dict(headers)
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310
            return Response(response.status, _lower(response.headers.items()), response.read())
    except urllib.error.HTTPError as exc:
        # The error holds an open socket; `with exc:` closes it.
        with exc:
            return Response(exc.code, _lower(exc.headers.items()), exc.read())


def _lower(items: Iterable[tuple[str, str]]) -> dict[str, str]:
    return {name.lower(): value for name, value in items}


def _wait(seconds: float) -> None:
    threading.Event().wait(seconds)


def _service_message(response: Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text()[:500]
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            return str(error.get("message") or error.get("code") or payload)
        for key in ("message", "errorCode"):
            if payload.get(key):
                return str(payload[key])
    return response.text()[:500]


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------


TokenProvider = Callable[[str], str]


def service_principal_tokens(
    env: Mapping[str, str], transport: Transport, redactor: Redactor
) -> TokenProvider:
    """Client-credentials tokens for the service principal named by the `PBIPGEN_PBI_*` env."""
    missing = [name for name in AUTH_ENV if not env.get(name)]
    if missing:
        raise _error(
            Code.PUBLISH_AUTH_FAILED,
            "service principal",
            f"missing environment variables: {', '.join(missing)}",
            remedy="set them, or use --auth azure-cli",
        )
    for name in AUTH_ENV:
        redactor.add(env[name])
    cache: dict[str, str] = {}

    def token(scope: str) -> str:
        if scope not in cache:
            body = urllib.parse.urlencode(
                {
                    "grant_type": "client_credentials",
                    "client_id": env[ENV_CLIENT],
                    "client_secret": env[ENV_SECRET],
                    "scope": scope,
                }
            ).encode()
            url = TOKEN_URL.format(tenant=urllib.parse.quote(env[ENV_TENANT], safe=""))
            response = _send(
                transport, "POST", url, {"Content-Type": "application/x-www-form-urlencoded"}, body
            )
            payload = response.json() if response.status == 200 else None
            if not isinstance(payload, dict) or not payload.get("access_token"):
                raise _error(
                    Code.PUBLISH_AUTH_FAILED,
                    "service principal",
                    f"no token for {scope} (HTTP {response.status})",
                    detail=redactor(_service_message(response)),
                )
            cache[scope] = str(payload["access_token"])
            redactor.add(cache[scope])
        return cache[scope]

    return token


def _is_service_url(url: str) -> bool:
    """Whether `url` is under the Fabric or Power BI API, the only hosts a token may be sent to."""
    return url.startswith(("https://api.fabric.microsoft.com/", "https://api.powerbi.com/"))


_OPERATION_ID = re.compile(r"[0-9A-Za-z-]{8,64}")


Runner = Callable[[list[str]], str]


def _run_az(argv: list[str]) -> str:
    return subprocess.run(  # noqa: S603
        argv, check=True, capture_output=True, text=True, timeout=120
    ).stdout


def azure_cli_tokens(redactor: Redactor, runner: Runner = _run_az) -> TokenProvider:
    """Tokens for whoever `az login` signed in, from `az account get-access-token`."""
    az = shutil.which("az") or "az"
    cache: dict[str, str] = {}

    def token(scope: str) -> str:
        if scope not in cache:
            resource = scope.removesuffix("/.default")
            try:
                value = runner(
                    [
                        az,
                        "account",
                        "get-access-token",
                        "--resource",
                        resource,
                        "--query",
                        "accessToken",
                        "--output",
                        "tsv",
                    ]
                ).strip()
            except (OSError, subprocess.SubprocessError) as exc:
                status = getattr(exc, "returncode", None)
                raise _error(
                    Code.PUBLISH_AUTH_FAILED,
                    "azure-cli",
                    f"`az account get-access-token` failed for {resource}",
                    detail=f"{type(exc).__name__}"
                    + (f" (exit status {status})" if status is not None else ""),
                    remedy="run `az login` first",
                ) from None
            if not value:
                raise _error(
                    Code.PUBLISH_AUTH_FAILED,
                    "azure-cli",
                    f"`az account get-access-token` returned no token for {resource}",
                    remedy="run `az login` first",
                )
            cache[scope] = value
            redactor.add(value)
        return cache[scope]

    return token


def _send(
    transport: Transport, method: str, url: str, headers: Mapping[str, str], body: bytes | None
) -> Response:
    try:
        return transport(method, url, headers, body)
    except OSError as exc:  # URLError, timeouts, DNS: no HTTP status at all
        raise _error(
            Code.PUBLISH_OPERATION_FAILED,
            url.split("?")[0],
            f"{method} could not reach the service",
            detail=str(exc),
        ) from None


# ---------------------------------------------------------------------------
# The REST client
# ---------------------------------------------------------------------------


class FabricClient:
    """The few Fabric and Power BI calls `publish` needs, with long-running-operation polling."""

    def __init__(
        self,
        tokens: TokenProvider,
        *,
        transport: Transport = urllib_transport,
        sleep: Sleep = _wait,
        redactor: Redactor | None = None,
        timeout_seconds: float = 1800,
        poll_seconds: float = 5,
    ) -> None:
        self.tokens = tokens
        self.transport = transport
        self.sleep = sleep
        self.redactor = redactor or Redactor()
        self.timeout_seconds = timeout_seconds
        self.poll_seconds = poll_seconds

    # -- plumbing -----------------------------------------------------------

    def request(
        self,
        method: str,
        url: str,
        *,
        scope: str = FABRIC_SCOPE,
        body: Any = None,
        code: Code = Code.PUBLISH_OPERATION_FAILED,
        subject: str = "",
    ) -> Response:
        headers = {"Authorization": f"Bearer {self.tokens(scope)}"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        response = _send(self.transport, method, url, headers, data)
        if response.status in (401, 403):
            raise _error(
                Code.PUBLISH_AUTH_FAILED,
                subject or _path(url),
                f"{method} was refused (HTTP {response.status})",
                detail=self.redactor(_service_message(response)),
                remedy="give the identity access to the workspace (Member or Admin) "
                "and enable service principals in the tenant's API settings",
            )
        if response.status >= 400:
            raise _error(
                code,
                subject or _path(url),
                f"{method} failed (HTTP {response.status})",
                detail=self.redactor(_service_message(response)),
            )
        return response

    def long_running(
        self,
        method: str,
        url: str,
        *,
        body: Any = None,
        code: Code = Code.PUBLISH_OPERATION_FAILED,
        subject: str = "",
    ) -> Any:
        """Run a Fabric long-running operation and return its result (or `None`)."""
        response = self.request(method, url, body=body, code=code, subject=subject)
        if response.status != 202:
            return response.json()
        # Fabric's Location can name a regional back end (`wabi-<region>-redirect...`, seen live)
        # that a network rule would have to allow too; the operation id reaches the same state
        # through the documented host.
        operation = response.headers.get("x-ms-operation-id", "")
        location = response.headers.get("location")
        if _OPERATION_ID.fullmatch(operation):
            location = f"{FABRIC_API}/operations/{operation}"
        if not location:
            raise _error(
                Code.PUBLISH_OPERATION_FAILED,
                subject or _path(url),
                "the service accepted the request but gave no operation to follow",
            )
        if not _is_service_url(location):
            raise _error(
                Code.PUBLISH_OPERATION_FAILED,
                subject or _path(url),
                "the service pointed at an operation outside the Fabric/Power BI APIs; "
                "it was not followed",
            )
        waited = 0.0
        attempt = 0
        while True:
            delay = _poll_delay(attempt, response.headers, self.poll_seconds)
            attempt += 1
            if waited + delay > self.timeout_seconds:
                raise _error(
                    Code.PUBLISH_OPERATION_FAILED,
                    subject or _path(url),
                    f"the operation did not finish within {self.timeout_seconds:g}s",
                    detail=location,
                )
            self.sleep(delay)
            waited += delay
            response = self.request("GET", location, subject=subject)
            state = response.json() or {}
            status = str(state.get("status", ""))
            if status == "Succeeded":
                break
            if status in ("Failed", "Cancelled"):
                error = state.get("error") or {}
                message = error.get("message") if isinstance(error, dict) else str(error)
                raise _error(
                    code,
                    subject or _path(url),
                    f"the operation {status.lower()}",
                    detail=self.redactor(str(message or state)),
                )
        result = response.headers.get("location") or ""
        if not _is_service_url(result):
            result = f"{location.rstrip('/')}/result"
        try:
            return self.request("GET", result, subject=subject).json()
        except PublishError as exc:
            # updateDefinition and similar operations succeed with no result to fetch.
            if "has no result" in exc.diagnostic.detail:
                return None
            raise

    def paged(self, url: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        next_url: str | None = url
        while next_url:
            payload = self.request("GET", next_url).json() or {}
            items.extend(payload.get("value", []))
            next_url = payload.get("continuationUri")
        return items

    # -- the calls ----------------------------------------------------------

    def workspace(self, name: str) -> dict[str, Any]:
        matches = [
            w
            for w in self.paged(f"{FABRIC_API}/workspaces")
            if str(w.get("displayName", "")).casefold() == name.casefold()
        ]
        if len(matches) != 1:
            raise _error(
                Code.PUBLISH_WORKSPACE_NOT_FOUND,
                name,
                f"expected one workspace named {name!r} visible to this identity, "
                f"found {len(matches)}",
                remedy="check the name, and add the identity to the workspace",
            )
        workspace = matches[0]
        if not workspace.get("capacityId"):
            raise _error(
                Code.PUBLISH_NO_CAPACITY,
                name,
                "the workspace is not on a capacity, so the Fabric item APIs cannot "
                "create or update semantic models in it",
                remedy="assign it to a Fabric, Premium or Premium Per User capacity",
            )
        return workspace

    def semantic_model(self, workspace_id: str, name: str) -> dict[str, Any] | None:
        matches = [
            m
            for m in self.paged(f"{FABRIC_API}/workspaces/{workspace_id}/semanticModels")
            if m.get("displayName") == name
        ]
        if len(matches) > 1:
            raise _error(
                Code.PUBLISH_OPERATION_FAILED,
                name,
                f"{len(matches)} semantic models share this name; pass --dataset-name "
                "with a unique one",
            )
        return matches[0] if matches else None

    def get_definition(self, workspace_id: str, model_id: str) -> dict[str, bytes]:
        url = (
            f"{FABRIC_API}/workspaces/{workspace_id}/semanticModels/{model_id}"
            "/getDefinition?format=TMDL"
        )
        result = self.long_running("POST", url, subject=model_id) or {}
        parts = result.get("definition", {}).get("parts", [])
        return {str(p["path"]): base64.b64decode(p.get("payload", "")) for p in parts}

    def reports(self, workspace_id: str) -> list[dict[str, Any]]:
        return self.paged(f"{FABRIC_API}/workspaces/{workspace_id}/reports")

    def report_definition(self, workspace_id: str, report_id: str) -> dict[str, bytes]:
        url = f"{FABRIC_API}/workspaces/{workspace_id}/reports/{report_id}/getDefinition"
        result = self.long_running("POST", url, subject=report_id) or {}
        parts = result.get("definition", {}).get("parts", [])
        return {str(p["path"]): base64.b64decode(p.get("payload", "")) for p in parts}

    def update_definition(
        self, workspace_id: str, model_id: str, name: str, parts: Mapping[str, bytes]
    ) -> None:
        url = f"{FABRIC_API}/workspaces/{workspace_id}/semanticModels/{model_id}/updateDefinition"
        self.long_running(
            "POST",
            url,
            body={"definition": _definition(parts)},
            code=Code.PUBLISH_DEFINITION_REJECTED,
            subject=name,
        )

    def create(self, workspace_id: str, name: str, parts: Mapping[str, bytes]) -> None:
        self.long_running(
            "POST",
            f"{FABRIC_API}/workspaces/{workspace_id}/semanticModels",
            body={"displayName": name, "definition": _definition(parts)},
            code=Code.PUBLISH_DEFINITION_REJECTED,
            subject=name,
        )

    def snowflake_connection(self, server: str, warehouse: str) -> dict[str, Any]:
        """The one `ShareableCloud` Snowflake connection whose path is `server;warehouse`."""
        expected = f"{server};{warehouse}".casefold()
        matches = [
            c
            for c in self.paged(f"{FABRIC_API}/connections")
            if c.get("connectivityType") == "ShareableCloud"
            and c.get("connectionDetails", {}).get("type") == "Snowflake"
            and str(c.get("connectionDetails", {}).get("path", "")).casefold() == expected
        ]
        if len(matches) != 1:
            raise _error(
                Code.PUBLISH_CONNECTION_NOT_FOUND,
                f"{server};{warehouse}",
                f"expected one Fabric Snowflake cloud connection for this server and "
                f"warehouse visible to this identity, found {len(matches)}",
                remedy="create (or share) the connection in Manage connections and "
                "gateways, or pass --connection-id",
            )
        return matches[0]

    def connection(self, connection_id: str) -> dict[str, Any]:
        matches = [
            c
            for c in self.paged(f"{FABRIC_API}/connections")
            if str(c.get("id", "")).casefold() == connection_id.casefold()
        ]
        if len(matches) != 1:
            raise _error(
                Code.PUBLISH_CONNECTION_NOT_FOUND,
                connection_id,
                "no Fabric connection with this id is visible to this identity",
            )
        return matches[0]

    def bind(self, workspace_id: str, model_id: str, connection: Mapping[str, Any]) -> None:
        base = f"{POWERBI_API}/groups/{workspace_id}/datasets/{model_id}"
        subject = str(connection.get("displayName") or connection.get("id"))
        # Binding is only for the dataset's owner, so take it over first.
        self.request(
            "POST",
            f"{base}/Default.TakeOver",
            scope=POWERBI_SCOPE,
            code=Code.PUBLISH_BIND_FAILED,
            subject=subject,
        )
        self.request(
            "POST",
            f"{base}/Default.BindToGateway",
            scope=POWERBI_SCOPE,
            body={
                "gatewayObjectId": connection.get("gatewayId"),
                "datasourceObjectIds": [connection.get("id")],
            },
            code=Code.PUBLISH_BIND_FAILED,
            subject=subject,
        )

    def execute_queries(self, workspace_id: str, model_id: str, dax: str) -> list[tuple[Any, ...]]:
        """Run one DAX query; rows come back as tuples in the query's column order."""
        url = f"{POWERBI_API}/groups/{workspace_id}/datasets/{model_id}/executeQueries"
        body = {"queries": [{"query": dax}], "serializerSettings": {"includeNulls": True}}
        payload = (
            self.request(
                "POST",
                url,
                scope=POWERBI_SCOPE,
                body=body,
                code=Code.PUBLISH_OPERATION_FAILED,
                subject=model_id,
            ).json()
            or {}
        )
        tables = ((payload.get("results") or [{}])[0].get("tables")) or []
        rows = tables[0].get("rows", []) if tables else []
        return [tuple(r.values()) for r in rows]

    def refresh(self, workspace_id: str, model_id: str, name: str) -> None:
        url = f"{POWERBI_API}/groups/{workspace_id}/datasets/{model_id}/refreshes"
        self.request(
            "POST",
            url,
            scope=POWERBI_SCOPE,
            body={"notifyOption": "NoNotification"},
            code=Code.PUBLISH_REFRESH_FAILED,
            subject=name,
        )
        waited = 0.0
        while True:
            if waited + self.poll_seconds > self.timeout_seconds:
                raise _error(
                    Code.PUBLISH_REFRESH_FAILED,
                    name,
                    f"the refresh did not finish within {self.timeout_seconds:g}s",
                )
            self.sleep(self.poll_seconds)
            waited += self.poll_seconds
            latest = (
                self.request(
                    "GET",
                    f"{url}?$top=1",
                    scope=POWERBI_SCOPE,
                    code=Code.PUBLISH_REFRESH_FAILED,
                    subject=name,
                ).json()
                or {}
            ).get("value", [])
            status = str(latest[0].get("status", "")) if latest else ""
            if status == "Completed":
                return
            if status in ("Failed", "Cancelled", "Disabled"):
                raise _error(
                    Code.PUBLISH_REFRESH_FAILED,
                    name,
                    f"the refresh ended {status}",
                    detail=self.redactor(str(latest[0].get("serviceExceptionJson", ""))),
                )


def _path(url: str) -> str:
    return urllib.parse.urlsplit(url).path


# Seconds before each poll of a long-running operation. Fabric's Retry-After is advice (often 20s)
# while most operations finish in a few seconds, so polls start sooner. The web client matches.
_BACKOFF = (1, 1, 2, 3, 5)


def _poll_delay(attempt: int, headers: Mapping[str, str], poll_seconds: float) -> float:
    step = min(_BACKOFF[min(attempt, len(_BACKOFF) - 1)], poll_seconds)
    advised = _retry_after(headers, 0)
    return min(advised, step) if advised > 0 else step


def _retry_after(headers: Mapping[str, str], default: float) -> float:
    try:
        return max(0.0, float(headers.get("retry-after", default)))
    except ValueError:
        return default


def _definition(parts: Mapping[str, bytes]) -> dict[str, Any]:
    return {
        "parts": [
            {
                "path": path,
                "payload": base64.b64encode(data).decode("ascii"),
                "payloadType": "InlineBase64",
            }
            for path, data in sorted(parts.items())
        ]
    }


# ---------------------------------------------------------------------------
# The local project and the publish record
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LocalModel:
    project_dir: Path
    name: str
    parts: dict[str, bytes]  # definition-relative path -> bytes, as the service names parts

    @property
    def prefix(self) -> str:
        return f"{self.name}.SemanticModel/"


def read_local_model(project_dir: Path) -> LocalModel:
    """The project's one `<name>.SemanticModel`: `definition.pbism` and `definition/**`."""
    folders = sorted(p for p in project_dir.glob("*.SemanticModel") if p.is_dir())
    if len(folders) != 1:
        raise ValueError(
            f"{project_dir}: expected one *.SemanticModel folder, found {len(folders)}"
        )
    folder = folders[0]
    parts: dict[str, bytes] = {}
    pbism = folder / "definition.pbism"
    if pbism.is_file():
        parts["definition.pbism"] = pbism.read_bytes()
    for file in sorted((folder / "definition").rglob("*")):
        if file.is_file():
            parts[file.relative_to(folder).as_posix()] = file.read_bytes()
    if not any(path.endswith(".tmdl") for path in parts):
        raise ValueError(f"{folder}: no TMDL under definition/")
    return LocalModel(project_dir, folder.name.removesuffix(".SemanticModel"), parts)


def local_model_from_files(name: str, files: Mapping[str, str]) -> LocalModel:
    """A `LocalModel` from `build_files`'s `.SemanticModel/`-relative text, as `read_local_model`
    would see it on disk (`definition.pbism` and `definition/**`, no `.platform`)."""
    from pbipgen.serialize.pbip import _encode_for_disk

    prefix = f"{name}.SemanticModel/"
    parts = {
        path: _encode_for_disk(name, prefix + path, text)
        for path, text in files.items()
        if path == "definition.pbism" or path.startswith("definition/")
    }
    if not any(path.endswith(".tmdl") for path in parts):
        raise ValueError(f"{name}: no TMDL under definition/")
    return LocalModel(Path(), name, parts)


def snowflake_sources(model: LocalModel) -> set[tuple[str, str]]:
    """Every `(server, warehouse)` the model's M partitions connect to."""
    found: set[tuple[str, str]] = set()
    for path, data in model.parts.items():
        if path.endswith(".tmdl"):
            found.update(_SNOWFLAKE_SOURCE.findall(data.decode("utf-8", errors="replace")))
    return found


def read_records(project_dir: Path) -> dict[str, Manifest]:
    file = project_dir / RECORD_PATH
    if not file.is_file():
        return {}
    data = json.loads(file.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != RECORD_VERSION:
        raise ValueError(f"{file}: unsupported publish record version")
    return {
        key: Manifest.parse(json.dumps({"version": 1, **value}))
        for key, value in data.get("published", {}).items()
    }


def render_records(records: Mapping[str, Manifest]) -> str:
    published = {
        key: {k: v for k, v in json.loads(manifest.render()).items() if k != "version"}
        for key, manifest in sorted(records.items())
    }
    return (
        json.dumps(
            {"version": RECORD_VERSION, "published": published}, indent=2, ensure_ascii=False
        )
        + "\n"
    )


def _decode(data: bytes) -> str:
    return normalize(data.decode("utf-8", errors="replace"))


def project_tree(prefix: str, parts: Mapping[str, bytes]) -> dict[str, str]:
    return {prefix + path: _decode(data) for path, data in parts.items()}


def _hashes(tree: Mapping[str, str]) -> Mapping[str, Mapping[str, str]]:
    return manifest_for(tree).objects


def ownership(
    local: Mapping[str, str], service: Mapping[str, str], record: Manifest | None
) -> Manifest:
    """What pbipgen owns in the service model before this publish.

    Everything the record lists stays owned (so a service edit to it is drift, and its removal
    from the project removes it). Every other local object the service already has is claimed,
    at the service's own text: the project is the source of truth for what it defines. Service
    objects the project does not define, and objects `--respect-edits` disowned, are left alone.
    """
    service_hashes = _hashes(service)
    objects: dict[str, dict[str, str]] = {
        p: dict(o) for p, o in (record.objects if record else {}).items()
    }
    disowned = record.disowned if record else {}
    for path, keys in _hashes(local).items():
        for key in keys:
            if key in service_hashes.get(path, {}) and key not in disowned.get(path, ()):
                objects.setdefault(path, {}).setdefault(key, service_hashes[path][key])
    return Manifest(objects=objects, disowned=dict(disowned))


def rehash(manifest: Manifest, service: Mapping[str, str]) -> Manifest:
    """`manifest`'s ownership, with each hash taken from the service's re-serialized text."""
    service_hashes = _hashes(service)
    objects = {
        path: {k: service_hashes[path][k] for k in keys if k in service_hashes.get(path, {})}
        for path, keys in manifest.objects.items()
    }
    return Manifest(
        objects={p: o for p, o in objects.items() if o}, disowned=dict(manifest.disowned)
    )


# ---------------------------------------------------------------------------
# publish
# ---------------------------------------------------------------------------


@dataclass
class PublishResult:
    workspace: str
    dataset: str
    created: bool
    dry_run: bool
    parts: list[str] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    record_written: bool = False

    def summary(self) -> str:
        verb = "would create" if self.created else "would update"
        if not self.dry_run:
            verb = "created" if self.created else "updated"
        return (
            f"{verb} semantic model {self.dataset!r} in workspace {self.workspace!r} "
            f"({len(self.parts)} definition parts)"
        )


@dataclass
class PublishPlan:
    """What a publish would send: the merged definition parts and the ownership it leaves."""

    created: bool
    parts: dict[str, bytes]
    manifest: Manifest
    diagnostics: list[Diagnostic] = field(default_factory=list)
    aborted: bool = False


def plan_publish(
    local: LocalModel,
    service_parts: Mapping[str, bytes] | None,
    record: Manifest | None,
    *,
    record_key: str,
    ctx: GenerationContext | None = None,
    keep_orphans: bool = False,
    respect_edits: bool = False,
) -> PublishPlan:
    """The pure half of `publish`: merge `local` into `service_parts` (None: not yet published).

    No I/O. A merge with an ERROR returns `aborted=True`, and nothing should then be sent.
    """
    local_tree = project_tree(local.prefix, local.parts)
    if service_parts is None:
        return PublishPlan(True, dict(local.parts), manifest_for(local_tree))
    diagnostics: list[Diagnostic] = []
    service_tree = project_tree(local.prefix, service_parts)
    if record is None:
        diagnostics.append(
            Diagnostic(
                Code.PUBLISH_NO_RECORD,
                Severity.INFO,
                record_key,
                f"no entry in {RECORD_PATH}: objects the service has and the project lacks are "
                "kept, and service edits to generated objects could not be detected this once",
                remedy=f"commit the {RECORD_PATH} this publish writes",
            )
        )
    merged = merge_trees(
        local_tree,
        service_tree,
        ownership(local_tree, service_tree, record),
        model_name=local.name,
        ctx=ctx,
        keep_orphans=keep_orphans,
        respect_edits=respect_edits,
    )
    diagnostics.extend(merged.diagnostics)
    if merged.aborted:
        return PublishPlan(False, {}, merged.manifest, diagnostics, aborted=True)
    parts = {p: d for p, d in service_parts.items() if local.prefix + p not in merged.deletes}
    for path, text in merged.files.items():
        if path != MANIFEST_PATH and path.startswith(local.prefix):
            parts[path.removeprefix(local.prefix)] = text.encode("utf-8")
    return PublishPlan(False, parts, merged.manifest, diagnostics)


def publish(
    project_dir: Path,
    *,
    workspace: str,
    client: FabricClient,
    dataset_name: str | None = None,
    connection_id: str | None = None,
    bind: bool = True,
    refresh: bool = False,
    keep_orphans: bool = False,
    respect_edits: bool = False,
    dry_run: bool = False,
    ctx: GenerationContext | None = None,
) -> PublishResult:
    """Publish `project_dir`'s semantic model to `workspace`; see the module docstring.

    Raises `PublishError` for a failed step, and `ValueError` for a project it cannot read.
    A merge with an ERROR stops before anything is sent; the result carries its diagnostics.
    """
    redact = client.redactor
    local = read_local_model(project_dir)
    name = dataset_name or local.name
    result = PublishResult(workspace, name, created=False, dry_run=dry_run)
    record_key = f"{workspace}/{name}"
    records = read_records(project_dir)

    ws = client.workspace(workspace)
    existing = client.semantic_model(ws["id"], name)
    service_parts = (
        client.get_definition(ws["id"], existing["id"]) if existing is not None else None
    )
    plan = plan_publish(
        local,
        service_parts,
        records.get(record_key),
        record_key=record_key,
        ctx=ctx,
        keep_orphans=keep_orphans,
        respect_edits=respect_edits,
    )
    result.created = plan.created
    result.diagnostics.extend(plan.diagnostics)
    if plan.aborted:
        result.diagnostics = [redact.diagnostic(d) for d in result.diagnostics]
        return result
    parts = plan.parts
    manifest = plan.manifest

    result.parts = sorted(parts)
    connection = None
    if bind and not dry_run:
        connection = _connection_for(client, local, connection_id)
    if dry_run:
        result.diagnostics = [redact.diagnostic(d) for d in result.diagnostics]
        return result

    if existing is None:
        client.create(ws["id"], name, parts)
        created = client.semantic_model(ws["id"], name)
        if created is None:
            raise _error(
                Code.PUBLISH_OPERATION_FAILED,
                name,
                "the create finished but the semantic model is not listed",
            )
        model_id = str(created["id"])
    else:
        model_id = str(existing["id"])
        client.update_definition(ws["id"], model_id, name, parts)

    try:
        published = project_tree(local.prefix, client.get_definition(ws["id"], model_id))
    except PublishError as exc:
        result.diagnostics.append(
            Diagnostic(
                Code.PUBLISH_OPERATION_FAILED,
                Severity.WARNING,
                record_key,
                f"published, but the definition could not be read back, so {RECORD_PATH} was not "
                "updated; the next publish will treat this one as unrecorded",
                detail=exc.diagnostic.detail or exc.diagnostic.message,
            )
        )
    else:
        records[record_key] = rehash(manifest, published)
        record_file = project_dir / RECORD_PATH
        record_file.parent.mkdir(parents=True, exist_ok=True)
        record_file.write_text(render_records(records), encoding="utf-8", newline="\n")
        result.record_written = True

    if connection is not None:
        client.bind(ws["id"], model_id, connection)
    if refresh:
        client.refresh(ws["id"], model_id, name)
    result.diagnostics = [redact.diagnostic(d) for d in result.diagnostics]
    return result


def _connection_for(
    client: FabricClient, local: LocalModel, connection_id: str | None
) -> dict[str, Any]:
    if connection_id:
        return client.connection(connection_id)
    sources = snowflake_sources(local)
    if len(sources) != 1:
        raise _error(
            Code.PUBLISH_CONNECTION_NOT_FOUND,
            local.name,
            f"the model's partitions connect to {len(sources)} Snowflake "
            "server/warehouse pairs, so the connection cannot be chosen from them",
            detail="; ".join(sorted(f"{s};{w}" for s, w in sources)),
            remedy="pass --connection-id",
        )
    server, warehouse = next(iter(sources))
    return client.snowflake_connection(server, warehouse)


def default_tokens(
    auth: str, transport: Transport, redactor: Redactor, env: Mapping[str, str] | None = None
) -> TokenProvider:
    if auth == "azure-cli":
        return azure_cli_tokens(redactor)
    return service_principal_tokens(os.environ if env is None else env, transport, redactor)
