from app.llm import sanitize_error


def test_error_messages_are_sanitized_and_capped():
    value = sanitize_error("ClientError api_key=AIza123456789012345678901234567890 secret token=abc123 " + "x" * 500)
    assert "AIza" not in value
    assert "abc123" not in value
    assert len(value) <= 300


def test_production_scout_preserves_safe_error(tmp_path):
    from app.jobs import JobStore
    from app.stages import research

    store = JobStore(tmp_path)
    job = store.create({"genres": ["folklore"], "duration_minutes": 1, "topic": None, "script": "တစ်ခါက ရွာလေးတစ်ရွာမှာ ဇာတ်လမ်းတစ်ပုဒ် ရှိခဲ့ပါတယ်။"})

    class BrokenLLM:
        def generate(self, *args, **kwargs):
            raise RuntimeError("deadline exceeded api_key=AIza123456789012345678901234567890")

    result = research.run_scout(job, 0, research.SCOUT_ANGLES[0], {"research": {"grounded_max_output_tokens": 8192, "grounded_timeout_seconds": 240}}, store, BrokenLLM())
    assert result["error_type"] == "RuntimeError"
    assert "AIza" not in result["error_message"]
    assert "deadline exceeded" in result["error_message"]
