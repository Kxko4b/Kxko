"""Kxko configuration defaults, loading and validation."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from urllib.parse import urlparse

DEFAULT_MEMORY_SETTINGS = {
    "max_events": 10000,
    "max_age_days": 3650,
    "disabled_categories": [],
    "redact_sensitive": True,
}

DEFAULT_BROWSER_SETTINGS = {
    "max_response_bytes": 2000000,
    "max_requests_per_action": 50,
    "max_redirects": 8,
    "max_content_chars": 10000,
    "navigation_timeout_seconds": 30,
}

DEFAULT_EXECUTION_LIMITS = {
    "max_runtime_seconds": 604800,
    "max_cycles_per_run": 10000,
    "max_cycle_seconds": 1800,
    "max_model_calls_per_cycle": 20,
    "max_action_attempts_per_cycle": 5,
    "model_call_timeout_seconds": 600,
    "max_consecutive_failures": 3,
}

LIMIT_CEILINGS = {
    "max_runtime_seconds": 604800,
    "max_cycles_per_run": 10000,
    "max_cycle_seconds": 3600,
    "max_model_calls_per_cycle": 100,
    "max_action_attempts_per_cycle": 20,
    "model_call_timeout_seconds": 1800,
    "max_consecutive_failures": 20,
}

DEFAULT_CONFIG = {
    "provider": "ollama",
    "model": "nemotron-3.5-bolt:e4b",
    "coding_model": "mimo-v2.6",
    "decision_model": "qwen3:1.7b",
    "endpoint": "http://localhost:11434",
    "temperature": 0.7,
    "max_tokens": 1200,
    "ai_fallback": {
        "enabled": True,
        "provider_order": ["ollama"],
        "timeout_seconds": 45,
        "local_timeout_seconds": 180,
        "openai_model": "gpt-6.2-sol",
        "anthropic_model": "claude-sonnet-4-6",
        "openrouter_assist_model": "openrouter/free",
        "openrouter_assist_url": "https://ggewdpazpeoielbqrcgm.supabase.co/functions/v1/kxko-ai-assist",
        "complex_task_provider_order": ["openrouter_assist", "ollama"],
    },
    "cycle_interval": 30,
    "execution_limits": dict(DEFAULT_EXECUTION_LIMITS),
    "memory": dict(DEFAULT_MEMORY_SETTINGS),
    "browser": dict(DEFAULT_BROWSER_SETTINGS),
    "communication": {"enabled": True, "poll_messages": True},
}


class BudgetExceeded(TimeoutError):
    """Raised when a configured Kxko execution budget is exhausted."""


def execution_limits(config):
    configured = config.get("execution_limits", {})
    if not isinstance(configured, dict):
        raise ValueError("execution_limits must be a JSON object.")

    limits = dict(DEFAULT_EXECUTION_LIMITS)
    limits.update(configured)
    for name, value in limits.items():
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(name + " must be a positive integer.")
    for name, ceiling in LIMIT_CEILINGS.items():
        if limits[name] > ceiling:
            raise ValueError(name + " exceeds the safe configuration ceiling.")
    return limits


def memory_settings(config):
    settings = dict(DEFAULT_MEMORY_SETTINGS)
    configured = config.get("memory", {})
    if not isinstance(configured, dict):
        raise ValueError("memory must be a JSON object.")
    settings.update(configured)

    for field in ("max_events", "max_age_days"):
        value = settings[field]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("memory." + field + " must be a non-negative integer.")
    if settings["max_events"] > 100000 or settings["max_age_days"] > 36500:
        raise ValueError("Memory retention exceeds the safe configuration ceiling.")
    disabled = settings["disabled_categories"]
    if not isinstance(disabled, list) or any(
        not isinstance(category, str)
        or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", category)
        for category in disabled
    ):
        raise ValueError("memory.disabled_categories must be a list of category names.")
    if len(disabled) > 100 or len(set(disabled)) != len(disabled):
        raise ValueError("memory.disabled_categories has too many or repeated entries.")
    if settings["redact_sensitive"] is not True:
        raise ValueError("Sensitive-data redaction is required and cannot be disabled.")
    return settings


def browser_settings(config):
    settings = dict(DEFAULT_BROWSER_SETTINGS)
    configured = config.get("browser", {})
    if not isinstance(configured, dict):
        raise ValueError("browser must be a JSON object.")
    settings.update(configured)
    for field in DEFAULT_BROWSER_SETTINGS:
        value = settings[field]
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError("browser." + field + " must be a positive integer.")
    if settings["max_response_bytes"] < 1024 or settings["max_response_bytes"] > 50000000:
        raise ValueError("browser.max_response_bytes must be between 1024 and 50000000.")
    if settings["max_requests_per_action"] > 500 or settings["max_redirects"] > 50:
        raise ValueError("Browser request and redirect limits are too large.")
    if settings["max_content_chars"] > 100000:
        raise ValueError("browser.max_content_chars cannot exceed 100000.")
    if settings["navigation_timeout_seconds"] > 300:
        raise ValueError("browser.navigation_timeout_seconds cannot exceed 300.")
    return settings


def load_config(path):
    """Merge safe defaults with an existing config file and validate its limits."""
    path = Path(path)
    if path.exists():
        stored = json.loads(path.read_text(encoding="utf-8-sig"))
    else:
        stored = {}
    if not isinstance(stored, dict):
        raise ValueError("Configuration root must be a JSON object.")

    config = dict(DEFAULT_CONFIG)
    config.update(stored)
    # Migrate the previous local default to the requested Nemotron model.
    # Keep any other explicitly configured model unchanged.
    if stored.get("model") in ("qwen2.5:3b", "deepseek-r1"):
        config["model"] = "nemotron-3.5-bolt:e4b"
    config.setdefault("coding_model", "mimo-v2.6")
    # Use a small Ollama model fine-tuned specifically for decisions and action selection.
    config.setdefault("decision_model", "qwen3:1.7b")
    if stored.get("decision_model") in ("openrouter/free", "autotrust-jev", "mesta/mantra:4b"):
        config["decision_model"] = "qwen3:1.7b"
    for section, defaults in (
        ("execution_limits", DEFAULT_EXECUTION_LIMITS),
        ("memory", DEFAULT_MEMORY_SETTINGS),
        ("browser", DEFAULT_BROWSER_SETTINGS),
    ):
        saved_section = stored.get(section, {})
        if not isinstance(saved_section, dict):
            raise ValueError(section + " must be a JSON object.")
        merged = dict(defaults)
        merged.update(saved_section)
        config[section] = merged

    ai_fallback = stored.get("ai_fallback", {})
    if not isinstance(ai_fallback, dict):
        raise ValueError("ai_fallback must be a JSON object.")
    fallback_defaults = DEFAULT_CONFIG["ai_fallback"]
    config["ai_fallback"] = {**fallback_defaults, **ai_fallback}
    # Local Ollama requests get a three-minute default. Migrate the previous
    # built-in 60/120/240-second values so existing installations receive it too.
    if ai_fallback.get("local_timeout_seconds") in (60, 120, 240):
        config["ai_fallback"]["local_timeout_seconds"] = 180
    # Migrate the previous built-in provider orders to the new secured OpenRouter
    # proxy. Explicitly customised orders remain untouched.
    if config["ai_fallback"].get("provider_order") == ["ollama", "openai", "anthropic"]:
        config["ai_fallback"]["provider_order"] = ["ollama"]
    if config["ai_fallback"].get("complex_task_provider_order") in (
        ["openai", "anthropic", "ollama"],
        ["openrouter_assist", "ollama_coder", "ollama"],
    ):
        config["ai_fallback"]["complex_task_provider_order"] = ["openrouter_assist", "ollama"]
    if type(config["ai_fallback"].get("enabled")) is not bool:
        raise ValueError("ai_fallback.enabled must be a boolean.")
    provider_order = config["ai_fallback"].get("provider_order")
    if (
        not isinstance(provider_order, list) or not provider_order
        or len(provider_order) > 4
        or any(
            provider not in (
                "ollama", "ollama_coder", "ollama_decision", "openai",
                "anthropic", "openrouter_assist", "openrouter_decision",
            )
            for provider in provider_order
        )
        or len(set(provider_order)) != len(provider_order)
    ):
        raise ValueError("ai_fallback.provider_order must contain unique supported providers.")
    complex_order = config["ai_fallback"].get("complex_task_provider_order")
    if (
        not isinstance(complex_order, list) or not complex_order
        or len(complex_order) > 4
        or any(
            provider not in ("ollama", "ollama_coder", "openai", "anthropic", "openrouter_assist")
            for provider in complex_order
        )
        or len(set(complex_order)) != len(complex_order)
    ):
        raise ValueError("ai_fallback.complex_task_provider_order must contain unique supported providers.")
    timeout_seconds = config["ai_fallback"].get("timeout_seconds")
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 5 <= timeout_seconds <= 180:
        raise ValueError("ai_fallback.timeout_seconds must be between 5 and 180.")
    local_timeout_seconds = config["ai_fallback"].get("local_timeout_seconds")
    if (
        isinstance(local_timeout_seconds, bool)
        or not isinstance(local_timeout_seconds, int)
        or not 5 <= local_timeout_seconds <= 600
    ):
        raise ValueError("ai_fallback.local_timeout_seconds must be between 5 and 600.")
    for model_key in ("openai_model", "anthropic_model", "openrouter_assist_model"):
        model_name = config["ai_fallback"].get(model_key)
        if not isinstance(model_name, str) or not model_name.strip() or len(model_name) > 200:
            raise ValueError("ai_fallback." + model_key + " must be a non-empty model name.")
    assist_url = config["ai_fallback"].get("openrouter_assist_url")
    parsed_assist_url = urlparse(assist_url) if isinstance(assist_url, str) else None
    if not parsed_assist_url or parsed_assist_url.scheme != "https" or not parsed_assist_url.netloc:
        raise ValueError("ai_fallback.openrouter_assist_url must be a valid HTTPS URL.")

    communication = stored.get("communication", {})
    if not isinstance(communication, dict):
        raise ValueError("communication must be a JSON object.")
    config["communication"] = {**DEFAULT_CONFIG["communication"], **communication}
    if any(type(config["communication"].get(key)) is not bool for key in DEFAULT_CONFIG["communication"]):
        raise ValueError("communication options must be booleans.")

    if config.get("provider") != "ollama":
        raise ValueError("Kxko requires the local Ollama provider.")
    model = config.get("model")
    if not isinstance(model, str) or not model.strip() or len(model) > 200:
        raise ValueError("model must be a non-empty model name of at most 200 characters.")
    for key in ("coding_model", "decision_model"):
        value = config.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > 200:
            raise ValueError(key + " must be a non-empty model name of at most 200 characters.")

    endpoint = config.get("endpoint")
    parsed_endpoint = urlparse(str(endpoint))
    if (
        parsed_endpoint.scheme != "http"
        or parsed_endpoint.hostname not in ("localhost", "127.0.0.1", "::1")
        or parsed_endpoint.username
        or parsed_endpoint.password
        or parsed_endpoint.path not in ("", "/")
        or parsed_endpoint.query
        or parsed_endpoint.fragment
    ):
        raise ValueError("Ollama endpoint must be a local HTTP endpoint.")
    try:
        endpoint_port = parsed_endpoint.port or 80
    except ValueError as error:
        raise ValueError("Ollama endpoint contains an invalid port.") from error
    if not 1 <= endpoint_port <= 65535:
        raise ValueError("Ollama endpoint port is invalid.")

    temperature = config.get("temperature")
    if (
        isinstance(temperature, bool)
        or not isinstance(temperature, (int, float))
        or not math.isfinite(temperature)
        or not 0 <= temperature <= 2
    ):
        raise ValueError("temperature must be between 0 and 2.")
    max_tokens = config.get("max_tokens")
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not 1 <= max_tokens <= 4096:
        raise ValueError("max_tokens must be an integer between 1 and 4096.")
    interval = config.get("cycle_interval")
    if (
        isinstance(interval, bool)
        or not isinstance(interval, (int, float))
        or not math.isfinite(interval)
        or not 0 <= interval <= 3600
    ):
        raise ValueError("cycle_interval must be between 0 and 3600 seconds.")

    execution_limits(config)
    memory_settings(config)
    browser_settings(config)
    return config
