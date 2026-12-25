"""Shared offline test fixtures enforcing zero-secret and zero-env leakage."""

from __future__ import annotations

import os

import pytest

_SENSITIVE_ENV_PREFIXES: tuple[str, ...] = (
    "ARK_",
    "DOUBAO_",
    "VOLC_",
    "FEISHU_",
    "COMFYUI_",
    "OPERATING_",
)


@pytest.fixture(autouse=True)
def isolate_env(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Strip environment variables for all offline (non-live) tests."""
    if request.node.get_closest_marker("live") is not None:
        return
    for key in list(os.environ):
        if key.startswith(_SENSITIVE_ENV_PREFIXES):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def dummy_secrets() -> dict[str, str]:
    """Return clearly marked dummy placeholder secrets for redaction tests."""
    return {
        "ARK_API_KEY": "DUMMY_ARK_KEY_123456",
        "DOUBAO_TTS_ACCESS_TOKEN": "DUMMY_DOUBAO_TOKEN_123456",
        "VOLC_VISUAL_ACCESS_KEY": "DUMMY_VOLC_AK_123456",
        "VOLC_VISUAL_SECRET_KEY": "DUMMY_VOLC_SK_123456",
        "FEISHU_APP_SECRET": "DUMMY_FEISHU_SECRET_123456",
    }
