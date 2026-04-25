# Terminal-Bench 2.0 — GPT-5 Failure Mode Analysis
## mini-swe-agent vs. terminus-2

**Generated:** 2026-04-25  
**Scope:** 75 tasks with mini-swe-agent pass_rate < 1.0 (the harder half of the benchmark)  
**Trials analyzed:** 375 (mini-swe-agent) + 368 (terminus-2) = 743 total  
**Method:** In-browser fetch of all trial pages via tbench.ai SSR HTML; parsed with DOMParser + raw HTML signal scanning. Raw ATIF trajectory JSON unavailable (Supabase storage returns 503 — files not in bucket).

---

## 1. Failure Mode Frequency

### mini-swe-agent (375 trials, 21.6% pass rate on this task subset)

| Failure Mode | Count | % of Failing (n=294) | Notes |
|---|---|---|---|
| `other` (task-difficulty) | 197 | 67.0% | Low-token clean failures; scaffold not implicated |
| `timeout_spiral` | 55 | 18.7% | AgentTimeoutError; high step count |
| `parser_failure` | 39 | 13.3% | "found 0 actions" — unique to mini-swe-agent |
| `repeated_retry_loop` | 3 | 1.0% | Same command issued 5+ times |

**parser_failure** is exclusively a mini-swe-agent artifact. mini-swe-agent extracts bash code blocks from raw model text output — no structured tool-calling API. When GPT-5 generates output without an extractable bash block (free-form reasoning, multi-block structures, JSON-formatted responses), the scaffold emits "found 0 actions" and retries. 39 trials hit this path, averaging 20.2 steps and 444,772 tokens before terminating — the model keeps generating misformatted output, each retry burning more tokens.

---

### terminus-2 (368 trials, 27.2% pass rate on this task subset)

| Failure Mode | Count | % of Failing (n=268) | Notes |
|---|---|---|---|
| `other` (task-difficulty) | 160 | 59.7% | |
| `timeout_spiral` | 108 | 40.3% | AgentTimeoutError; extreme step counts |

**No parser_failure cases.** terminus-2 uses a `bash_command` tool with a `keystrokes` parameter — structured JSON tool-calling, so the model never generates unextractable output. The scaffold hallucination manifests differently: the keystrokes interface provides limited execution feedback, and GPT-5 spirals into escalating retry attempts rather than failing cleanly. timeout_spiral accounts for 40.3% of terminus-2 failures versus 18.7% in mini-swe-agent.

---

## 2. Token Counts: Passing vs. Failing

### mini-swe-agent

| Cohort | n | Avg Total Tokens | Avg Steps |
|---|---|---|---|
| Passing | 81 | 162,646 | 10.8 |
| All failing | 294 | 169,875 | 11.5 |
| Failing — parser_failure | 39 | **444,772** | **20.2** |
| Failing — timeout_spiral | 55 | ~210,000 (est.) | ~18+ |

The overall failing-vs-passing token gap is small (1.04x) for mini-swe-agent. The parser_failure subset is the outlier: **2.7x the passing-trial token average**, confirming these are runaway retry spirals rather than clean task-difficulty failures.

### terminus-2

| Cohort | n | Avg Total Tokens | Avg Steps |
|---|---|---|---|
| Passing | 100 | **84,789** | 7.4 |
| All failing | 268 | **206,342** | 10.6 |

Terminus-2 shows a **2.4x token blowup** for failing trials relative to passing trials. This is the most striking metric in the dataset. When the model solves a task, it does so efficiently (85K tokens, 7.4 steps). When it fails, it burns 206K tokens — the keystrokes interface doesn't give the model reliable feedback on whether commands executed correctly, so it retries, escalating.

**Extreme cases (terminus-2 timeout spirals):**

| Task | Total Tokens | Steps |
|---|---|---|
| fix-ocaml-gc | 2,656,639 | 69 |
| schemelike-metacircular-eval | 2,439,040 | 57 |
| fix-ocaml-gc | 1,968,386 | 57 |
| schemelike-metacircular-eval | 1,859,040 | 54 |
| circuit-fibsqrt | 1,799,704 | 33 |
| make-mips-interpreter | 1,789,272 | 25 |
| schemelike-metacircular-eval | 1,512,838 | 45 |
| protein-assembly | 1,281,731 | 74 |

`schemelike-metacircular-eval` generates 4 trials in the top 10 by token count, all timeout spirals. `fix-ocaml-gc` generates the single highest-token trial at 2.65M tokens across 69 steps — roughly 38K tokens per step, meaning the model is producing long outputs per attempt without converging.

---

## 3. Cross-Scaffold Task Comparison

