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
