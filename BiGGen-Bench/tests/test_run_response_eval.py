import json
import runpy
import sys
from pathlib import Path

import pytest
from litellm import ModelResponse
from prometheus_eval import litellm as api_adapter

BENCHMARK_DIR = Path(__file__).resolve().parents[1]
API_JUDGE = "test-provider/test-judge"


@pytest.fixture
def sample_responses():
    return json.loads(
        (BENCHMARK_DIR / "sample_responses.json").read_text(encoding="utf-8")
    )


def api_response(content):
    return ModelResponse(
        choices=[{"message": {"role": "assistant", "content": content}}]
    )


def run_eval(monkeypatch, tmp_path, responses):
    input_path = tmp_path / "responses.json"
    output_path = tmp_path / "evaluated.json"
    input_path.write_text(json.dumps(responses), encoding="utf-8")
    script = str(BENCHMARK_DIR / "run_response_eval.py")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            script,
            "--model_name",
            API_JUDGE,
            "--input_file_path",
            str(input_path),
            "--output_file_path",
            str(output_path),
        ],
    )
    runpy.run_path(script, run_name="__main__")
    return json.loads(output_path.read_text(encoding="utf-8"))


def test_api_judge_grades_regular_and_refinement_records(
    monkeypatch, tmp_path, sample_responses
):
    regular_id = "planning_travel_plan_0"
    refine_id = "refinement_llm_judge_absolute_0"
    second_regular_id = "planning_travel_plan_1"
    responses = {
        key: {**sample_responses[key], "response": f"Test response for {key}"}
        for key in (regular_id, refine_id, second_regular_id)
    }
    scores = {regular_id: 1, second_regular_id: 2, refine_id: 4}
    received = []

    def fake_completion(*, model, messages, **kwargs):
        assert "temperature" not in kwargs
        assert "top_p" not in kwargs
        prompt = messages[-1]["content"]
        received.append(model)
        for key, record in responses.items():
            if record["input"] in prompt:
                assert record["response"] in prompt
                assert record["reference_answer"] in prompt
                assert record["score_rubric"]["criteria"] in prompt
                assert ("@@@" in prompt) == (key == refine_id)
                return api_response(f"Test feedback [RESULT] {scores[key]}")
        pytest.fail("Judge received an unexpected instruction")

    monkeypatch.setattr(api_adapter, "completion", fake_completion)
    monkeypatch.setitem(sys.modules, "vllm", None)

    result = run_eval(monkeypatch, tmp_path, responses)

    assert {key: row["score"] for key, row in result.items()} == scores
    assert received == [API_JUDGE] * len(scores)
    for key, score in scores.items():
        assert result[key] == {
            **responses[key],
            "feedback": f"Test feedback [RESULT] {score}",
            "score": score,
            "eval_model_name": API_JUDGE,
        }


def test_api_judge_error_leaves_output_unwritten(
    monkeypatch, tmp_path, sample_responses
):
    key = "planning_travel_plan_0"

    def unavailable(**kwargs):
        raise RuntimeError("Test provider error")

    monkeypatch.setattr(api_adapter, "completion", unavailable)

    with pytest.raises(RuntimeError, match="Test provider error"):
        run_eval(monkeypatch, tmp_path, {key: sample_responses[key]})

    assert not (tmp_path / "evaluated.json").exists()


def test_api_judge_accepts_valid_score_on_retry(
    monkeypatch, tmp_path, sample_responses
):
    key = "planning_travel_plan_0"
    replies = iter(["No score", "Recovered [RESULT] 3"])
    monkeypatch.setattr(
        api_adapter, "completion", lambda **kw: api_response(next(replies))
    )

    result = run_eval(monkeypatch, tmp_path, {key: sample_responses[key]})

    assert result[key]["score"] == 3
    assert not list(tmp_path.glob("*.partial*.json"))


def test_api_judge_keeps_incomplete_grades_separate(
    monkeypatch, tmp_path, sample_responses
):
    regular_id = "planning_travel_plan_0"
    refine_id = "refinement_llm_judge_absolute_0"
    responses = {key: sample_responses[key] for key in (regular_id, refine_id)}
    output_path = tmp_path / "evaluated.json"
    output_path.write_text("previous run", encoding="utf-8")

    def fake_completion(*, messages, **kwargs):
        if responses[refine_id]["input"] in messages[-1]["content"]:
            return api_response("Invalid [RESULT] 6")
        return api_response("Valid [RESULT] 2")

    monkeypatch.setattr(api_adapter, "completion", fake_completion)

    with pytest.raises(SystemExit, match=refine_id) as error:
        run_eval(monkeypatch, tmp_path, responses)

    assert output_path.read_text(encoding="utf-8") == "previous run"
    (partial_path,) = tmp_path.glob("evaluated.partial*.json")
    assert str(partial_path) in str(error.value)
    partial = json.loads(partial_path.read_text(encoding="utf-8"))
    assert partial[regular_id]["score"] == 2
    assert partial[refine_id]["score"] is None
