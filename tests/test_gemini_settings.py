"""Gemini model and API version stay in one place and can be overridden."""

from core.clip_engine import gemini_api_version, gemini_model_name


def test_gemini_defaults_use_flash_latest_on_v1beta(monkeypatch):
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_API_VERSION", raising=False)
    assert gemini_model_name() == "gemini-flash-latest"
    assert gemini_api_version() == "v1beta"


def test_gemini_settings_can_be_overridden(monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")
    monkeypatch.setenv("GEMINI_API_VERSION", "v1beta")
    assert gemini_model_name() == "gemini-3.8-flash"
    assert gemini_api_version() == "v1beta"
