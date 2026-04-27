# Terminal-Bench 2.0 — GPT-5 Scaffold Failure Mode Analysis

GPT-5 scores **15.7 points** apart on Terminal-Bench 2.0 depending on which scaffold runs it. The model is the same. The benchmark is the same. The gap is the scaffold's tool surface — and most of it shows up in two specific failure modes.

## Scores (GPT-5, Terminal-Bench 2.0)

| Scaffold        | Resolution rate | Tools                                     |
|-----------------|-----------------|-------------------------------------------|
| Codex CLI       | 49.6%           | Native edit tools + shell                 |
| OpenHands       | 43.8%           | str_replace_editor + bash                 |
| Terminus-2      | 35.2%           | Single `bash_command` w/ keystrokes       |
| mini-swe-agent  | 33.9%           | Bash-block extraction from raw text       |

The 14–16pt spread lines up with tool count: more tools, higher score. The two bash-only scaffolds at the bottom fail in ways the edit-tool scaffolds don't.

## The two scaffold-induced failure modes

Analysis of **743 trials** across the 75 hardest tasks (mini-swe-agent and terminus-2, both GPT-5):

**`parser_failure` — exclusive to mini-swe-agent.** 39 trials hit "found 0 actions" — 0 in terminus-2. mini-swe-agent extracts bash code blocks from raw model text; when GPT-5 generates output without an extractable block (free-form reasoning, JSON, multi-block structures), the scaffold can't act on it. Each retry burns more tokens.

| Cohort                         | n   | Avg total tokens | Avg steps |
|--------------------------------|-----|------------------|-----------|
| mini-swe-agent — passing       | 81  | 162,646          | 10.8      |
| mini-swe-agent — parser_failure| 39  | **444,772**      | **20.2**  |

That's **2.7x** the passing-trial token cost. Not a clean failure — a runaway retry spiral.

**`timeout_spiral` — dominant in terminus-2.** 40.3% of terminus-2 failures vs 18.7% in mini-swe-agent. Terminus-2's `bash_command` with `keystrokes` is structured tool-calling, so it never hits parser_failure. Instead, the keystrokes interface gives the model poor execution feedback; GPT-5 escalates retry attempts and spirals.

| Cohort                  | n   | Avg total tokens | Avg steps |
|-------------------------|-----|------------------|-----------|
| terminus-2 — passing    | 100 | 84,789           | 7.4       |
| terminus-2 — failing    | 268 | **206,342**      | 10.6      |

**2.4x token blowup** on failing trials. Worst case: `fix-ocaml-gc` at **2.65M tokens / 69 steps**. Four of the top-10 token-burning trials are the same task (`schemelike-metacircular-eval`) cycling indefinitely.

## Mechanism

GPT-5 was trained in environments with rich edit tools (`str_replace_editor`-shape). The behavioral prior over actions doesn't update at inference time. In a bash-only scaffold, the model produces output shaped for tools that aren't there:

- **mini-swe-agent** can't parse it → "found 0 actions" → retry → token spiral
- **terminus-2** parses everything (it's structured), but the keystrokes channel doesn't tell the model what actually happened → retry → token spiral

Same root cause, different surface. Neither scaffold beats the other across the board — terminus-2 wins on 22 tasks, mini-swe-agent wins on 15.

## Why this matters for online RL

The token cost gap is the key finding. **Failing traces cost 2.4x more than passing traces on terminus-2.** In online RL on agent trajectories, that gap is built into the loop. With a 65% fail rate, the average trajectory costs ~1.9x what it would if every trace cost like a passing one — and the bigger your fail rate, the further it drifts. Matching the training scaffold to the deployment scaffold becomes a capability problem, not a product detail.

For benchmark reading: the GPT-5 leaderboard spread is partly real capability differences between scaffolds, but a big chunk of it is parser_failure and timeout_spiral — caused by the scaffold, not the model.

## Full report

See [`data/failure_modes.md`](data/failure_modes.md) for the complete analysis: per-mode breakdowns, extreme cases, cross-scaffold task tables, and methodology notes.

## Reproducing

```bash
pip install -r requirements.txt

python analyze_trajectories.py --cache-dir ./cache --output data/failure_modes.md
```

That's the whole pipeline. `analyze_trajectories.py` scrapes the rendered HTML pages from `tbench.ai` (no auth, no Supabase) and caches them under `./cache/`. The HTML pages contain everything the analysis needs: step text, tool call names, exception types, token counts. Re-running with the cache populated is fast and offline.

`task_checksums.json` is a cached snapshot of task slugs + checksums + pass rates from the leaderboard. It's not strictly required — `analyze_trajectories.py` rediscovers tasks from the leaderboard page on each run.

### `fetch_trajectories.py` (optional, currently blocked)

`fetch_trajectories.py` is a separate exploration: it tries to download the **raw ATIF trajectory JSON** for each trial via the Next.js Server Action that issues Supabase signed URLs. That would give per-step tool call arguments and full observation text — richer data than the rendered HTML.

It doesn't currently work. As of 2026-04-25, the signed URL mechanism returns 200 from `tbench.ai`, but the downstream Supabase storage fetch returns 503 — the trajectory files are not in the bucket. Nothing in this analysis depends on it. Kept in the repo because if `tbench.ai` populates the bucket, the script should work without changes.

## Data caveats

- Pass rates in the analysis are over the 75 tasks where mini-swe-agent has < 100% pass rate (the hard half). Overall leaderboard scores will differ.
- Token counts are total (input + output); cache tokens excluded.
- `other` failure mode = no detected technical signal — predominantly clean task-difficulty failures, not scaffold-induced.
