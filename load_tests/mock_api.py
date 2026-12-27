"""Isolated benchmark entry point. Never imported by the production API."""
import json
from types import SimpleNamespace as Record
from app.core.config import settings
import app.main as main

if settings.environment != "test" or settings.nvidia_api_key.get_secret_value():
    raise RuntimeError("Only for a credential-free test stack")


class MockClient:
    def __init__(self):
        self.chat = Record(completions=self)

    async def close(self):
        pass

    async def create(self, messages, **kwargs):
        if len(messages) == 2:
            call = Record(type="function", id="test", function=Record(name="get_order_status", arguments="{}"))
            message = Record(tool_calls=[call])
        else:
            status = json.loads(messages[3]["content"])["status"]
            message = Record(tool_calls=[], content=json.dumps(dict(intent=messages[1]["content"], status=status,
                             style="STATUS_FIRST", include_distance=False)))
        return Record(usage=None, choices=[Record(message=message, finish_reason="stop")])


main.create_client = MockClient
app = main.app
