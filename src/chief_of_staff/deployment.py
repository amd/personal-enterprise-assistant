# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Public, credential-free metadata used to construct the onboarding sequence."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .platforms import local_app_data, packaged_mac


class ProfileError(ValueError):
    """Invalid administrator configuration; messages never include supplied values."""


AUTH_METHODS = {
    "gateway": {"api-key", "bearer-key"},
    "jira": {"mcp-basic", "mcp-pat", "cloud-api-token"},
    "outlook": {"unavailable"},
    "microsoft": {"device-code"},
    "gmail": {"app-password"},
    "github": {"pat"},
    "hackernews": {"none"},
}

# The desktop exposes exactly these profiles and jobs. Keep the deployment
# vocabulary here so a distributor cannot configure a route that no running
# build knows how to apply. `dictate` remains a legacy runtime tag but does
# not belong to the user-facing routing profiles after #41.
ROUTING_PROFILE_NAMES = ("private", "balanced", "turbo")
ROUTING_TAG_NAMES = (
    "classify",
    "extract",
    "associate",
    "summarize",
    "rank",
    "code_review",
    "chat",
)
ProfileName = Literal["private", "balanced", "turbo"]


def _visible_model_name(value: str) -> str:
    if not value.strip() or not value.isprintable():
        raise ValueError("model must contain visible text")
    return value


class LocalRouteTarget(BaseModel):
    """A deployment default that Lemonade serves on this machine."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["local"]
    model: str = Field(min_length=1, max_length=256)

    _model_is_visible = field_validator("model")(_visible_model_name)


class GatewayRouteTarget(BaseModel):
    """A deployment default served by one verified account and one route."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["gateway"]
    connection_id: str = Field(alias="connectionId", pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    model: str = Field(min_length=1, max_length=256)
    route: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,63}$")

    _model_is_visible = field_validator("model")(_visible_model_name)


RoutingTarget = Annotated[
    LocalRouteTarget | GatewayRouteTarget,
    Field(discriminator="kind"),
]


class RoutingProfileDefaults(BaseModel):
    """Optional per-job deployment defaults for one selectable profile."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    classify: RoutingTarget | None = None
    extract: RoutingTarget | None = None
    associate: RoutingTarget | None = None
    summarize: RoutingTarget | None = None
    rank: RoutingTarget | None = None
    code_review: RoutingTarget | None = None
    chat: RoutingTarget | None = None

    def assignments(self) -> dict[str, RoutingTarget]:
        return {
            tag: target
            for tag in ROUTING_TAG_NAMES
            if (target := getattr(self, tag)) is not None
        }


class RoutingProfiles(BaseModel):
    """The three selectable default tables supplied by a distribution."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    private: RoutingProfileDefaults = Field(default_factory=RoutingProfileDefaults)
    balanced: RoutingProfileDefaults = Field(default_factory=RoutingProfileDefaults)
    turbo: RoutingProfileDefaults = Field(default_factory=RoutingProfileDefaults)


def _connection_schema(schema: dict[str, Any]) -> None:
    # Keep external validators and the app on the same type-specific contract.
    rules = []
    for kind, methods in AUTH_METHODS.items():
        fields: dict[str, Any] = {"authMethod": {"enum": sorted(methods)}}
        rule: dict[str, Any] = {"properties": fields}
        https_endpoint = {
            "properties": {"endpoint": {"type": "string", "format": "uri", "pattern": "^https://"}},
            "required": ["endpoint"],
        }
        if kind == "jira":
            rule.update(
                {
                    "if": {"properties": {"authMethod": {"const": "cloud-api-token"}}},
                    "then": {"properties": {"endpoint": {"type": "null"}}},
                    "else": https_endpoint,
                }
            )
        elif kind == "gateway":
            rule["allOf"] = [https_endpoint]
        else:
            fields["endpoint"] = {"type": "null"}
        if kind != "microsoft":
            fields["tenantId"] = {"type": "null"}
        rules.append({"if": {"properties": {"type": {"const": kind}}}, "then": rule})
    schema["allOf"] = rules


def _safe_https_url(url: str) -> str:
    if any(c.isspace() or not c.isprintable() or c in "\\?#" for c in url):
        raise ValueError("use an HTTPS URL without whitespace, query or fragment")
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise ValueError("invalid HTTPS authority or port") from None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or port == 0
        or not re.fullmatch(r"[a-zA-Z0-9.:-]+", parsed.hostname)
    ):
        raise ValueError("use a credential-free absolute HTTPS URL")
    return url


