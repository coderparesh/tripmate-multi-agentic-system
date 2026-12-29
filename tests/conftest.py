"""Keep the suite offline: a developer's .env must not enable LangSmith uploads."""

import os

# Set before backend.py calls load_dotenv(), which does not override existing values.
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
