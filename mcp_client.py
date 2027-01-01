import asyncio
import atexit
import json
import logging
import os
import re
import shutil
import sys
import threading
from pathlib import Path
from typing import Any

import certifi
from dotenv import load_dotenv
from langchain_core.tools import ToolException
from langchain_groq import ChatGroq
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools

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


class MCPPermanentError(RuntimeError):
    """An MCP failure that retrying cannot fix (bad key, plan limit, unknown city)."""


_PERMANENT_ERROR_PATTERN = re.compile(
    r"\b(?:401|403|404)\b|restricted|unauthori[sz]ed|invalid[ _](?:api|access)[ _]key"
    r"|cannot be empty|is too long|usage_limit|quota",
    re.IGNORECASE,
)


# Not used by this module, but never allowed into its error text either.
_OTHER_SECRET_NAMES = ("DATABASE_URL", "LANGSMITH_API_KEY", "LANGCHAIN_API_KEY", "STAY_API_KEY")


def redact_secrets(text: str) -> str:
    """Remove secrets from text that may reach clients, checkpoints, logs, or prompts."""
    for secret in (
        TAVILY_API_KEY,
        AVIATION_STACK_API_KEY,
        OPENWEATHER_API_KEY,
        GROQ_API_KEY,
        *(os.getenv(name) for name in _OTHER_SECRET_NAMES),
    ):
        if secret:
            text = text.replace(secret, "[REDACTED]")
    return text


def _decode_json(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def unwrap_mcp_result(raw: Any) -> Any:
    """Convert MCP text content blocks into the JSON value (or text) they carry.

    langchain-mcp-adapters returns ``[{"type": "text", "text": "<json>"}]``
    rather than the tool's own dict/list.
    """
    if isinstance(raw, str):
        return _decode_json(raw)

    if (
        isinstance(raw, list)
        and raw
        and all(isinstance(block, dict) and block.get("type") == "text" for block in raw)
    ):
        decoded = [_decode_json(str(block.get("text", ""))) for block in raw]
        if len(decoded) == 1:
            return decoded[0]
        if all(isinstance(value, str) for value in decoded):
            return "\n".join(decoded)
        return decoded

    return raw


def _require_env(name: str, value: str | None) -> str:
    """Return an environment value or raise a readable setup error."""

    if not value:
        raise MCPPermanentError(
            f"{name} is missing. "
            f"Add {name}=your_key to the project .env file."
        )

    return value


# Certificate paths are not secret and are needed for HTTPS.
_SHARED_ENV_NAMES = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE")


def _subprocess_env(**required: str | None) -> dict[str, str]:
    """
    Return only the variables one MCP server needs.

    Never copy os.environ here: it holds the database URL and every API key.
    The MCP library adds the basic system variables (PATH, home, temp) itself.
    """

    env = {name: os.environ[name] for name in _SHARED_ENV_NAMES if name in os.environ}

    for key, value in required.items():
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
    max_retries=5,
)


# =========================================================
# MCP client
# =========================================================

client = MultiServerMCPClient(
    {
        "tavily": {
            "transport": "streamable_http",
            "url": "https://mcp.tavily.com/mcp/",
            # Sent as a header because URLs are written to HTTP logs.
            "headers": (
                {"Authorization": f"Bearer {TAVILY_API_KEY}"} if TAVILY_API_KEY else {}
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
                # PostgreSQL is the weather cache. The long-running server must
                # not add a second, in-memory one that would serve older data.
                WEATHER_CACHE_TTL_SECONDS="0",
            ),
        },
    },
    # Raise tool errors instead of returning them as ordinary result text;
    # otherwise failed calls look like live data and are never retried.
    handle_tool_errors=False,
)


# =========================================================
# Persistent MCP sessions
# =========================================================

# Servers kept running between calls. Others start a process per call.
_PERSISTENT_SERVERS = frozenset({"weather"})


class _Connection:
    def __init__(self) -> None:
        self.ready: asyncio.Future = asyncio.get_running_loop().create_future()
        self.stop = asyncio.Event()
        self.in_flight = 0
        self.retired = False