class GatewayRoute(BaseModel):
    """One declared surface of a gateway connection using its verified key."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    endpoint: str = Field(pattern=r"^https://")
    location: Literal["cloud", "onprem"] = "cloud"

    _endpoint_is_safe = field_validator("endpoint")(_safe_https_url)


class ConnectionSpec(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, json_schema_extra=_connection_schema
    )

    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    type: Literal["gateway", "jira", "outlook", "microsoft", "gmail", "github", "hackernews"]
    label: str = Field(min_length=1, max_length=128)
    auth_method: Literal[
        "api-key",
        "bearer-key",
        "cloud-api-token",
        "mcp-basic",
        "mcp-pat",
        "unavailable",
        "device-code",
        "app-password",
        "pat",
        "none",
    ] = Field(alias="authMethod")
    endpoint: str | None = None
    location: Literal["cloud", "onprem"] = "cloud"
    routes: dict[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")], GatewayRoute] = Field(
        default_factory=dict, max_length=32
    )
    key_request_url: str | None = Field(default=None, alias="keyRequestUrl")
    instructions_markdown: str | None = Field(
        default=None, alias="instructionsMarkdown", max_length=4096
    )
    tenant_id: str | None = Field(
        default=None,
        alias="tenantId",
        pattern=r"^[a-fA-F0-9]{8}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{12}$",
    )

    @field_validator("label")
    @classmethod
    def visible_label(cls, label: str) -> str:
        if not label.strip() or not label.isprintable():
            raise ValueError("label must contain visible text")
        return label

    @field_validator("endpoint", "key_request_url")
    @classmethod
    def safe_url(cls, url: str | None) -> str | None:
        return _safe_https_url(url) if url is not None else None

    @field_validator("routes")
    @classmethod
    def valid_route_names(cls, routes: dict[str, GatewayRoute]) -> dict[str, GatewayRoute]:
        if any(not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name) for name in routes):
            raise ValueError("route names must use lowercase letters, digits, _ or -")
        return routes

    @model_validator(mode="after")
    def supported_settings(self) -> ConnectionSpec:
        if self.auth_method not in AUTH_METHODS[self.type]:
            raise ValueError("authMethod is unsupported for the selected type")
        if (self.endpoint is not None) != (
            self.auth_method in {"mcp-basic", "mcp-pat", "api-key", "bearer-key"}
        ):
            raise ValueError("only gateway and Jira MCP methods require a configured endpoint")
        if self.tenant_id and self.type != "microsoft":
            raise ValueError("only Microsoft supports tenantId")
        if self.location != "cloud" and self.type != "gateway":
            raise ValueError("only a gateway supports a non-cloud location")
        if self.routes:
            if self.type != "gateway" or self.endpoint is None:
                raise ValueError("only a gateway with an endpoint supports routes")
            primary = urlsplit(self.endpoint)
            primary_origin = (primary.scheme, primary.hostname, primary.port or 443)
            for route in self.routes.values():
                parsed = urlsplit(route.endpoint)
                if (parsed.scheme, parsed.hostname, parsed.port or 443) != primary_origin:
                    raise ValueError("gateway routes must use the same HTTPS origin as endpoint")
        return self

    def route_endpoint(self, route: str | None = None) -> str:
        """Return a declared route endpoint, or the connection's primary endpoint."""
        if route is None:
            if self.endpoint is None:
                raise ValueError("gateway has no endpoint")
            return self.endpoint
        return self.routes[route].endpoint

    def route_location(self, route: str | None = None) -> Literal["cloud", "onprem"]:
        return self.location if route is None else self.routes[route].location


class DeploymentProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[1] = Field(alias="schemaVersion")
    connections: Annotated[list[ConnectionSpec], Field(max_length=128)]
    default_profile: ProfileName = Field(default="balanced", alias="defaultProfile")
    routing_profiles: RoutingProfiles | None = Field(default=None, alias="routingProfiles")

    @field_validator("connections")
    @classmethod
    def unique_ids(cls, value: list[ConnectionSpec]) -> list[ConnectionSpec]:
        if len({c.id for c in value}) != len(value):
            raise ValueError("each connection id must be unique")
        return value

    @model_validator(mode="after")
    def routing_targets_exist(self) -> DeploymentProfile:
        if self.routing_profiles is None:
            return self
        connections = {connection.id: connection for connection in self.connections}
        for name in ROUTING_PROFILE_NAMES:
            defaults = getattr(self.routing_profiles, name)
            for target in defaults.assignments().values():
                if not isinstance(target, GatewayRouteTarget):
                    continue
                connection = connections.get(target.connection_id)
                if connection is None or connection.type != "gateway":
                    raise ValueError("gateway target references an unknown gateway connection")
                if target.route is not None and target.route not in connection.routes:
                    raise ValueError("gateway target references an unknown gateway route")
        return self

    @property
    def routing_enabled(self) -> bool:
        """Whether this document intentionally selects a routing profile."""
        return self.routing_profiles is not None or "default_profile" in self.model_fields_set

    @property
    def effective_routing_profiles(self) -> RoutingProfiles:
        """Sparse profile selection still inherits every build assignment."""
        return self.routing_profiles or RoutingProfiles()


