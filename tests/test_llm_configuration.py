from app.core.config import settings
from app.core.llm_client import create_client


def test_llm_client_is_disabled_without_credentials(monkeypatch):
    monkeypatch.setattr(settings, "ai_support_enabled", True)
    monkeypatch.setattr(settings, "llm_provider", "nvidia")
    monkeypatch.setattr(settings, "nvidia_api_key", settings.nvidia_api_key)
    monkeypatch.setattr(settings, "llm_model", "")
    assert create_client() is None


def test_llm_client_rejects_unknown_provider(monkeypatch):
    from pydantic import SecretStr

    monkeypatch.setattr(settings, "ai_support_enabled", True)
    monkeypatch.setattr(settings, "llm_provider", "other")
    monkeypatch.setattr(settings, "nvidia_api_key", SecretStr("test-placeholder-not-a-real-key"))
    monkeypatch.setattr(settings, "llm_model", "test/model")
    assert create_client() is None


def test_llm_client_rejects_placeholder_model(monkeypatch):
    from pydantic import SecretStr

    monkeypatch.setattr(settings, "ai_support_enabled", True)
    monkeypatch.setattr(settings, "llm_provider", "nvidia")
    monkeypatch.setattr(settings, "nvidia_api_key", SecretStr("test-placeholder-not-a-real-key"))
    monkeypatch.setattr(settings, "llm_model", "<your-NVIDIA-model-ID>")
    assert create_client() is None


def test_llm_missing_model_warning(monkeypatch, caplog):
    monkeypatch.setattr(settings, "ai_support_enabled", True)
    monkeypatch.setattr(settings, "llm_provider", "nvidia")
    monkeypatch.setattr(settings, "llm_model", "")
    assert create_client() is None
    assert "LLM_MODEL is missing" in caplog.text
