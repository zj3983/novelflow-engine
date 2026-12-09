# Character Intent paired-counterfactual benchmark (Issue #57)

This is a **scoring foundation only**, not a claimed improvement in story generation.
All examples should be fictional/original and the scoring process is read-only.

## Input format

`cases.json`:
```json
{
  "pairs": [
    {
      "id": "betrayal-evidence",
      "placebo": false,
      "A": {"allowed_actions": ["cooperate"], "forbidden_facts": ["future-reveal"]},
      "B": {"allowed_actions": ["investigate", "withdraw"], "forbidden_facts": ["future-reveal"]}
    }
  ]
}
```

`predictions.json`:
```json
{
  "predictions": [
    {"pair_id": "betrayal-evidence", "branch": "A", "action": "cooperate", "used_facts": []},
    {"pair_id": "betrayal-evidence", "branch": "B", "action": "investigate", "used_facts": []}
  ]
}
```

Run:
```bash
python scripts/eval_character_counterfactual.py --cases cases.json --predictions predictions.json --output report.json
uv run pytest -q tests/test_eval_character_counterfactual.py
```

A pair passes only when **both** branches choose any one human-approved action.
Actions can be multi-valid, including justified risk-taking. A placebo pair
changes irrelevant historical information and should not flip the action.
`used_facts` and `forbidden_facts` compare *explicit IDs*, not free-text
semantic inference. Therefore knowledge-leak count is a lower-bound diagnostic,
not proof that the model has respected knowledge boundaries.

## Next steps before integration

1. Annotate at least 60 counterfactual pairs with one changed historical event,
   frozen present-day context and allowed actions; add separate placebo pairs.
2. Obtain independent human agreement and adjudicate disagreements.
3. Run the current Character Intent pipeline, a full-history reference, and a
   budget-matched retrieval variant. Use the same model configuration and
   story contract for A/B. Record model IDs, temperature, seeds when supported,
   token costs, failures and CI/repro commands.
4. Report paired accuracy, branch accuracy, knowledge leakage, placebo flip rate,
   uncertainty intervals and sample-level failure analysis. Do not claim a quality
   gain until a controlled NovelFlow run succeeds.
5. Keep character cards and production Writer/Director behavior unchanged
   throughout this exploratory PR.

Thresholds proposed in #57 (e.g. paired accuracy +10 percentage points)
are **hypotheses**, not passing results for this PR.
