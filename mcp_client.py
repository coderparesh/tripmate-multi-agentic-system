import asyncio
import json
import logging
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import certifi
from dotenv import load_dotenv
from langchain_groq import ChatGroq
from langchain_mcp_adapters.client import MultiServerMCPClient

logger = logging.getLogger(__name__)


# =========================================================
# Environment setup
# =========================================================

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

os.environ["SSL_CERT_FILE"] = certifi.where()
os.environ["REQUESTS_CA_BUNDLE"] = certifi.where()

TAVILY_API_KEY = os.getenv("TAVILY_API_KEY")

# Support both environment-variable names.
AVIATION_STACK_API_KEY = (
    os.getenv("AVIATION_STACK_API_KEY")
    or os.getenv("AVIATIONSTACK_API_KEY")
)

OPENWEATHER_API_KEY = os.getenv("OPENWEATHER_API_KEY")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")

WEATHER_SERVER_PATH = BASE_DIR / "custom_weather_mcp_server.py"
UVX_COMMAND = shutil.which("uvx") or "uvx"
MCP_TIMEOUT_SECONDS = float(os.getenv("MCP_TIMEOUT_SECONDS", "25"))
MCP_MAX_RETRIES = int(os.getenv("MCP_MAX_RETRIES", "2"))


def _require_env(name: str, value: str | None) -> str:
    """Return an environment value or raise a readable setup error."""

    if not value:
        raise RuntimeError(
            f"{name} is missing. "
            f"Add {name}=your_key to the project .env file."
        )

    return value


def _subprocess_env(**updates: str | None) -> dict[str, str]:
    """
    Preserve the current Windows/Conda environment and add MCP API keys.
    """

    env = os.environ.copy()

    for key, value in updates.items():
        if value:
            env[key] = value

    return env


GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")

# =========================================================
# LLM
# =========================================================

llm = ChatGroq(
    model=GROQ_MODEL,
    api_key=_require_env("GROQ_API_KEY", GROQ_API_KEY),
)


# =========================================================
# MCP client
# =========================================================

client = MultiServerMCPClient(
    {
        "tavily": {
            "transport": "streamable_http",
            "url": (
                "https://mcp.tavily.com/mcp/"
                f"?tavilyApiKey={TAVILY_API_KEY or ''}"
            ),
        },

        "aviationstack": {
            "transport": "stdio",
            "command": UVX_COMMAND,
            "args": [
                "aviationstack-mcp",
            ],
            "env": _subprocess_env(
                AVIATION_STACK_API_KEY=AVIATION_STACK_API_KEY,
            ),
        },

        "weather": {
            "transport": "stdio",

            # Uses the Python executable from the active Conda environment.
            "command": sys.executable,

            # Uses the weather server inside the current project folder.
            "args": [
                str(WEATHER_SERVER_PATH),
            ],

            "env": _subprocess_env(
                OPENWEATHER_API_KEY=OPENWEATHER_API_KEY,
            ),
        },
    }
)


async def _get_server_tool(
    server_name: str,
    tool_name: str,
):
    """
    Load one tool from one MCP server.

    This prevents a broken weather or AviationStack server from
    crashing an unrelated Tavily request.
    """

    if server_name == "tavily":
        _require_env(
            "TAVILY_API_KEY",
            TAVILY_API_KEY,
        )

    elif server_name == "aviationstack":
        _require_env(
            "AVIATION_STACK_API_KEY",
            AVIATION_STACK_API_KEY,
        )

        if shutil.which("uvx") is None:
            raise RuntimeError(
                "uvx was not found. Install uv, reopen the terminal, "
                "activate the travel environment, and run "
                "`uvx --version`."
            )

    elif server_name == "weather":
        _require_env(
            "OPENWEATHER_API_KEY",
            OPENWEATHER_API_KEY,
        )

        if not WEATHER_SERVER_PATH.is_file():
            raise FileNotFoundError(
                f"Weather MCP server not found: "
                f"{WEATHER_SERVER_PATH}"
            )

    # Important: load only the requested MCP server.
    tools = await client.get_tools(
        server_name=server_name,
    )

    tool = next(
        (
            item
            for item in tools
            if item.name == tool_name
        ),
        None,
    )

    if tool is None:
        available_tools = (
            ", ".join(
                sorted(item.name for item in tools)
            )
            or "none"
        )

        raise RuntimeError(
            f"MCP tool '{tool_name}' was not found "
            f"on server '{server_name}'. "
            f"Available tools: {available_tools}"
        )

    return tool


