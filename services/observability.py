"""Configurable LangSmith observability helpers."""

import os
from typing import Any


def configure_langsmith() -> dict[str, Any]:
    """Normalize LangSmith environment variables without exposing secrets."""
    api_key = (
        os.getenv("LANGCHAIN_API_KEY")
        or os.getenv("LANGSMITH_API_KEY")
        or ""
    ).strip()

    tracing_flag = (
        os.getenv("LANGCHAIN_TRACING_V2")
        or os.getenv("LANGSMITH_TRACING")
        or "false"
    ).strip().lower()

    project = (
        os.getenv("LANGCHAIN_PROJECT")
        or os.getenv("LANGSMITH_PROJECT")
        or "tripmate-ai"
    ).strip()

    enabled = bool(api_key) and tracing_flag in {"true", "1", "yes", "on"}

    if enabled:
        os.environ.setdefault("LANGCHAIN_TRACING_V2", "true")
        os.environ.setdefault("LANGCHAIN_API_KEY", api_key)
        os.environ.setdefault("LANGCHAIN_PROJECT", project)

    return {
        "enabled": enabled,
        "project": project if enabled else None,
    }


def get_observability_status() -> dict[str, Any]:
    """Return safe observability status for health/status endpoints."""
    return configure_langsmith()


def build_run_config(
    thread_id: str,
    run_name: str = "tripmate_workflow",
    tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build LangGraph runnable config with thread_id and LangSmith metadata."""
    status = configure_langsmith()
    config: dict[str, Any] = {
        "configurable": {"thread_id": thread_id},
        "run_name": run_name,
        "tags": tags or ["tripmate-ai"],
        "metadata": {
            "thread_id": thread_id,
            "langsmith_enabled": status["enabled"],
            **(metadata or {}),
        },
    }
    return config
