"""Load role-based LLM settings and create provider chat models."""

from __future__ import annotations

import json
import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langchain.chat_models import init_chat_model
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_openai import ChatOpenAI

DEFAULT_MODEL = "openai:gpt-4.1-mini"
SKILL_NAME_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")


def _role_name(role: str) -> str:
    return role.strip().lower().replace("-", "_")


def _env_prefix(role: str) -> str:
    return _role_name(role).upper()


def _first_env(*names: str) -> str | None:
    for name in names:
        value = os.getenv(name)
        if value is not None and value.strip():
            return value.strip()
    return None


def _config_path() -> Path:
    return Path(os.getenv("LLM_CONFIG_FILE", "llm-config.toml")).resolve()


def load_llm_config(path: str | Path | None = None) -> dict[str, Any]:
    """Read and minimally validate the central TOML configuration."""
    config_path = Path(path).resolve() if path else _config_path()
    if not config_path.is_file():
        return {"defaults": {}, "agents": {}, "mcp_servers": {}}
    with config_path.open("rb") as handle:
        data = tomllib.load(handle)
    defaults = data.get("defaults", {})
    agents = data.get("agents", {})
    mcp_servers = data.get("mcp_servers", {})
    if not isinstance(defaults, dict) or not isinstance(agents, dict):
        raise ValueError("llm-config.toml requires [defaults] and [agents.*] tables")
    if any(not isinstance(value, dict) for value in agents.values()):
        raise ValueError("every [agents.<role>] entry must be a TOML table")
    if not isinstance(mcp_servers, dict) or any(
        not isinstance(value, dict) for value in mcp_servers.values()
    ):
        raise ValueError("every [mcp_servers.<name>] entry must be a TOML table")
    return {"defaults": defaults, "agents": agents, "mcp_servers": mcp_servers}


def role_config(role: str) -> dict[str, Any]:
    config = load_llm_config()
    defaults = config["defaults"]
    role_values = config["agents"].get(_role_name(role), {})
    return {**defaults, **role_values}


def get_role_model(
    role: str,
    fallback: str = DEFAULT_MODEL,
    model_env: str | None = None,
) -> str:
    """Resolve a model with role env override, then TOML, then legacy defaults."""
    prefix = _env_prefix(role)
    configured = role_config(role).get("model")
    return (
        _first_env(model_env or f"{prefix}_MODEL")
        or (str(configured).strip() if configured else None)
        or _first_env("MODEL")
        or fallback
    )


def get_role_option(role: str, key: str, env_name: str | None = None) -> Any:
    """Read a non-secret role option with an optional environment override."""
    if env_name and (value := _first_env(env_name)) is not None:
        return value
    return role_config(role).get(key)


def get_role_prompt(role: str, fallback: str) -> str:
    """Resolve a role-specific system prompt from the central configuration."""
    value = get_role_option(role, "system_prompt")
    if value is None:
        return fallback
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"agents.{_role_name(role)}.system_prompt must be a non-empty string")
    return value.strip()


def get_role_description(role: str, fallback: str) -> str:
    value = get_role_option(role, "description")
    if value is None:
        return fallback
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"agents.{_role_name(role)}.description must be a non-empty string")
    return value.strip()


def get_role_skills(role: str) -> list[str] | None:
    """Return the configured skill allowlist, or None when assignments are API-managed."""
    value = role_config(role).get("skills")
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"agents.{_role_name(role)}.skills must be an array of skill names")
    normalized = list(dict.fromkeys(item.strip() for item in value if item.strip()))
    invalid = [item for item in normalized if not SKILL_NAME_PATTERN.fullmatch(item)]
    if invalid:
        raise ValueError(
            f"agents.{_role_name(role)}.skills contains invalid names: {', '.join(invalid)}"
        )
    return normalized


def get_role_skills_mode(role: str) -> str:
    """Select configured, API-managed, or merged skill assignment behavior."""
    value = role_config(role).get("skills_mode")
    if value is None:
        return "configured" if get_role_skills(role) is not None else "managed"
    if not isinstance(value, str) or value not in {"configured", "managed", "merge"}:
        raise ValueError(
            f"agents.{_role_name(role)}.skills_mode must be configured, managed, or merge"
        )
    return value


def _json_mapping(raw: str | None, setting: str) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{setting} must be a valid JSON object") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{setting} must be a JSON object")
    return value


def _mapping(value: Any, setting: str) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError(f"{setting} must be a TOML table")
    return value


def _int_setting(value: Any, default: int, setting: str) -> int:
    if value is None:
        return default
    try:
        return max(0, int(value))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{setting} must be an integer") from exc


def _float_setting(
    value: Any,
    default: float,
    setting: str,
    *,
    minimum: float = 0.1,
) -> float:
    if value is None:
        return default
    try:
        return max(minimum, float(value))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{setting} must be a number") from exc


