"""Unit and contract tests for OperatingSettings and .env.example synchronization."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import SecretStr

from operating.config.errors import ErrorCode, OperatingError, PipelineStage
from operating.config.redaction import REDACTED_PLACEHOLDER, clear_registered_secrets, redact_text
from operating.config.settings import OperatingSettings, load_settings

REPO_ROOT = Path(__file__).resolve().parents[3]
ENV_EXAMPLE_PATH = REPO_ROOT / ".env.example"

SECRET_FIELD_NAMES = (
    "ark_api_key",
    "doubao_tts_access_token",
    "volc_visual_access_key",
    "volc_visual_secret_key",
    "feishu_app_secret",
)


def _parse_env_example(path: Path) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, value = line.split("=", 1)
        parsed[key.strip()] = value.strip()
    return parsed


def test_env_example_matches_operating_settings_fields_exactly() -> None:
    env_example = _parse_env_example(ENV_EXAMPLE_PATH)
    assert all(val == "" for val in env_example.values()), ".env.example must contain empty values"
    assert set(env_example.keys()) == OperatingSettings.env_field_names()


def test_settings_defaults_work_offline_without_env_file() -> None:
    settings = load_settings()
    assert settings.operating_env == "dev"
    assert settings.operating_log_level == "INFO"
    assert settings.operating_max_concurrency == 4
    assert settings.operating_daily_budget_cny == 200.0
    assert settings.comfyui_base_url == "http://127.0.0.1:8188"
    assert settings.all_secret_values() == []


def test_secret_fields_use_secretstr_and_never_leak_in_safe_summary(
    monkeypatch: pytest.MonkeyPatch,
    dummy_secrets: dict[str, str],
) -> None:
    clear_registered_secrets()
    for key, value in dummy_secrets.items():
        monkeypatch.setenv(key, value)

    settings = load_settings()

    for field_name in SECRET_FIELD_NAMES:
        field_val = getattr(settings, field_name)
        assert isinstance(field_val, SecretStr), f"{field_name} must be SecretStr"

    secret_values = set(settings.all_secret_values())
    assert secret_values == set(dummy_secrets.values())

    summary = settings.safe_summary()
    summary_json = json.dumps(summary, ensure_ascii=False)
    for raw_secret in dummy_secrets.values():
        assert raw_secret not in summary_json
    for field_name in SECRET_FIELD_NAMES:
        assert summary[field_name] == REDACTED_PLACEHOLDER

    # load_settings must register configured secrets into global redactor automatically.
    probe = f"header={dummy_secrets['ARK_API_KEY']}"
    assert dummy_secrets["ARK_API_KEY"] not in redact_text(probe)


def test_require_secret_returns_value_or_raises_e1001_without_leaking_others(
    monkeypatch: pytest.MonkeyPatch,
    dummy_secrets: dict[str, str],
) -> None:
    monkeypatch.setenv("FEISHU_APP_SECRET", dummy_secrets["FEISHU_APP_SECRET"])
    settings = load_settings()

    assert settings.require_secret("FEISHU_APP_SECRET") == dummy_secrets["FEISHU_APP_SECRET"]

    with pytest.raises(OperatingError) as exc_info:
        settings.require_secret("ARK_API_KEY")

    err = exc_info.value
    assert err.code == ErrorCode.E1001_ENV_MISSING
    assert err.stage == PipelineStage.TOPIC_LOAD
    assert err.retryable is False
    assert "ARK_API_KEY" in err.message
    assert dummy_secrets["FEISHU_APP_SECRET"] not in str(err)


def test_invalid_log_level_raises_e1001(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPERATING_LOG_LEVEL", "INVALID")
    with pytest.raises(OperatingError) as exc_info:
        load_settings()

    assert exc_info.value.code == ErrorCode.E1001_ENV_MISSING
    assert exc_info.value.stage == PipelineStage.TOPIC_LOAD
    assert exc_info.value.retryable is False


def test_load_settings_reads_explicit_env_file_only(tmp_path: Path) -> None:
    env_file = tmp_path / "custom.env"
    env_file.write_text(
        "OPERATING_ENV=test\nARK_API_KEY=DUMMY_FROM_FILE_777\n",
        encoding="utf-8",
    )
    settings = load_settings(env_file=env_file)
    assert settings.operating_env == "test"
    assert settings.require_secret("ARK_API_KEY") == "DUMMY_FROM_FILE_777"


@pytest.mark.live
def test_live_marker_is_deselected_by_default() -> None:
    pytest.fail("Live test must never run in the default offline pytest invocation")
