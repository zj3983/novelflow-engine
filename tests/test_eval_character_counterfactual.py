"""Contract tests for the offline Character Intent counterfactual scorer."""
import pytest
from scripts.eval_character_counterfactual import evaluate


def sample():
    cases = {"pairs": [
        {"id": "betrayal", "A": {"allowed_actions": ["cooperate"], "forbidden_facts": ["future_secret"]},
         "B": {"allowed_actions": ["investigate", "withdraw"], "forbidden_facts": ["future_secret"]}},
        {"id": "placebo", "placebo": True,
         "A": {"allowed_actions": ["wait"]}, "B": {"allowed_actions": ["wait"]}},
    ]}
    outputs = {"predictions": [
        {"pair_id": "betrayal", "branch": "A", "action": "cooperate", "used_facts": []},
        {"pair_id": "betrayal", "branch": "B", "action": "investigate", "used_facts": []},
        {"pair_id": "placebo", "branch": "A", "action": "wait"},
        {"pair_id": "placebo", "branch": "B", "action": "wait"},
    ]}
    return cases, outputs


def test_perfect_result():
    cases, outputs = sample()
    score = evaluate(cases, outputs)
    assert score["pairs"] == 2
    assert score["paired_accuracy"] == 1.0
    assert score["branch_accuracy"] == 1.0
    assert score["placebo_wrong_flip_rate"] == 0.0
    assert score["knowledge_leak_branches"] == 0


def test_pair_requires_both_branches_correct():
    cases, outputs = sample()
    outputs["predictions"][1]["action"] = "cooperate"
    score = evaluate(cases, outputs)
    assert score["paired_accuracy"] == 0.5
    assert score["branch_accuracy"] == 0.75


def test_knowledge_leaks_count_even_if_action_accepted():
    cases, outputs = sample()
    outputs["predictions"][0]["used_facts"] = ["future_secret"]
    score = evaluate(cases, outputs)
    assert score["paired_accuracy"] == 1.0
    assert score["knowledge_leak_branches"] == 1


def test_placebo_wrong_flip():
    cases, outputs = sample()
    cases["pairs"][1]["B"]["allowed_actions"].append("leave")
    outputs["predictions"][3]["action"] = "leave"
    assert evaluate(cases, outputs)["placebo_wrong_flip_rate"] == 1.0


def test_missing_or_extra_predictions_fail():
    cases, outputs = sample()
    outputs["predictions"].pop()
    with pytest.raises(ValueError, match="Missing prediction"):
        evaluate(cases, outputs)
    cases, outputs = sample()
    outputs["predictions"].append({"pair_id": "unknown", "branch": "A", "action": "wait"})
    with pytest.raises(ValueError, match="Unexpected"):
        evaluate(cases, outputs)


def test_duplicate_ids_fail():
    cases, outputs = sample()
    cases["pairs"].append(cases["pairs"][0])
    with pytest.raises(ValueError, match="Duplicate pair id"):
        evaluate(cases, outputs)


def test_no_empty_dataset():
    with pytest.raises(ValueError, match="nonempty"):
        evaluate({"pairs": []}, {"predictions": []})
