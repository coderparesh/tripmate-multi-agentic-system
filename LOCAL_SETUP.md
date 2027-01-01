# Local Setup Guide

## Prerequisites
- Python 3.10+ (tested with Python 3.12.10)
- `uv` / `uvx` installed and on `PATH` (for `aviationstack-mcp`)
- PostgreSQL connection string (`DATABASE_URL`)
- API keys: `GROQ_API_KEY`, `TAVILY_API_KEY`, `AVIATION_STACK_API_KEY`, `OPENWEATHER_API_KEY`
- Optional: `LANGCHAIN_TRACING_V2=true` and `LANGCHAIN_API_KEY` for LangSmith

## Setup Steps (Windows PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
# Edit .env with your credentials
uvicorn app:app --reload --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000` in your browser.

## Accounts
The app creates its `app_` tables at startup. Open the page and select **Create Account**. Trips made before accounts existed have no owner and cannot be opened.

Every variable is listed in `.env.example`. `GROQ_API_KEY` and `DATABASE_URL` are required. `TAVILY_API_KEY`, `AVIATION_STACK_API_KEY` (or `AVIATIONSTACK_API_KEY`), `OPENWEATHER_API_KEY` and `STAY_API_KEY` each enable one provider; without one, that feature shows its fallback.

Optional sign-in settings:

| Setting | Default | Purpose |
|---|---|---|
| `SESSION_TTL_HOURS` | `168` | How long a login lasts |
| `USER_HOURLY_REQUEST_LIMIT` | `30` | Provider-using requests per user per hour |
| `ALLOW_REGISTRATION` | `true` | Set `false` once your accounts exist |
| `COOKIE_SECURE` | on, except `localhost` | Set `false` only for plain-HTTP testing on another host; use HTTPS in production |
