import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from prometheus_eval.judge import PrometheusEval
from prometheus_eval.litellm import AsyncLiteLLM


def response(text):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))]
    )


def test_async_sampling_options_reach_initial_and_retry_requests(monkeypatch):
    complete = AsyncMock(side_effect=[response("invalid"), response("ok [RESULT] 4")])
    monkeypatch.setattr("prometheus_eval.litellm.acompletion", complete)
    judge = PrometheusEval(AsyncLiteLLM("judge"))
    params = {"temperature": 0, "max_tokens": 80, "top_p": 0.5}
    _, scores = judge.absolute_grade(
        instructions=["Add"],
        responses=["4"],
        rubric="Accuracy",
        reference_answers=["4"],
        params=params,
    )

    assert scores == [4]
    assert complete.await_count == 2
    for call in complete.await_args_list:
        for key, value in params.items():
            assert call.kwargs[key] == value
        assert call.kwargs["request_timeout"] == 60
        assert "use_tqdm" not in call.kwargs


@pytest.mark.parametrize("timeout", [{"request_timeout": 15}, {"timeout": 30}])
def test_async_completion_uses_caller_timeout(monkeypatch, timeout):
    complete = AsyncMock(return_value=response("result"))
    monkeypatch.setattr("prometheus_eval.litellm.acompletion", complete)
    messages = [{"role": "user", "content": "question"}]
    model = AsyncLiteLLM("judge")
    outputs = asyncio.run(
        model.completions([messages], best_of=1, repetition_penalty=1.03, **timeout)
    )
    assert outputs == ["result"]
    complete.assert_awaited_once_with(
        model="judge", api_base=None, messages=messages, **timeout
    )