def _openai_model_name(model: str) -> str:
    for prefix in ("openai:", "openai/"):
        if model.startswith(prefix):
            return model[len(prefix) :]
    return model


@dataclass(frozen=True, slots=True)
class LLMSettings:
    role: str
    model: str
    base_url: str | None
    api_key: str | None
    api_key_env: str
    timeout: float
    max_retries: int
    temperature: float | None
    default_headers: dict[str, str] | None
    extra_body: dict[str, Any] | None

    @property
    def is_openai_compatible(self) -> bool:
        return self.base_url is not None

    @property
    def safe_label(self) -> str:
        endpoint = self.base_url or "provider-default"
        return f"{self.role}:{self.model}@{endpoint}"


def resolve_llm_settings(role: str, model: str | None = None) -> LLMSettings:
    """Resolve central file settings with optional environment overrides."""
    role_name = _role_name(role)
    prefix = _env_prefix(role)
    config = role_config(role)
    resolved_model = model or get_role_model(role)

    configured_base_url = str(config.get("base_url", "")).strip()
    base_url = (
        _first_env(f"{prefix}_OPENAI_BASE_URL", "OPENAI_COMPATIBLE_BASE_URL")
        or configured_base_url
        or None
    )
    api_key_env = str(config.get("api_key_env", "OPENAI_API_KEY")).strip() or "OPENAI_API_KEY"
    api_key = (
        _first_env(f"{prefix}_OPENAI_API_KEY")
        or _first_env(api_key_env)
        or _first_env("OPENAI_COMPATIBLE_API_KEY", "OPENAI_API_KEY")
    )

    timeout_value = _first_env(
        f"{prefix}_OPENAI_TIMEOUT_SECONDS",
        "OPENAI_COMPATIBLE_TIMEOUT_SECONDS",
    )
    retries_value = _first_env(
        f"{prefix}_OPENAI_MAX_RETRIES",
        "OPENAI_COMPATIBLE_MAX_RETRIES",
    )
    headers_env = _first_env(
        f"{prefix}_OPENAI_HEADERS_JSON",
        "OPENAI_COMPATIBLE_HEADERS_JSON",
    )
    extra_env = _first_env(
        f"{prefix}_OPENAI_EXTRA_BODY_JSON",
        "OPENAI_COMPATIBLE_EXTRA_BODY_JSON",
    )
    headers = (
        _json_mapping(headers_env, f"{prefix}_OPENAI_HEADERS_JSON")
        if headers_env
        else _mapping(config.get("headers"), f"agents.{role_name}.headers")
    )
    if headers is not None and not all(
        isinstance(key, str) and isinstance(value, str) for key, value in headers.items()
    ):
        raise ValueError(f"headers for role '{role_name}' must contain string values")
    extra_body = (
        _json_mapping(extra_env, f"{prefix}_OPENAI_EXTRA_BODY_JSON")
        if extra_env
        else _mapping(config.get("extra_body"), f"agents.{role_name}.extra_body")
    )

    temperature_raw = config.get("temperature")
    temperature = None if temperature_raw is None else _float_setting(
        temperature_raw,
        0.0,
        f"agents.{role_name}.temperature",
        minimum=0.0,
    )
    return LLMSettings(
        role=role_name,
        model=resolved_model,
        base_url=base_url.rstrip("/") if base_url else None,
        api_key=api_key,
        api_key_env=api_key_env,
        timeout=_float_setting(
            timeout_value if timeout_value is not None else config.get("timeout_seconds"),
            120.0,
            f"agents.{role_name}.timeout_seconds",
        ),
        max_retries=_int_setting(
            retries_value if retries_value is not None else config.get("max_retries"),
            2,
            f"agents.{role_name}.max_retries",
        ),
        temperature=temperature,
        default_headers=headers,
        extra_body=extra_body,
    )


def build_chat_model(role: str, model: str | None = None) -> BaseChatModel:
    """Build a provider model or ChatOpenAI pointed at a compatible API."""
    settings = resolve_llm_settings(role, model)
    uses_openai_client = settings.is_openai_compatible or settings.model.startswith(
        ("openai:", "openai/")
    )
    if not uses_openai_client:
        kwargs: dict[str, Any] = {
            "timeout": settings.timeout,
            "max_retries": settings.max_retries,
        }
        if settings.temperature is not None:
            kwargs["temperature"] = settings.temperature
        return init_chat_model(settings.model, **kwargs)

    return ChatOpenAI(
        model=_openai_model_name(settings.model),
        base_url=settings.base_url,
        api_key=settings.api_key or "local-not-required",
        timeout=settings.timeout,
        max_retries=settings.max_retries,
        temperature=settings.temperature,
        default_headers=settings.default_headers,
        extra_body=settings.extra_body,
    )
