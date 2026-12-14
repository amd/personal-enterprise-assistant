# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Public, credential-free metadata used to construct the onboarding sequence."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator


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
        if url is None:
            return None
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
        return self


class DeploymentProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[1] = Field(alias="schemaVersion")
    connections: Annotated[list[ConnectionSpec], Field(max_length=128)]

    @field_validator("connections")
    @classmethod
    def unique_ids(cls, value: list[ConnectionSpec]) -> list[ConnectionSpec]:
        if len({c.id for c in value}) != len(value):
            raise ValueError("each connection id must be unique")
        return value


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
    if os.name != "nt":
        return False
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
        raise ProfileError("Invalid installed deployment marker; repair the distribution MSI")
    return True


def load_deployment() -> DeploymentProfile:
    override = os.environ.get("COS_DEPLOYMENT_JSON")
    if override is not None:
        path = Path(override)
        if not path.is_absolute():
            raise ProfileError("COS_DEPLOYMENT_JSON must be an absolute file path")
        return read_deployment(path)
    for variable in ("LOCALAPPDATA", "ProgramData"):
        if directory := os.environ.get(variable):
            path = Path(directory) / "ChiefOfStaff" / "deployment.json"
            if path.exists():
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