class _PersistentSession:
    """One long-lived MCP server process, shared by every request.

    Agents call ``asyncio.run`` once per lookup, and a session only works on the
    event loop that opened it, so the session lives on its own loop in a
    background thread. A session that fails is retired and replaced; it is closed
    once the calls still using it have finished.
    """

    def __init__(self, server_name: str) -> None:
        self.server_name = server_name
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._connection: _Connection | None = None
        self._owners: dict[asyncio.Task, _Connection] = {}

    def _event_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is None:
                # Windows can only start subprocesses from a Proactor loop.
                factory = asyncio.ProactorEventLoop if sys.platform == "win32" else asyncio.new_event_loop
                self._loop = factory()
                self._thread = threading.Thread(
                    target=self._loop.run_forever, name=f"mcp-{self.server_name}", daemon=True
                )
                self._thread.start()
            return self._loop

    async def call(self, tool_name: str, tool_args: dict[str, Any]) -> Any:
        future = asyncio.run_coroutine_threadsafe(
            self._call(tool_name, tool_args), self._event_loop()
        )
        # Cancelling the wait (a timeout) also cancels the call on the session loop.
        return await asyncio.wrap_future(future)

    def warm_up(self) -> None:
        """Start the server process in the background, without waiting for it."""
        asyncio.run_coroutine_threadsafe(self._warm_up(), self._event_loop())

    async def _warm_up(self) -> None:
        try:
            await asyncio.shield(self._open().ready)
        except Exception as exc:
            # Not fatal: the next lookup starts the server again.
            logger.warning("MCP warm-up of '%s' failed: %s", self.server_name, type(exc).__name__)

    def _open(self) -> _Connection:
        """Return the live connection, starting one if needed. Session loop only."""
        connection = self._connection
        if connection is None or connection.retired:
            connection = self._connection = _Connection()
            owner = asyncio.create_task(self._own(connection))
            self._owners[owner] = connection
            owner.add_done_callback(self._owners.pop)
        return connection

    async def _call(self, tool_name: str, tool_args: dict[str, Any]) -> Any:
        connection = self._open()
        connection.in_flight += 1
        try:
            # Shielded so one caller's timeout does not cancel start-up for the others.
            tools = await asyncio.shield(connection.ready)
            tool = tools.get(tool_name)
            if tool is None:
                raise RuntimeError(
                    f"MCP tool '{tool_name}' was not found on server '{self.server_name}'."
                )
            return await tool.ainvoke(tool_args)
        except ToolException:
            raise  # The tool reported an error; the session itself is fine.
        except BaseException:
            connection.retired = True
            raise
        finally:
            connection.in_flight -= 1
            if connection.retired and not connection.in_flight:
                connection.stop.set()

    async def _own(self, connection: _Connection) -> None:
        """Open and close the session in one task, as the MCP library requires."""
        try:
            async with client.session(self.server_name) as session:
                tools = await load_mcp_tools(session, handle_tool_errors=False)
                connection.ready.set_result({tool.name: tool for tool in tools})
                await connection.stop.wait()
        except Exception as exc:
            connection.retired = True
            if not connection.ready.done():
                connection.ready.set_exception(exc)
            else:
                logger.warning("MCP session '%s' closed: %s", self.server_name, type(exc).__name__)

    async def _shutdown(self) -> None:
        for connection in self._owners.values():
            connection.retired = True
            connection.stop.set()
        if self._owners:
            _, unfinished = await asyncio.wait(list(self._owners), timeout=5)
            for owner in unfinished:
                owner.cancel()

    def close(self) -> None:
        """Stop the server process and the background thread. Safe to call twice."""
        with self._lock:
            loop, thread = self._loop, self._thread
            self._loop = self._thread = None
        if loop is None:
            return
        try:
            asyncio.run_coroutine_threadsafe(self._shutdown(), loop).result(timeout=10)
        except Exception as exc:
            logger.warning("Closing MCP session '%s' failed: %s", self.server_name, type(exc).__name__)
        finally:
            loop.call_soon_threadsafe(loop.stop)
            thread.join(timeout=5)
            self._connection = None


