"""Opt-in bounded API verification. Never log request payloads or provider messages."""
import os
from time import perf_counter

import pytest
from app.core.config import settings
from app.models import UserRole
from dispatch_support import seed, dispatch, respond
from tracking_support import ping
from test_support import ask, actor


@pytest.mark.skipif(os.getenv("TOMATO_VERIFY_PROVIDER") != "yes", reason="explicit live opt-in only")
def test_live_support(client):
    assert settings.llm_base_url.rstrip("/") == "https://integrate.api.nvidia.com/v1"
    provider = client.app.state.llm
    assert provider is not None
    case = seed()
    ping(client, case.rider, 13.001)
    assert respond(client, case.rider, dispatch(case.order)).is_success
    assert ask(client, case.order, token=actor(UserRole.CUSTOMER)).status_code == 403
    results = []
    for question in ("Where is my order?", "Has my payment succeeded?", "Has the restaurant prepared my food?",
                     "Has a delivery rider been assigned?", "Who is delivering my order?",
                     "What is the estimated delivery time?", "Why is my order delayed?"):
        start = perf_counter()
        data = ask(client, case.order, question).json()
        ok = data["response_source"] == "LLM_TOOLS"
        print(question, settings.llm_model, data["response_source"], data["grounded"],
              data["tools_used"], round((perf_counter()-start)*1000), flush=True)
        results.append(ok and data["grounded"] and data["status"] == "READY")
    assert all(results)