def _unique_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ProfileError("duplicate JSON property")
        result[key] = value
    return result


def read_deployment(path: Path) -> DeploymentProfile:
    try:
        with path.open("rb") as stream:
            raw = stream.read(1_048_577)
        if len(raw) > 1_048_576:
            raise ProfileError("file exceeds 1 MiB")
        document = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_members)
        if isinstance(document, dict) and type(document.get("schemaVersion")) is not int:
            raise ProfileError("schemaVersion must be the integer 1")
        return DeploymentProfile.model_validate(document)
    except ValidationError as exc:
        problem = exc.errors(include_input=False, include_url=False)[0]
        # Extra keys could themselves be sensitive: do not echo their names.
        loc = problem["loc"][:-1] if problem["type"] == "extra_forbidden" else problem["loc"]
        field = ".".join(map(str, loc)) or "profile"
        raise ProfileError(f"{path}: {field}: {problem['msg']}") from None
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ProfileError(
            f"{path}: unreadable or malformed UTF-8 JSON ({type(exc).__name__})"
        ) from None
    except ProfileError as exc:
        raise ProfileError(f"{path}: {exc}") from None


def _requires_installed_profile() -> bool:
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\AMD\ChiefOfStaff\Installer",
                0,
                winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
            ) as key:
                marker, kind = winreg.QueryValueEx(key, "DeploymentProfile")
        except FileNotFoundError:
            return False
        except OSError:
            raise ProfileError("Cannot read installed deployment marker") from None
        if kind != winreg.REG_DWORD or marker != 1:
            raise ProfileError(
                "Invalid installed deployment marker; repair the distribution MSI"
            )
        return True
    else:
        return False


def load_deployment() -> DeploymentProfile:
    override = os.environ.get("COS_DEPLOYMENT_JSON")
    if override is not None:
        path = Path(override)
        if not path.is_absolute():
            raise ProfileError("COS_DEPLOYMENT_JSON must be an absolute file path")
        return read_deployment(path)
    for directory in (local_app_data(), os.environ.get("ProgramData")):
        if directory:
            path = Path(directory) / "ChiefOfStaff" / "deployment.json"
            if path.exists():
                return read_deployment(path)
    # A Mac app has no installer to write those folders, so a distributor adds the
    # file to the app: Contents/Resources, beside the backend folder this runs from.
    if packaged_mac() and (path := Path(sys.executable).parents[1] / "deployment.json").exists():
        return read_deployment(path)
    if _requires_installed_profile():
        raise ProfileError(
            "Installed distribution requires deployment.json. Repair or upgrade using your "
            "organization's wrapper MSI; the legacy deployment.env contains no connection list."
        )
    return DeploymentProfile.model_validate(
        {
            "schemaVersion": 1,
            "connections": [
                {
                    "id": "outlook",
                    "type": "outlook",
                    "label": "Outlook.com",
                    "authMethod": "unavailable",
                },
                {"id": "gmail", "type": "gmail", "label": "Gmail", "authMethod": "app-password"},
                {
                    "id": "github",
                    "type": "github",
                    "label": "GitHub",
                    "authMethod": "pat",
                    "keyRequestUrl": "https://github.com/settings/personal-access-tokens",
                    "instructionsMarkdown": (
                        "Create a fine-grained token. Public repositories need no additional "
                        "permissions. "
                        "For private repositories, grant read access to **Metadata**, "
                        "**Pull requests** "
                        "and **Issues** for the repositories you want to watch."
                    ),
                },
                {
                    "id": "jira-cloud",
                    "type": "jira",
                    "label": "Jira Cloud",
                    "authMethod": "cloud-api-token",
                    "keyRequestUrl": "https://id.atlassian.com/manage-profile/security/api-tokens",
                    "instructionsMarkdown": (
                        "Connect your Atlassian Cloud site using your account email "
                        "and a classic API token."
                    ),
                },
                {
                    "id": "hackernews",
                    "type": "hackernews",
                    "label": "Hacker News",
                    "authMethod": "none",
                    "instructionsMarkdown": "Choose the topics you want to follow in Settings.",
                },
            ],
        }
    )