class _PersistentTool:
    def __init__(self, session: _PersistentSession, name: str) -> None:
        self.session, self.name = session, name

    async def ainvoke(self, tool_args: dict[str, Any]) -> Any:
        return await self.session.call(self.name, tool_args)


_sessions = {name: _PersistentSession(name) for name in _PERSISTENT_SERVERS}


def warm_up_mcp_sessions() -> None:
    """Start persistent MCP servers early so the first request does not wait."""
    for session in _sessions.values():
        try:
            session.warm_up()
        except Exception as exc:
            logger.warning("MCP warm-up could not start: %s", type(exc).__name__)


def close_mcp_sessions() -> None:
    """Stop persistent MCP server processes (application shutdown)."""
    for session in _sessions.values():
        session.close()


atexit.register(close_mcp_sessions)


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
            raise MCPPermanentError(
                "uvx was not found. Install uv, reopen the terminal, "
                "activate the travel environment, and run "
                "`uvx --version`."
            )

    elif server_name == "weather":
        # The Open-Meteo tools on this server need no key.
        if tool_name in ("get_current_weather", "get_forecast"):
            _require_env(
                "OPENWEATHER_API_KEY",
                OPENWEATHER_API_KEY,
            )

        if not WEATHER_SERVER_PATH.is_file():
            raise FileNotFoundError(
                f"Weather MCP server not found: "
                f"{WEATHER_SERVER_PATH}"
            )

    if server_name in _sessions:
        return _PersistentTool(_sessions[server_name], tool_name)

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
                f"{type(exc).__name__}: {redact_secrets(str(exc))}"
            )


async def _call_with_retry(
    server_name: str,
    tool_name: str,
    tool_args: dict[str, Any] | None = None,
) -> Any:
    """Invoke an MCP tool with timeout and exponential-backoff retries.

    Returns the decoded tool payload. Permanent failures are not retried.
    """
    last_exc: Exception | None = None

    for attempt in range(MCP_MAX_RETRIES + 1):
        try:
            tool = await asyncio.wait_for(
                _get_server_tool(server_name, tool_name),
                timeout=MCP_TIMEOUT_SECONDS,
            )
            result = unwrap_mcp_result(
                await asyncio.wait_for(
                    tool.ainvoke(tool_args or {}),
                    timeout=MCP_TIMEOUT_SECONDS,
                )
            )
            # aviationstack-mcp reports failures as {"ok": false, "error": ...}
            if isinstance(result, dict) and result.get("ok") is False:
                raise RuntimeError(str(result.get("error") or "tool reported failure"))
            return result
        except Exception as exc:
            if isinstance(exc, MCPPermanentError) or _PERMANENT_ERROR_PATTERN.search(str(exc)):
                raise MCPPermanentError(
                    f"MCP tool '{tool_name}' on server '{server_name}' failed: "
                    f"{redact_secrets(str(exc))}"
                ) from None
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
        f"{MCP_MAX_RETRIES + 1} attempts: {type(last_exc).__name__}: "
        f"{redact_secrets(str(last_exc))}"
    ) from None


# =========================================================
# Tavily MCP
# =========================================================

def parse_tavily_results(raw: Any) -> list[dict[str, str]]:
    """Extract validated hotel/travel search entries and http(s) URLs from Tavily output."""
    raw = unwrap_mcp_result(raw)
    items: list[dict[str, Any]] = []
    if isinstance(raw, list):
        items = [item for item in raw if isinstance(item, dict)]
    elif isinstance(raw, dict):
        if isinstance(raw.get("results"), list):
            items = [item for item in raw["results"] if isinstance(item, dict)]
        else:
            items = [raw]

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


async def geocode_mcp_search(city: str):
    return await _call_with_retry("weather", "geocode_city", {"city": city})


async def daily_forecast_mcp_search(latitude: float, longitude: float):
    return await _call_with_retry(
        "weather",
        "get_daily_forecast",
        {"latitude": latitude, "longitude": longitude},
    )


async def climate_mcp_search(latitude: float, longitude: float, start_date: str, end_date: str):
    return await _call_with_retry(
        "weather",
        "get_climate_estimate",
        {
            "latitude": latitude,
            "longitude": longitude,
            "start_date": start_date,
            "end_date": end_date,
        },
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