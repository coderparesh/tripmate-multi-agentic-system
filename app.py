import asyncio
from contextlib import asynccontextmanager
import logging
from pathlib import Path
from typing import Annotated

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from groq import APIStatusError
from pydantic import BaseModel, Field, StringConstraints, ValidationError

from backend import (
    find_hotels,
    InvalidClarificationError,
    check_database_health,
    get_thread_state,
    init_backend,
    resume_travel_agent,
    run_travel_agent,
    shutdown_backend,
    submit_clarification,
)
from database.users import UserStore
from models.travel import AGENT_ORDER, ClarificationField
from services import auth
from services.auth import User, require_user, spend_quota
from services.flight_search import FlightSearchRequest, search_flights
from services.flight_status import FlightStatusRequest, get_flight_status
from services.hotel_search import HotelSearchRequest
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


class ClarificationRequest(BaseModel):
    thread_id: str = Field(min_length=1)
    answers: dict[ClarificationField, Annotated[str, StringConstraints(max_length=500)]] = Field(
        default_factory=dict
    )
    skip: bool = False


def _require_owner(thread_id: str, user: User, store: UserStore) -> None:
    """Unknown, unowned and other people's threads all look the same: not found."""
    if not store.owns_thread(thread_id, user.id):
        raise HTTPException(404, "Thread not found.")


def _save_thread(result: dict, user: User, store: UserStore, user_query: str = "") -> None:
    keys = (
        "requires_approval", "pending_action", "approved",
        "revision_count", "guardrail_allowed", "selected_agents",
    )
    summary = {key: result.get(key) for key in keys}
    query = user_query or result.get("user_query", "")
    if query:
        summary["user_query"] = query[:500]
    store.save_thread(result["thread_id"], user.id, summary)


@app.exception_handler(HTTPException)
async def http_error(_request: Request, exc: HTTPException):
    return JSONResponse(status_code=exc.status_code, content={"success": False, "error": exc.detail})


def _account_response(email: str, csrf_token: str, response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return {"success": True, "email": email, "csrf_token": csrf_token}


@app.post("/api/auth/register", dependencies=[Depends(auth.require_same_origin)])
def register(
    request: Request, response: Response, data: dict, store: UserStore = Depends(auth.get_store)
):
    try:
        account = auth.NewAccount.model_validate(data)
    except ValidationError as exc:
        return _readable(exc)
    user_id = auth.register(account, auth.client_address(request), store)
    token = auth.start_session(request, response, store, user_id)
    return _account_response(account.email, token, response)


@app.post("/api/auth/login", dependencies=[Depends(auth.require_same_origin)])
def login(
    request: Request, response: Response, data: dict, store: UserStore = Depends(auth.get_store)
):
    try:
        credentials = auth.Credentials.model_validate(data)
    except ValidationError as exc:
        return _readable(exc)
    user_id = auth.authenticate(credentials, auth.client_address(request), store)
    token = auth.start_session(request, response, store, user_id)
    return _account_response(credentials.email, token, response)


@app.post("/api/auth/logout")
def logout(
    request: Request,
    response: Response,
    _user: User = Depends(require_user),
    store: UserStore = Depends(auth.get_store),
):
    auth.end_session(request, response, store)
    return {"success": True}


@app.get("/api/auth/me")
def current_account(response: Response, user: User = Depends(require_user)):
    return _account_response(user.email, user.csrf_token, response)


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
async def travel_planner(
    request_data: TravelRequest,
    user: User = Depends(spend_quota),
    store: UserStore = Depends(auth.get_store),
):
    if request_data.thread_id:
        await asyncio.to_thread(_require_owner, request_data.thread_id, user, store)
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
        await asyncio.to_thread(_save_thread, result, user, store, user_message)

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


@app.post("/api/travel/clarify")
async def clarify_travel_plan(
    request_data: ClarificationRequest,
    user: User = Depends(spend_quota),
    store: UserStore = Depends(auth.get_store),
):
    await asyncio.to_thread(_require_owner, request_data.thread_id, user, store)
    try:
        result = await asyncio.to_thread(
            submit_clarification,
            thread_id=request_data.thread_id,
            answers=request_data.answers,
            skip=request_data.skip,
        )
        await asyncio.to_thread(_save_thread, result, user, store)
        return JSONResponse(content={"success": True, **result})

    except InvalidClarificationError as exc:
        return JSONResponse(status_code=400, content={"success": False, "error": str(exc)})

    except ValueError as exc:
        return JSONResponse(status_code=409, content={"success": False, "error": str(exc)})

    except APIStatusError as exc:
        return _llm_error_response(exc)

    except Exception:
        logger.exception("Error in /api/travel/clarify")
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "error": "An internal error occurred while processing your answers.",
            },
        )


@app.post("/api/travel/approve")
async def approve_travel_plan(
    request_data: ApprovalRequest,
    user: User = Depends(spend_quota),
    store: UserStore = Depends(auth.get_store),
):
    await asyncio.to_thread(_require_owner, request_data.thread_id, user, store)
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
        await asyncio.to_thread(_save_thread, result, user, store)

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


def _readable(exc: ValidationError) -> JSONResponse:
    problems = "; ".join(
        f"{'.'.join(map(str, error['loc'])) or 'request'}: "
        f"{error['msg'].removeprefix('Value error, ')}"
        for error in exc.errors()
    )
    return JSONResponse(status_code=400, content={"success": False, "error": problems})


@app.post("/api/hotels/search")
def hotel_search(request_data: dict, _user: User = Depends(spend_quota)):
    try:
        search = HotelSearchRequest.model_validate(request_data)
    except ValidationError as exc:
        return _readable(exc)
    result = find_hotels(search, include_sandbox=True)
    return {"success": True, **result.model_dump(mode="json")}


@app.post("/api/flights/status")
def flight_status(request_data: dict, _user: User = Depends(spend_quota)):
    try:
        request = FlightStatusRequest.model_validate(request_data)
    except ValidationError as exc:
        return _readable(exc)
    return {"success": True, **get_flight_status(request).model_dump(mode="json")}


@app.post("/api/flights/search")
def flight_search(request_data: dict, _user: User = Depends(require_user)):
    try:
        search = FlightSearchRequest.model_validate(request_data)
    except ValidationError as exc:
        return _readable(exc)
    result = search_flights(search)
    return {"success": True, **result.model_dump(mode="json")}


@app.get("/api/travel/{thread_id}")
async def get_travel_thread(
    thread_id: str,
    user: User = Depends(require_user),
    store: UserStore = Depends(auth.get_store),
):
    if not thread_id.strip():
        return JSONResponse(
            status_code=400,
            content={"success": False, "error": "Invalid thread_id."},
        )
    await asyncio.to_thread(_require_owner, thread_id.strip(), user, store)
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
async def get_agents_status(
    thread_id: str | None = Query(default=None),
    user: User = Depends(require_user),
    store: UserStore = Depends(auth.get_store),
):
    registered = ["input_guardrail", "supervisor", *AGENT_ORDER, "final_agent"]
    if not thread_id:
        return {
            "success": True,
            "thread_id": None,
            "agents": {name: "idle" for name in registered},
        }

    await asyncio.to_thread(_require_owner, thread_id.strip(), user, store)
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
async def get_history(
    limit: int = Query(default=20, ge=1, le=50),
    user: User = Depends(require_user),
    store: UserStore = Depends(auth.get_store),
):
    history = await asyncio.to_thread(store.list_threads, user.id, limit)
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
            "clarification",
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
