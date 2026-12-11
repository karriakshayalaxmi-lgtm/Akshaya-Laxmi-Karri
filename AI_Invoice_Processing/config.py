"""Read settings from process environment, local .env, or Streamlit secrets."""
from __future__ import annotations

import os
from typing import Any


def get_setting(name: str, default: Any = None) -> str | Any:
    """Prefer environment variables; fall back to Streamlit Cloud secrets."""
    value = os.getenv(name)
    if value is not None and value.strip() != "":
        return value
    try:
        import streamlit as st

        secret_value = st.secrets.get(name)
    except Exception:
        secret_value = None
    if secret_value is None or str(secret_value).strip() == "":
        return default
    return str(secret_value)
