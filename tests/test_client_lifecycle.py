from pathlib import Path

from app.llm import GeminiProvider


def test_gemini_provider_uses_fresh_client_for_each_call(monkeypatch):
    import google.genai

    clients = []

    class FakeResponse:
        text = "notes"
        usage_metadata = None
        candidates = []
        prompt_feedback = None

    class FakeModels:
        def generate_content(self, **kwargs):
            return FakeResponse()

    class FakeClient:
        def __init__(self, **kwargs):
            self.models = FakeModels()
            self.closed = False
            clients.append(self)

        def close(self):
            self.closed = True

    monkeypatch.setattr(google.genai, "Client", FakeClient)
    provider = GeminiProvider("gemini-test", "test-key", 240)
    first = provider.generate("one", timeout_seconds=240)
    second = provider.generate("two", timeout_seconds=120)
    assert first["text"] == "notes"
    assert second["text"] == "notes"
    assert len(clients) == 2  # one fresh client per request
    assert clients[0].closed is True
    assert clients[1].closed is True


def test_client_is_recreated_after_simulated_timeout(monkeypatch):
    import google.genai

    clients = []

    class FakeClient:
        def __init__(self, **kwargs):
            self.models = self
            self.calls = 0
            self.closed = False
            clients.append(self)

        def generate_content(self, **kwargs):
            self.calls += 1
            if len(clients) == 1:
                raise TimeoutError("simulated timeout")
            return type("Response", (), {"text": "recovered", "usage_metadata": None, "candidates": [], "prompt_feedback": None})()

        def close(self):
            self.closed = True

    monkeypatch.setattr(google.genai, "Client", FakeClient)
    provider = GeminiProvider("gemini-test", "test-key", 240)
    try:
        provider.generate("timeout", timeout_seconds=240)
    except TimeoutError:
        pass
    result = provider.generate("after timeout", timeout_seconds=240)
    assert result["text"] == "recovered"
    assert len(clients) == 2
    assert clients[0].closed is True
    assert clients[1].closed is True