On these 75 tasks, terminus-2 passes on **22 tasks** where mini-swe-agent fails (entirely or partially), and mini-swe-agent passes on **15 tasks** where terminus-2 fails.

**terminus-2 outperforms on (sample):**

| Task | mini-swe-agent | terminus-2 |
|---|---|---|
| break-filter-js-from-html | 0% | 40% |
| build-cython-ext | 0% | 20% |
| cancel-async-tasks | 40% | 60% |
| code-from-image | 40% | 60% |
| configure-git-webserver | 20% | 100% |

**mini-swe-agent outperforms on (sample):**

| Task | mini-swe-agent | terminus-2 |
|---|---|---|
| bn-fit-modify | 80% | 60% |
| build-pmars | 80% | 40% |
| build-pov-ray | 60% | 0% |
| circuit-fibsqrt | 60% | 40% |
| fix-code-vulnerability | 60% | 0% |

Neither scaffold dominates. The failure mode profiles are different, not uniformly better/worse — which is consistent with the scaffold-hallucination framing: each scaffold creates a different distribution mismatch between GPT-5's behavioral priors and the deployment environment.

---

## 4. Scaffold Hallucination Mechanism — Evidence Summary

The original hypothesis was: GPT-5, trained in environments with rich tool sets (str_replace_editor, file editing tools), reverts to bash-mediated edit-tool emulation when placed in single-tool scaffolds, causing parser failures and retry spirals.

**What the data supports:**

- **parser_failure is scaffold-specific.** 39 mini-swe-agent trials hit "found 0 actions" — 0 in terminus-2. This failure path requires a text-extraction parser, which is unique to mini-swe-agent's bash-block extraction mechanism.

- **The high token cost of parser_failure (444K avg) confirms retry spiral, not single-step failure.** The model generates misformatted output, the scaffold can't extract an action, and the model retries — burning 2.7x the tokens of a passing trial before timing out.

- **Terminus-2's token blowup (2.4x failing vs. passing) is the analogous signal.** The keystrokes interface provides less execution feedback than str_replace_editor. GPT-5 doesn't verify state as effectively, escalates to longer and longer keystroke sequences, and spirals into timeout. The extreme cases (2.6M tokens, 69 steps) are structurally identical to the edit-tool hallucination: the model is spending inference budget on the wrong approach rather than on the task.

- **The str_replace_editor emulation via bash was not directly observed in HTML signal scanning** (the `strRepl` and `heredoc` pattern counts came up below threshold). Two possible explanations: (1) the bash emulation is in the model's THOUGHT text, not in the raw bash command text captured in the HTML — the trajectory page doesn't always render full command content; (2) the emulation on Terminal-Bench tasks manifests as complex heredoc file creation that the simple pattern `<<EOF` catches at low rates. Manual inspection of the large-scale-text-editing trial (step 10: Vim macro command causing "found 0 actions") from the previous session remains the clearest direct evidence for mechanism 1.

---

## 5. Implications

**For scaffold design:** The 2.4x token blowup in terminus-2 failing trials has direct cost implications for production RL loops. A model that burns 206K tokens on a failing trial (vs. 85K on a passing one) means failed trajectories are proportionally more expensive than successful ones — the opposite of what you want if you're doing online RL on agent traces.

**For RL/continual learning:** Models moving between tool environments in online RL pipelines will exhibit exactly this failure profile. The behavioral prior over available actions doesn't update at inference time. Scaffold alignment — ensuring the deployment tool set matches the model's training distribution — should be treated as a capability-layer concern, not a product detail.

**For benchmark interpretation:** A 2–6 point scaffold effect on the Terminal-Bench leaderboard (as visible in the GPT-5 score spread across the four scaffold entries) is attributable in part to these failure mode distributions, not solely to model capability. parser_failure and timeout_spiral are scaffold-induced failure modes, not evidence of model inability on the underlying task.

---

## Data Notes

- Pass rates in this analysis are computed over the 75 tasks with mini-swe-agent pass_rate < 1.0 (from the full 89-task leaderboard). Overall leaderboard scores will differ.
- `other` failure mode = failed trial with no detected technical signal (parser_failure, timeout, retry pattern, tool mismatch). These are predominately clean task-difficulty failures — the model attempted a reasonable approach, executed correctly, and produced a wrong result.
- Token counts are total (input + output); cache tokens excluded.
- Supabase storage returned 503 for all trajectory JSON requests. Full ATIF trajectory data (per-step tool call arguments, raw observation text) was not available; analysis is from rendered HTML page content only. The `found 0 actions` signal is present in the rendered step observation text.
