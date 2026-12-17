import json

from codejudge.generation import parse_generator
from codejudge.models import Task
from codejudge.providers import (
    OpenAIGenerator,
    RetryPolicy,
    TokenBucket,
    resume_pending,
    usage_cost,
)

TASK = Task(id="sum", title="Sum", description="Add.", module="solution")


def test_openai_generator_parses_a_mocked_payload():
    body = {
        "model": "demo",
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {
                            "files": [
                                {
                                    "path": "solution.py",
                                    "content": "def add(a, b):\n    return a + b\n",
                                }
                            ],
                            "notes": "",
                        }
                    )
                }
            }
        ],
    }
    gen = OpenAIGenerator(
        "demo",
        lambda payload, timeout: body,
        input_per_million=1,
        output_per_million=2,
    )
    result = gen.generate(TASK, 1)
    assert result.files is not None and "def add" in result.files["solution.py"]
    assert result.usage["estimated_usd"] == usage_cost(
        {"input_tokens": 10, "output_tokens": 5}, input_per_million=1, output_per_million=2
    )


def test_retries_then_records_the_error():
    calls = {"n": 0}

    def transport(payload, timeout):
        calls["n"] += 1
        raise TimeoutError("slow")

    gen = OpenAIGenerator("demo", transport, retry=RetryPolicy(attempts=2, backoff_seconds=0))
    result = gen.generate(TASK, 1)
    assert calls["n"] == 2
    assert result.files is None and "TimeoutError" in (result.error or "")


def test_token_bucket_reports_a_wait_when_empty():
    bucket = TokenBucket(rate_per_second=1)
    assert bucket.take() == 0
    wait = bucket.take()
    assert wait > 0


def test_resume_pending_and_openai_spec_is_refused_on_the_server():
    assert resume_pending({"error": "boom", "files": ["a.py"]})
    assert not resume_pending({"error": None, "files": ["a.py"]})
    try:
        parse_generator("openai:demo")
    except ValueError as exc:
        assert "API server" in str(exc)
    else:
        raise AssertionError("openai spec was accepted by parse_generator")
