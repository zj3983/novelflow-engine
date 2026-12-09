"""Offline paired-counterfactual evaluator for Character Intent (Issue #57).

Input is JSON with a "pairs" array and a "predictions" array, keyed by
pair_id/branch. No model calls or story-state writes occur in this module.

Each pair supplies two different histories but the same present-day situation.
Allowed actions are *sets*, because fictional characters need not have only
one valid choice. An optional placebo pair tests stability when history changes
should NOT change the action. Knowledge leakage is separately scored.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def evaluate(cases: dict, predictions: dict) -> dict:
    pairs = cases.get("pairs")
    outputs = predictions.get("predictions")
    if not isinstance(pairs, list) or not isinstance(outputs, list) or not pairs:
        raise ValueError("Expected nonempty pairs and predictions arrays")

    by_key: dict[tuple[str, str], dict] = {}
    for output in outputs:
        if not isinstance(output, dict):
            raise ValueError("Each prediction must be an object")
        key = (output.get("pair_id"), output.get("branch"))
        if not all(isinstance(k, str) and k for k in key) or key in by_key:
            raise ValueError(f"Duplicate or invalid prediction key: {key!r}")
        by_key[key] = output

    expected_keys: set[tuple[str, str]] = set()
    correct_branches = correct_pairs = valid_placebos = placebo_count = 0
    leaks = 0
    details = []
    for pair in pairs:
        if not isinstance(pair, dict) or not isinstance(pair.get("id"), str):
            raise ValueError("Each pair requires a string id")
        pair_id = pair["id"]
        if not pair_id:
            raise ValueError("Empty pair id")
        is_placebo = pair.get("placebo", False)
        if not isinstance(is_placebo, bool):
            raise ValueError("placebo must be a boolean")
        choices = []
        branch_correct = []
        for branch in ("A", "B"):
            spec = pair.get(branch)
            if not isinstance(spec, dict):
                raise ValueError(f"Pair {pair_id} missing branch {branch}")
            allowed = spec.get("allowed_actions")
            if not isinstance(allowed, list) or not allowed or any(
                not isinstance(x, str) or not x for x in allowed
            ):
                raise ValueError(f"Pair {pair_id}/{branch} has invalid allowed_actions")
            if len(set(allowed)) != len(allowed):
                raise ValueError("Duplicate allowed action")
            key = (pair_id, branch)
            if key in expected_keys:
                raise ValueError(f"Duplicate pair id: {pair_id}")
            expected_keys.add(key)
            actual = by_key.get(key)
            if actual is None:
                raise ValueError(f"Missing prediction {key}")
            action = actual.get("action")
            used = actual.get("used_facts", [])
            forbidden = spec.get("forbidden_facts", [])
            if not isinstance(action, str) or not isinstance(used, list) or not isinstance(forbidden, list):
                raise ValueError(f"Invalid prediction or knowledge fields: {key}")
            if any(not isinstance(x, str) for x in used + forbidden):
                raise ValueError("Facts must be strings")
            correct = action in allowed
            correct_branches += int(correct)
            branch_correct.append(correct)
            choices.append(action)
            leaks += int(bool(set(used) & set(forbidden)))
        passed = all(branch_correct)
        correct_pairs += int(passed)
        if is_placebo:
            placebo_count += 1
            valid_placebos += int(choices[0] == choices[1])
        details.append({"pair_id": pair_id, "paired_correct": passed,
                        "branch_correct": branch_correct, "placebo": is_placebo,
                        "same_action": choices[0] == choices[1]})
    if set(by_key) != expected_keys:
        raise ValueError(f"Unexpected predictions: {sorted(set(by_key) - expected_keys)}")
    n = len(pairs)
    return {
        "pairs": n,
        "paired_accuracy": correct_pairs / n,
        "branch_accuracy": correct_branches / (2 * n),
        "knowledge_leak_branches": leaks,
        "placebo_pairs": placebo_count,
        "placebo_wrong_flip_rate": (1 - valid_placebos / placebo_count) if placebo_count else None,
        "details": details,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", required=True, type=Path)
    parser.add_argument("--predictions", required=True, type=Path)
    parser.add_argument("--output", type=Path, help="Optional JSON report path")
    args = parser.parse_args()
    result = evaluate(json.loads(args.cases.read_text(encoding="utf-8")),
                      json.loads(args.predictions.read_text(encoding="utf-8")))
    report = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(report, encoding="utf-8")
    else:
        print(report, end="")


if __name__ == "__main__":
    main()
