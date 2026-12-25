"""Give each ASGI test its own middleware state, including rate-limit counters."""
import sys

import pytest


@pytest.fixture(autouse=True)
def isolate_asgi_middleware(monkeypatch):
    main = sys.modules.get("app.main")
    if main is not None:
        monkeypatch.setattr(main.app, "middleware_stack", None)