# =========================================================
# MCP connection test
# =========================================================

async def get_all_tools() -> None:
    """
    Test every MCP server independently.

    One failed server will not stop the remaining tests.
    """

    for server_name in (
        "tavily",
        "aviationstack",
        "weather",
    ):
        try:
            tools = await client.get_tools(
                server_name=server_name,
            )

            tool_names = (
                ", ".join(
                    tool.name
                    for tool in tools
                )
                or "no tools"
            )

            print(
                f"{server_name}: OK -> {tool_names}"
            )

        except Exception as exc:
            print(
                f"{server_name}: FAILED -> "
                f"{type(exc).__name__}: {exc}"
            )


async def _call_with_retry(
    server_name: str,
    tool_name: str,
    tool_args: dict[str, Any] | None = None,
) -> Any:
    """Invoke an MCP tool with timeout and exponential-backoff retries."""
    last_exc: Exception | None = None

    for attempt in range(MCP_MAX_RETRIES + 1):
        try:
            tool = await asyncio.wait_for(
                _get_server_tool(server_name, tool_name),
                timeout=MCP_TIMEOUT_SECONDS,
            )
            return await asyncio.wait_for(
                tool.ainvoke(tool_args or {}),
                timeout=MCP_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            last_exc = exc
            logger.warning(
                "MCP call failed (server=%s tool=%s attempt=%d/%d): %s",
                server_name,
                tool_name,
                attempt + 1,
                MCP_MAX_RETRIES + 1,
                type(exc).__name__,
            )
            if attempt < MCP_MAX_RETRIES:
                await asyncio.sleep(0.5 * (2**attempt))

    raise RuntimeError(
        f"MCP tool '{tool_name}' on server '{server_name}' failed after "
        f"{MCP_MAX_RETRIES + 1} attempts: {type(last_exc).__name__}: {last_exc}"
    ) from last_exc


# =========================================================
# Tavily MCP
# =========================================================

def parse_tavily_results(raw: Any) -> list[dict[str, str]]:
    """Extract validated hotel/travel search entries and http(s) URLs from Tavily output."""
    items: list[dict[str, Any]] = []
    if isinstance(raw, list):
        items = [item for item in raw if isinstance(item, dict)]
    elif isinstance(raw, dict):
        if isinstance(raw.get("results"), list):
            items = [item for item in raw["results"] if isinstance(item, dict)]
        else:
            items = [raw]
    elif isinstance(raw, str):
        try:
            decoded = json.loads(raw)
            return parse_tavily_results(decoded)
        except json.JSONDecodeError:
            return []

    validated: list[dict[str, str]] = []
    for item in items:
        url = str(item.get("url", "")).strip()
        if url and not (url.startswith("http://") or url.startswith("https://")):
            url = ""
        title = str(item.get("title", "")).strip()
        content = str(item.get("content", "") or item.get("snippet", "")).strip()
        if title or content:
            validated.append(
                {
                    "title": title or "Hotel Recommendation",
                    "url": url,
                    "content": content[:500],
                }
            )
    return validated


async def tavily_mcp_search(query: str):
    return await _call_with_retry(
        "tavily",
        "tavily_search",
        {"query": query},
    )


# =========================================================
# AviationStack MCP
# =========================================================

async def aviation_mcp_call(
    tool_name: str,
    tool_args: dict[str, Any] | None = None,
):
    return await _call_with_retry(
        "aviationstack",
        tool_name,
        tool_args or {},
    )


# =========================================================
# Weather MCP
# =========================================================

async def weather_mcp_search(city: str):
    return await _call_with_retry(
        "weather",
        "get_current_weather",
        {"city": city},
    )


async def forecast_mcp_search(city: str):
    return await _call_with_retry(
        "weather",
        "get_forecast",
        {"city": city},
    )


# =========================================================
# Destination extractor
# =========================================================

def extract_destination(query: str) -> str:
    prompt = f"""
Extract only the destination city or country from the travel request.

Travel request:
{query}

Return only the destination name.
Do not add any explanation.
"""

    response = llm.invoke(prompt)

    destination = str(
        response.content
    ).strip()

    if not destination:
        raise ValueError(
            "The destination could not be extracted."
        )

    return destination