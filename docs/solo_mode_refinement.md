# Solo Mode: Validated Prompt Refinement

Solo mode rewrites its labeling prompt from human-LLM disagreements. This page
covers the validated framework, where every candidate rewrite is scored on
held-out data and rejected unless it beats the prompt already in use.

The validated framework is **not the default**. The default
`refinement_strategy` is `focused_edit`, which runs the older unvalidated cycle,
and none of the validation keys below apply to it. To use the framework, set
`solo_mode.refinement_loop.refinement_strategy` to one of the four strategy
names in the table below. See [Selecting a strategy](#selecting-a-strategy).

## Problem

Solo mode's refinement loop observes human-LLM disagreements and tries to improve the labeling prompt. Early versions of this loop used an **append-only** strategy that degraded per-version agreement in practice:

- **Observation**: On SST-2, per-version agreement dropped from ~85% (baseline) to ~65% after 1–2 refinement cycles.
- **Root cause**: The revision LLM writes narrow rules keyed to specific phrases in example text (e.g., `"If the text says 'get under your skin', classify as negative"`). These rules overfit to the training disagreements and hurt accuracy on unseen instances.

Recent literature on automated prompt optimization (ProTeGi EMNLP'23, COPRO/DSPy ICLR'24, Lampinen 2024) identifies the same pattern and suggests two mitigations that the framework implements:

1. **Validation gating** — score every candidate change on a held-out validation set; reject candidates that don't beat the baseline.
2. **In-Context Principles** — when rule-writing fails, add validated example demonstrations instead.

## Architecture

```
Refinement cycle triggered
          │
          ▼
ValidationSplit (70/30 of disagreements, deterministic per prompt version)
          │
          ├── train: used by strategy to propose candidates
          └── val:   held out for scoring
          │
          ▼
Strategy.propose_candidates(patterns, current_prompt, train_comparisons)
   returns list of RefinementCandidate(kind={PROMPT_EDIT | ICL_EXAMPLE | PRINCIPLE}, payload, ...)
          │
          ▼
For each candidate:
  CandidateEvaluator.evaluate(candidate_prompt, val_sample)
    → accuracy on the held-out val set
          │
          ▼
Pick best candidate if > baseline + min_val_improvement
  │
  ├── No candidate beats baseline → increment failure counter
  │       └── After max_consecutive_failures → stop loop
  │               (resumes when new disagreements trigger the refinement interval)
  │
  └── Winner found:
        ├── dry_run=true: log but don't apply
        ├── require_approval=true: queue for review on the status page
        └── auto-apply: create new prompt version OR add to ICL library; trigger re-annotation
```

## Strategies

All strategies are registered via `@register_strategy` in `potato/solo_mode/refinement/strategies.py`. Each is tagged with `RECOMMENDED_OPTIMIZER_TIER` and `BEST_FOR` so practitioners can choose.

| Strategy | Tier | Best for | How it works |
|---|---|---|---|
| `validated_focused_edit` | small | binary, objective, few labels | Generates N prompt-rule candidates via the revision LLM, validation-gated apply. |
| `principle_icl` | small | subjective, many labels, small models | Proposes validated instances as ICL examples instead of rules. More robust against narrow-rule overfitting. |
| `hybrid_dual_track` | small | data with unknown properties | Tries prompt edits first; after 2 consecutive prompt-edit failures, falls back to ICL. A reasonable first choice, but you must set it; it is not the default. |
| `legacy_append` | small | ablation / comparison only | Proposes appended rules in the style of the original append-only loop. The candidates still go through the validation gate. Preserved so research baselines can be reproduced. |

For larger optimizer models (7B+), additional strategies like ProTeGi beam search and OPRO solution-history are described in the literature but not yet implemented. See `potato/solo_mode/refinement/strategies.py` docstrings for guidance on implementing new strategies.

## Configuration

Under `solo_mode.refinement_loop` in the config YAML:

```yaml
solo_mode:
  refinement_loop:
    enabled: true
    trigger_interval: 50          # fire after N new human annotations
    refinement_strategy: "hybrid_dual_track"  # must be set; the default is focused_edit
    # Validation-gated framework options
    validation_split_ratio: 0.3   # fraction of disagreements held out
    eval_sample_size: 10          # val instances scored per candidate
    num_candidates: 3             # candidates generated per cycle
    min_val_size: 10              # skip cycle if insufficient val data
    max_consecutive_failures: 2   # stop loop after N failed cycles
    min_val_improvement: 0.0      # candidate must beat baseline by this much (strict = 0.0)
    eval_temperature: 0.0         # temperature for the evaluator pass (0 = deterministic)
    prefer_consistent_disagreements: true  # prefer val instances that disagreed across ≥2 passes
    # Approval workflow (optional)
    dry_run: false                # if true, log candidates but don't apply
    require_approval: false       # if true, queue for review on the status page
```

## Selecting a strategy

`refinement_strategy` takes two groups of values, and they run different code
(`SoloModeManager.trigger_refinement_cycle`).

| Value | Path | Notes |
|---|---|---|
| `focused_edit` (default) | legacy | One LLM call rewrites the guidelines section as a set. No validation. |
| `generator_critic` | legacy | Generates guideline candidates, then a critic pass filters them. No validation. |
| `append` | legacy | One suggestion per confusion pattern, appended under a "Refinement Guidelines" heading. No validation. |
| `validated_focused_edit`, `principle_icl`, `hybrid_dual_track`, `legacy_append` | validated | The registered strategies in the table above. |

A name that is not registered falls through to the legacy path, which treats
anything other than `focused_edit` and `generator_critic` as `append`.

Which keys apply:

| Key | Legacy path | Validated path |
|---|---|---|
| `enabled`, `trigger_interval` | yes | yes |
| `min_improvement`, `patience` | yes | yes |
| `max_cycles`, `auto_apply_suggestions` | yes | no (a winning candidate is applied unless `dry_run` or `require_approval` is set) |
| `validation_split_ratio`, `eval_sample_size`, `num_candidates`, `min_val_size`, `max_consecutive_failures`, `min_val_improvement`, `eval_temperature`, `prefer_consistent_disagreements`, `dry_run`, `require_approval` | no | yes |

## HTTP API

### Listing strategies

```
GET /solo/api/refinement/strategies
```

Returns each registered strategy with its tier and description. Useful for building an admin UI with strategy selection.

### Refinement log

```
GET /solo/api/refinement/log
```

Full history of refinement cycles from the validated framework. Each entry includes:
- `applied_candidate`: the winning candidate or `null`
- `val_baseline_accuracy`: how the current prompt scored on val
- `val_candidate_accuracies`: how each candidate scored
- `failure_reason`: if no candidate was applied
- `dry_run`: whether this was a logging-only cycle

### Approval workflow

```
GET  /solo/api/refinement/pending        # list candidates awaiting approval
POST /solo/api/refinement/approve {index} # apply candidate; triggers re-annotation
POST /solo/api/refinement/reject {index}  # discard candidate
```

The solo status page lists pending entries under "Prompt changes awaiting review", with Approve and Reject; the study's owner or an admin can use them. Each entry shows the baseline accuracy, the candidate accuracies and the proposed change, or, for the default `focused_edit` strategy with `auto_apply_suggestions: false`, the suggested guidelines.

## When refinement makes things worse

If per-version agreement is dropping after refinement, check:

1. **Is `min_val_improvement` set to `0.0` (strict)?** Lowering it to negative values lets worse candidates through.
2. **Is `eval_sample_size` big enough?** 10 is the minimum for reliable signal. On noisy/subjective datasets (hate speech), 20+ is better.
3. **Is `eval_temperature` low?** Non-zero temperature during evaluation bakes sampling variance into the gate's decisions. Keep at 0.0 unless you specifically want to test prompt robustness under sampling noise.
4. **Is `prefer_consistent_disagreements` on?** If the baseline val accuracy is surprisingly high (e.g. 1.000 on a val set drawn from disagreements), your "disagreements" may be stochastic one-offs. Keeping this on (default) forces val to prefer instances that have failed across ≥2 labeling passes.
5. **Check the refinement log.** If most candidates score near-baseline, the optimizer model may be too small. Consider switching `principle_icl` (which avoids rule writing) or using a larger revision model.
6. **If `hybrid_dual_track` keeps failing on prompt edits**, the failure counter will naturally route future cycles to ICL-only. Check the log for `proposed_by: principle_icl` entries.
7. **Dry-run mode (`dry_run: true`)** lets you see what WOULD be applied without committing. Useful for evaluating a new strategy on your data before trusting it.

## References

- Pryzant et al. "Automatic Prompt Optimization with Gradient Descent and Beam Search" (EMNLP 2023) — the ProTeGi technique of textual gradients + beam search validated on minibatches.
- Khattab et al. "DSPy: Compiling Declarative Language Model Calls" (ICLR 2024) — the COPRO hill-climbing optimizer that popularized validation-gated prompt refinement.
- Lampinen et al. "In-Context Principle Learning" (2024) — the principle-extraction pattern underlying `principle_icl`.
- Yuksekgonul et al. "TextGrad" (Nature 2024) — component-level textual feedback, considered for future implementation.

## Extending the framework

To add a new strategy:

1. Subclass `RefinementStrategy` in `potato/solo_mode/refinement/strategies.py` (or a new module).
2. Set `NAME`, `RECOMMENDED_OPTIMIZER_TIER`, `BEST_FOR`, `DESCRIPTION`.
3. Implement `propose_candidates()` returning a list of `RefinementCandidate` objects.
4. Apply `@register_strategy` decorator.
5. The framework handles validation, failure counting, application, and approval.

Each candidate has a `kind`:
- `PROMPT_EDIT`: payload `{"new_prompt_text": "...", "rules": [...]}`
- `ICL_EXAMPLE`: payload `{"instance_id": "...", "text": "...", "label": "...", "principle": "..."}`
- `PRINCIPLE`: payload is the principle string (appended to prompt)

The manager's `_build_eval_prompt_for_candidate` and `_apply_refinement_candidate` handle each kind.
