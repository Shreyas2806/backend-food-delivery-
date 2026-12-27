import logging
from urllib.parse import urlsplit

from openai import AsyncOpenAI

from app.core.config import settings


def create_client():
    if not settings.ai_support_enabled:
        return None
    key = settings.nvidia_api_key.get_secret_value().strip()
    model = settings.llm_model.strip().lower()
    placeholder_model = (
        not model
        or "your-" in model
        or "placeholder" in model
        or model in {"<model>", "model"}
    )
    logger = logging.getLogger(__name__)
    if not model:
        logger.warning("LLM_MODEL is missing; NVIDIA support AI is unavailable")
    elif placeholder_model:
        logger.warning("LLM_MODEL is a placeholder value; NVIDIA support AI is unavailable")
    try:
        url = urlsplit(settings.llm_base_url)
        if (settings.llm_provider.lower() != "nvidia" or placeholder_model or not key
                or url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment):
            raise ValueError()
        logger.info("NVIDIA support client configured with LLM_MODEL=%s", settings.llm_model)
        return AsyncOpenAI(api_key=key, base_url=settings.llm_base_url,
                           timeout=settings.llm_timeout_seconds, max_retries=settings.llm_max_retries)
    except ValueError:
        logger.warning("support_provider_unconfigured")
        return None
