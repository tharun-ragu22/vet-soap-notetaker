"""Guards on the note eval runner's own configuration.

The runner isn't collected by pytest (it makes real model calls), but what it asks the model
for is a plain data question, and getting it wrong cost several 16-minute CI cycles: the same
commit scored 88% and 64% because neither the generator nor the judge pinned its sampler.
"""

from pydantic_evals.evaluators import LLMJudge

from vet_soap_notetaker_backend.llm.evals.note_generation.run import (
    REQUIRED_JUDGE_SCORE,
    build_dataset,
)


def _judge(dataset) -> LLMJudge:
    [judge] = [e for e in dataset.evaluators if isinstance(e, LLMJudge)]
    return judge


def test_the_judge_is_pinned_to_greedy_decoding():
    # An unpinned judge re-samples its verdict, so the same note passed on one run and failed
    # on the next. Pinning doesn't make it right, only repeatable.
    judge = _judge(build_dataset())

    assert judge.model_settings is not None
    assert judge.model_settings["temperature"] == 0.0
    assert judge.model_settings["seed"] == 0


def test_the_judge_reports_a_score_and_never_a_gating_assertion():
    # 12 of the 13 case failures across three runs were the judge alone, and a single boolean
    # from a small local model shouldn't decide a build. The deterministic evaluators gate
    # per case; the judge gates on its mean across the suite.
    judge = _judge(build_dataset())

    assert judge.assertion is False
    assert judge.score is not False
    assert judge.score["include_reason"] is True


def test_the_judge_still_gates_the_run_through_its_mean_score():
    assert 0.0 < REQUIRED_JUDGE_SCORE <= 1.0
