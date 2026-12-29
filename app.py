import asyncio
from contextlib import asynccontextmanager
import logging
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from groq import APIStatusError
from pydantic import BaseModel, Field

from backend import (
    check_database_health,
    get_thread_state,
    init_backend,
    list_thread_history,
    resume_travel_agent,
    run_travel_agent,
    shutdown_backend,
)
from models.travel import AGENT_ORDER
from services.observability import get_observability_status

# This is kept from the original project to allow the existing synchronous
# agent functions to call async MCP helpers inside FastAPI worker threads.
import nest_asyncio

nest_asyncio.apply()

logger = logging.getLogger(__name__)
BASE_DIR = Path(__file__).resolve().parent


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize and clean up PostgreSQL checkpointer across app lifecycle."""
    await asyncio.to_thread(init_backend)
    try:
        yield
    finally:
        await asyncio.to_thread(shutdown_backend)


app = FastAPI(
    title="TripMate AI",
    description=(
        "LangGraph Multi-Agent Travel Planner with Supervisor, Guardrails, "
        "Human-in-the-Loop, and FastAPI Frontend"
    ),
    version="2.0.0",
    lifespan=lifespan,
)

app.mount(
    "/static",
    StaticFiles(directory=str(BASE_DIR / "static")),
    name="static",
)

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


class TravelRequest(BaseModel):
    message: str
    thread_id: str | None = None


class ApprovalRequest(BaseModel):
    thread_id: str = Field(min_length=1)
    approved: bool
    feedback: str = ""


def _llm_error_response(exc: APIStatusError) -> JSONResponse:
    """Report Groq limits as retryable without exposing provider details."""
    logger.error("Groq API error", exc_info=exc)
    if exc.status_code in (413, 429):
        return JSONResponse(
            status_code=503,
            content={
                "success": False,
                "error": "The AI provider's usage limit was reached. Please wait a minute and try again.",
            },
        )
    return JSONResponse(
        status_code=502,
        content={
            "success": False,
            "error": "The AI provider could not process the request. Please try again.",
        },
    )


@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={},
    )


@app.post("/api/travel")
async def travel_planner(request_data: TravelRequest):
    try:
        user_message = request_data.message.strip()

        if not user_message:
            return JSONResponse(
                status_code=400,
                content={
                    "success": False,
                    "error": "Message cannot be empty.",
                },
            )

        result = await asyncio.to_thread(
            run_travel_agent,
            user_input=user_message,
            thread_id=request_data.thread_id,
        )

        return JSONResponse(
            content={
                "success": True,
                **result,
            }
        )

    except ValueError as exc:
        return JSONResponse(
            status_code=409,
            content={
                "success": False,
                "error": str(exc),
            },
        )

    except APIStatusError as exc:
        return _llm_error_response(exc)

    except Exception:
        logger.exception("Error in /api/travel")

        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "error": "An internal error occurred while processing your travel request.",
            },
        )


@app.post("/api/travel/approve")
async def approve_travel_plan(request_data: ApprovalRequest):
    try:
        if not request_data.approved and not request_data.feedback.strip():
            return JSONResponse(
                status_code=400,
                content={
                    "success": False,
                    "error": "Please provide revision feedback when rejecting the draft.",
                },
            )

        result = await asyncio.to_thread(
            resume_travel_agent,
            thread_id=request_data.thread_id,
            approved=request_data.approved,
            feedback=request_data.feedback,
        )

        return JSONResponse(
            content={
                "success": True,
                **result,
            }
        )

    except ValueError as exc:
        return JSONResponse(
            status_code=409,
            content={
                "success": False,
                "error": str(exc),
            },
        )

    except APIStatusError as exc:
        return _llm_error_response(exc)

    except Exception:
        logger.exception("Error in /api/travel/approve")

        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "error": "An internal error occurred while processing your approval.",
            },
        )


@app.get("/api/travel/{thread_id}")
async def get_travel_thread(thread_id: str):
    if not thread_id.strip():
        return JSONResponse(
            status_code=400,
            content={"success": False, "error": "Invalid thread_id."},
        )
    try:
        state = await asyncio.to_thread(get_thread_state, thread_id.strip())
        if state is None:
            return JSONResponse(
                status_code=404,
                content={"success": False, "error": "Thread not found."},
            )
        return JSONResponse(content={"success": True, **state})
    except Exception:
        logger.exception("Error in /api/travel/{thread_id}")
        return JSONResponse(
            status_code=500,
            content={"success": False, "error": "Unable to retrieve thread state."},
        )


@app.get("/api/agents/status")
async def get_agents_status(thread_id: str | None = Query(default=None)):
    registered = ["input_guardrail", "supervisor", *AGENT_ORDER, "final_agent"]
    if not thread_id:
        return {
            "success": True,
            "thread_id": None,
            "agents": {name: "idle" for name in registered},
        }

    try:
        state = await asyncio.to_thread(get_thread_state, thread_id.strip())
        if state is None:
            return JSONResponse(
                status_code=404,
                content={"success": False, "error": "Thread not found."},
            )
        statuses = state.get("agent_execution_status") or {}
        return {
            "success": True,
            "thread_id": thread_id,
            "agents": {name: statuses.get(name, "pending") for name in registered},
            "selected_agents": state.get("selected_agents", []),
        }
    except Exception:
        logger.exception("Error in /api/agents/status")
        return JSONResponse(
            status_code=500,
            content={"success": False, "error": "Unable to retrieve agent statuses."},
        )


@app.get("/api/history")
async def get_history(limit: int = Query(default=20, ge=1, le=50)):
    history = await asyncio.to_thread(list_thread_history, limit)
    return {"success": True, "history": history}


@app.get("/health")
async def health_check():
    db_health = await asyncio.to_thread(check_database_health)
    return {
        "status": "ok",
        "message": "TripMate AI API is running",
        "database": db_health,
        "observability": get_observability_status(),
        "features": [
            "supervisor_agent",
            "input_guardrail",
            "parallel_execution",
            "human_in_the_loop",
            "langsmith_observability",
        ],
    }


@app.get("/favicon.ico")
async def favicon():
    return JSONResponse(content={})


if __name__ == "__main__":
    uvicorn.run(
        "app:app",
        host="127.0.0.1",
        port=8000,
        reload=True,
    )
