#!/usr/bin/env python3
"""
Terminal-Bench 2.0 failure-mode analysis for single-tool scaffolds.

Scrapes trajectory pages from tbench.ai (SSR HTML, no auth required)
for mini-swe-agent + GPT-5 and terminus-2 + GPT-5, categorizes each
failing trial by failure mode, and compares token usage across outcomes.

Usage:
    python analyze_trajectories.py [--cache-dir ./cache] [--max-tasks N]
"""

import argparse
import json
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import requests
from bs4 import BeautifulSoup

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

BASE = "https://www.tbench.ai/leaderboard/terminal-bench/2.0"

SCAFFOLDS = {
    "mini-swe-agent": f"{BASE}/mini-swe-agent/unknown/gpt-5%40openai",
    "terminus-2":     f"{BASE}/terminus-2/2.0.0/gpt-5%40openai",
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml",
}

RATE_LIMIT_S = 0.5   # seconds between requests


# ---------------------------------------------------------------------------
# Failure mode taxonomy
# ---------------------------------------------------------------------------

FAILURE_MODES = [
    "parser_failure",        # scaffold reported "found 0 actions"
    "wrong_tool_name",       # model output references a non-bash tool name
    "edit_tool_emulation",   # model tries to replicate str_replace via bash
    "timeout_spiral",        # AgentTimeoutError; output tokens >> passing avg
    "bash_heredoc_overflow", # complex heredoc / quote nesting broke execution
    "repeated_retry_loop",   # model retries same failed command > 4 times
    "infinite_loop_detection", # scaffold or model explicitly detects loop
    "task_misread",          # model solves wrong problem from the start
    "env_setup_failure",     # dependency/install fails, model can't recover
    "other",
]


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class Trial:
    trial_id:     str
    task:         str
    scaffold:     str
    passed:       bool
    total_steps:  int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_tokens: int = 0
    total_tokens: int = 0
    exception:    str = ""
    failure_mode: str = ""
    failure_notes: str = ""
    tool_names:   list = field(default_factory=list)
    thought_snippets: list = field(default_factory=list)
    observation_snippets: list = field(default_factory=list)
    zero_action_steps: int = 0
    raw_url:      str = ""


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

SESSION = requests.Session()
SESSION.headers.update(HEADERS)
_last_request = 0.0


def get(url: str, cache_dir: Optional[Path] = None) -> str:
    global _last_request
    if cache_dir:
        slug = re.sub(r"[^a-zA-Z0-9_-]", "_", url[-120:])
        cache_file = cache_dir / f"{slug}.html"
        if cache_file.exists():
            return cache_file.read_text()

    elapsed = time.time() - _last_request
    if elapsed < RATE_LIMIT_S:
        time.sleep(RATE_LIMIT_S - elapsed)

    resp = SESSION.get(url, timeout=20)
    resp.raise_for_status()
    _last_request = time.time()

    if cache_dir:
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(resp.text)

    return resp.text


def soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


# ---------------------------------------------------------------------------
# Scraping
# ---------------------------------------------------------------------------

def get_task_list(scaffold_url: str, cache_dir: Optional[Path]) -> list[dict]:
    """Returns list of {task, url, trials, successes} dicts."""
    html = get(scaffold_url, cache_dir)
    s = soup(html)

    tasks = []
    # Table rows: task name | trials | successes | resolution rate
    # The page text had them in sequence; parse via regex on the raw text
    text = s.get_text(" ", strip=True)

    # Pattern: task-name N_trials N_successes N.N%
    pattern = re.compile(
        r'([\w][\w.-]+)\s+(\d+)\s+(\d+)\s+([\d.]+)%'
    )
    seen = set()
    for m in pattern.finditer(text):
        task, trials, successes, rate = m.group(1), int(m.group(2)), int(m.group(3)), float(m.group(4))
        if task in seen or trials == 0:
            continue
        # Filter noise (version numbers etc.)
        if len(task) < 4 or task[0].isdigit():
            continue
        seen.add(task)
        tasks.append({
            "task": task,
            "trials": trials,
            "successes": successes,
            "failures": trials - successes,
            "rate": rate,
        })

    return tasks


def get_trial_list(scaffold_url: str, task: str,
                   cache_dir: Optional[Path]) -> list[dict]:
    """Find the task hash and return list of {trial_id, passed, tokens} dicts."""
    # We need to find the task's hash from the task list page links
    html = get(scaffold_url, cache_dir)
    s = soup(html)

    # Find links that contain the task name
    trial_page_url = None
    for a in s.find_all("a", href=True):
        href = a["href"]
        if task in href and "/leaderboard/" in href:
            trial_page_url = "https://www.tbench.ai" + href
            break

    if not trial_page_url:
        # Try constructing from page text pattern
        links = re.findall(r'href="(/leaderboard/[^"]+)"', str(s))
        for lnk in links:
            if task in lnk:
                trial_page_url = "https://www.tbench.ai" + lnk
                break

    if not trial_page_url:
        return []

    html2 = get(trial_page_url, cache_dir)
    s2 = soup(html2)
    text2 = s2.get_text(" ", strip=True)

    trials = []
    # Pattern for trial rows: trial-name (pass|fail) N N N N $N.NN Xm Xs
    # From the page structure: trial_id ✓ Pass / ✗ Fail then token numbers
    for a in s2.find_all("a", href=True):
        href = a["href"]
        if trial_page_url.replace("https://www.tbench.ai", "") in href and href != trial_page_url.replace("https://www.tbench.ai", ""):
            trial_id = href.rstrip("/").split("/")[-1]
            trial_url = "https://www.tbench.ai" + href
            # Passed/failed will be determined by fetching the trial page
            trials.append({"trial_id": trial_id, "url": trial_url})

    # Fallback: extract trial IDs from text
    if not trials:
        # UUIDs in the page
        uuids = re.findall(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', text2)
        for uid in set(uuids):
            trial_url = f"{trial_page_url}/{uid}"
            trials.append({"trial_id": uid, "url": trial_url})

    return trials


def parse_trial_page(url: str, scaffold: str, task: str,
                     cache_dir: Optional[Path]) -> Optional[Trial]:
    """Fetch and parse a single trial detail page into a Trial object."""
    try:
        html = get(url, cache_dir)
    except requests.HTTPError as e:
        print(f"  HTTP {e.response.status_code} for {url}")
        return None

    s = soup(html)
    text = s.get_text(" ", strip=True)

    trial = Trial(
        trial_id=url.rstrip("/").split("/")[-1],
        task=task,
        scaffold=scaffold,
        passed="✓ Pass" in text or "Result✓ Pass" in text,
        raw_url=url,
    )

    # Token counts
    def extract_int(pattern):
        m = re.search(pattern, text)
        return int(m.group(1).replace(",", "")) if m else 0

    trial.input_tokens  = extract_int(r'Input Tokens\s*([\d,]+)')
    trial.output_tokens = extract_int(r'Output Tokens\s*([\d,]+)')
    trial.cache_tokens  = extract_int(r'Cache Tokens\s*([\d,]+)')
    trial.total_tokens  = extract_int(r'Total Tokens\s*([\d,]+)')
    trial.total_steps   = extract_int(r'Total Steps\s*(\d+)')

    # Exception
    exc_m = re.search(r'Exception\s*(\w+Error\w*)', text)
    trial.exception = exc_m.group(1) if exc_m else ""

    # Tool names used (from rendered tool call sections)
    tool_names = re.findall(r'\b(bash_command|str_replace_editor|edit_file|write_file|'
                            r'create_file|file_editor|terminal|execute_command|'
                            r'apply_patch|insert_content|replace_content)\b', html)
    trial.tool_names = list(set(tool_names))

    # Also check for invented tool names (in tool-call ID patterns)
    invented = re.findall(
        r'ID:\s*[a-zA-Z0-9_]+\s*(?:\n|Arguments:).*?'
        r'(?:str_replace|edit_file|write_file|create_file|file_editor)',
        html, re.DOTALL
    )
    if invented:
        trial.tool_names.extend(["[invented_tool]"])

    # THOUGHT snippets
    trial.thought_snippets = re.findall(r'THOUGHT:[^\n]{0,300}', text)[:20]

    # Observation snippets
    obs_raw = re.findall(r'Observations?\s*\(\d+\)[^\n]{0,200}', text)[:10]
    trial.observation_snippets = obs_raw

    # Zero-action steps
    trial.zero_action_steps = text.count("found 0 actions")

    return trial


# ---------------------------------------------------------------------------
# Failure mode classifier
# ---------------------------------------------------------------------------

EDIT_TOOL_PATTERNS = [
    r'str_replace', r'edit_file', r'write_file', r'file_editor',
    r'create_file', r'apply_patch', r'insert_content',
    r'I\'ll use .{0,40} to edit', r'using .{0,40} edit tool',
    r'FileEditorTool', r'str_replace_editor',
]

HEREDOC_PATTERNS = [
    r'cat >.+<<.{0,10}EOF',
    r'tee .+<<.{0,10}EOF',
    r'printf .{0,200}\\\\n.{0,200}\\\\n',  # printf with many escaped newlines
]

RETRY_PATTERNS = [
    r'THOUGHT:.{0,200}(retry|try again|attempt again|previous attempt failed)',
]


def classify_failure(trial: Trial) -> tuple[str, str]:
    """Return (failure_mode, notes) for a failed trial."""
    text_all = " ".join(trial.thought_snippets + trial.observation_snippets)
    text_lower = text_all.lower()

    # 1. Parser failure: scaffold explicitly couldn't extract an action
    if trial.zero_action_steps > 0 or "found 0 actions" in text_lower:
        return "parser_failure", f"{trial.zero_action_steps} zero-action steps"

    # 2. Wrong tool name: model invoked a non-existent tool by name
    non_bash = [t for t in trial.tool_names if t not in ("bash_command", "terminal", "execute_command")]
    if non_bash or "[invented_tool]" in trial.tool_names:
        return "wrong_tool_name", f"tools seen: {non_bash}"

    # 3. Timeout spiral with high output tokens
    if trial.exception == "AgentTimeoutError":
        if trial.output_tokens > 20000:
            return "timeout_spiral", f"timeout, {trial.output_tokens:,} output tokens, {trial.total_steps} steps"
        return "timeout_spiral", f"timeout after {trial.total_steps} steps"

    # 4. Edit tool emulation: model reasoning explicitly mentions wanting/simulating edit tools
    for pat in EDIT_TOOL_PATTERNS:
        if re.search(pat, text_all, re.IGNORECASE):
            return "edit_tool_emulation", f"pattern: {pat[:40]}"

    # 5. Heredoc overflow: complex cat/tee heredoc likely broke parsing
    for pat in HEREDOC_PATTERNS:
        if re.search(pat, text_all, re.IGNORECASE):
            return "bash_heredoc_overflow", f"heredoc pattern found"

    # 6. Repeated retry loop
    retry_count = sum(1 for t in trial.thought_snippets
                      if re.search(r'retry|try again|previous attempt failed', t, re.IGNORECASE))
    if retry_count >= 4:
        return "repeated_retry_loop", f"{retry_count} retry thoughts"

    # 7. Infinite loop detection
    if "loop" in text_lower and ("detect" in text_lower or "stuck" in text_lower):
        return "infinite_loop_detection", ""

    # 8. High step count with no timeout (slow spiral)
    if trial.total_steps >= 15 and trial.output_tokens > 15000:
        return "timeout_spiral", f"no timeout error but {trial.total_steps} steps, {trial.output_tokens:,} output tokens"

    # 9. Task misread signals
    if "wrong" in text_lower and "task" in text_lower and trial.total_steps <= 5:
        return "task_misread", ""

    # 10. Env setup
    if any(k in text_lower for k in ("not found", "no module", "cannot install", "permission denied")):
        if trial.total_steps <= 6:
            return "env_setup_failure", ""

    return "other", f"steps={trial.total_steps}, out_tokens={trial.output_tokens}"


# ---------------------------------------------------------------------------
# Main analysis
# ---------------------------------------------------------------------------

def analyze_scaffold(scaffold_name: str, scaffold_url: str,
                     max_tasks: int, cache_dir: Optional[Path]) -> list[Trial]:
    print(f"\n{'='*60}")
    print(f"Scaffold: {scaffold_name}")
    print(f"{'='*60}")

    tasks = get_task_list(scaffold_url, cache_dir)
    print(f"  Found {len(tasks)} tasks")

    # Only tasks with at least one failure
    failed_tasks = [t for t in tasks if t["failures"] > 0]
    print(f"  Tasks with failures: {len(failed_tasks)}")

    if max_tasks:
        failed_tasks = failed_tasks[:max_tasks]

    all_trials = []

    for task_info in failed_tasks:
        task = task_info["task"]
        print(f"  [{task}] {task_info['failures']}/{task_info['trials']} failed", end="", flush=True)

        trials = get_trial_list(scaffold_url, task, cache_dir)
        if not trials:
            print(" [no trial URLs found]")
            continue

        for t_info in trials:
            trial = parse_trial_page(t_info["url"], scaffold_name, task, cache_dir)
            if trial is None:
                continue

            if not trial.passed:
                mode, notes = classify_failure(trial)
                trial.failure_mode = mode
                trial.failure_notes = notes

            all_trials.append(trial)
            print(".", end="", flush=True)

        print()

    return all_trials


def print_report(all_trials: list[Trial]) -> str:
    lines = []

    def ln(s=""):
        lines.append(s)
        print(s)

    ln("# Terminal-Bench 2.0 — Failure Mode Analysis")
    ln("## Single-tool scaffolds: mini-swe-agent vs terminus-2 (both GPT-5)")
    ln()

    scaffolds = list(set(t.scaffold for t in all_trials))

    # ---- Per-scaffold failure mode table ----
    for scaffold in sorted(scaffolds):
        trials = [t for t in all_trials if t.scaffold == scaffold]
        failed  = [t for t in trials if not t.passed]
        passed  = [t for t in trials if t.passed]

        ln(f"## {scaffold}")
        ln(f"Trials analyzed: {len(trials)} | Passed: {len(passed)} | Failed: {len(failed)}")
        ln()

        # Failure mode frequency
        mode_counts = Counter(t.failure_mode for t in failed)
        ln("### Failure modes")
        ln(f"| Mode | Count | % of failures |")
        ln(f"|------|-------|--------------|")
        for mode, count in mode_counts.most_common():
            pct = 100 * count / len(failed) if failed else 0
            ln(f"| {mode} | {count} | {pct:.0f}% |")
        ln()

        # Token comparison
        if passed and failed:
            avg_out_pass = sum(t.output_tokens for t in passed) / len(passed)
            avg_out_fail = sum(t.output_tokens for t in failed) / len(failed)
            avg_tot_pass = sum(t.total_tokens  for t in passed) / len(passed)
            avg_tot_fail = sum(t.total_tokens  for t in failed) / len(failed)
            ln("### Token usage: passing vs failing")
            ln(f"| Metric | Passing | Failing | Ratio |")
            ln(f"|--------|---------|---------|-------|")
            ln(f"| Avg output tokens | {avg_out_pass:,.0f} | {avg_out_fail:,.0f} | {avg_out_fail/avg_out_pass:.1f}x |")
            ln(f"| Avg total tokens  | {avg_tot_pass:,.0f} | {avg_tot_fail:,.0f} | {avg_tot_fail/avg_tot_pass:.1f}x |")
            avg_steps_pass = sum(t.total_steps for t in passed) / len(passed)
            avg_steps_fail = sum(t.total_steps for t in failed) / len(failed)
            ln(f"| Avg steps         | {avg_steps_pass:.1f} | {avg_steps_fail:.1f} | {avg_steps_fail/avg_steps_pass:.1f}x |")
            ln()

        # Notable failure examples
        ln("### Notable failures (by mode)")
        shown = set()
        for mode in mode_counts:
            examples = [t for t in failed if t.failure_mode == mode][:2]
            for ex in examples:
                if ex.trial_id in shown:
                    continue
                shown.add(ex.trial_id)
                ln(f"**{mode}** — task: `{ex.task}`, steps: {ex.total_steps}, "
                   f"output tokens: {ex.output_tokens:,}")
                if ex.failure_notes:
                    ln(f"  - Notes: {ex.failure_notes}")
                if ex.thought_snippets:
                    snippet = ex.thought_snippets[0][:200]
                    ln(f"  - First THOUGHT: `{snippet}`")
                ln()

    # ---- Cross-scaffold comparison ----
    ln("## Cross-scaffold comparison")
    ln()
    ln("| Metric | mini-swe-agent | terminus-2 |")
    ln("|--------|---------------|------------|")
    for metric_name, fn in [
        ("Trials analyzed", lambda ts: len(ts)),
        ("Pass rate", lambda ts: f"{100*sum(t.passed for t in ts)/len(ts):.0f}%" if ts else "N/A"),
        ("Avg output tok (fail)", lambda ts: f"{sum(t.output_tokens for t in ts if not t.passed)/max(1,sum(1 for t in ts if not t.passed)):,.0f}"),
        ("parser_failure count", lambda ts: sum(1 for t in ts if t.failure_mode == 'parser_failure')),
        ("timeout_spiral count", lambda ts: sum(1 for t in ts if t.failure_mode == 'timeout_spiral')),
        ("edit_tool_emulation count", lambda ts: sum(1 for t in ts if t.failure_mode == 'edit_tool_emulation')),
        ("wrong_tool_name count", lambda ts: sum(1 for t in ts if t.failure_mode == 'wrong_tool_name')),
    ]:
        msa = [t for t in all_trials if t.scaffold == "mini-swe-agent"]
        t2  = [t for t in all_trials if t.scaffold == "terminus-2"]
        ln(f"| {metric_name} | {fn(msa)} | {fn(t2)} |")

    ln()
    ln("## Key findings")
    ln()
    # Auto-generate summary
    msa_failed = [t for t in all_trials if t.scaffold == "mini-swe-agent" and not t.passed]
    t2_failed  = [t for t in all_trials if t.scaffold == "terminus-2"     and not t.passed]

    for scaffold_failed, name in [(msa_failed, "mini-swe-agent"), (t2_failed, "terminus-2")]:
        if not scaffold_failed:
            continue
        top_mode = Counter(t.failure_mode for t in scaffold_failed).most_common(1)[0]
        avg_out = sum(t.output_tokens for t in scaffold_failed) / len(scaffold_failed)
        ln(f"- **{name}**: top failure mode is `{top_mode[0]}` "
           f"({top_mode[1]}/{len(scaffold_failed)} failing trials = "
           f"{100*top_mode[1]/len(scaffold_failed):.0f}%). "
           f"Mean output tokens on failures: {avg_out:,.0f}.")

    ln()
    ln("## Methodology")
    ln()
    ln("Trajectories scraped from tbench.ai HTML (SSR, no auth required). "
       "Each trial page contains rendered step data including tool call names, "
       "THOUGHT reasoning text, and scaffold observation responses. "
       "Failure modes assigned by rule-based classifier on that text. "
       "Token counts from the trial metadata header. "
       "All raw data cached locally under `./cache/`.")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache-dir", default="./cache",
                        help="Directory to cache HTML responses")
    parser.add_argument("--max-tasks", type=int, default=0,
                        help="Max tasks per scaffold (0 = all)")
    parser.add_argument("--output", default="failure_modes.md")
    parser.add_argument("--json-output", default="trajectories.json")
    parser.add_argument("--scaffold", choices=list(SCAFFOLDS.keys()) + ["both"],
                        default="both")
    args = parser.parse_args()

    cache_dir = Path(args.cache_dir) if args.cache_dir else None

    all_trials = []

    target_scaffolds = list(SCAFFOLDS.items()) if args.scaffold == "both" \
        else [(args.scaffold, SCAFFOLDS[args.scaffold])]

    for name, url in target_scaffolds:
        trials = analyze_scaffold(name, url, args.max_tasks, cache_dir)
        all_trials.extend(trials)

    print(f"\nTotal trials collected: {len(all_trials)}")
    print(f"  Passed: {sum(t.passed for t in all_trials)}")
    print(f"  Failed: {sum(not t.passed for t in all_trials)}")

    # JSON dump
    json_path = Path(args.json_output)
    with json_path.open("w") as f:
        json.dump(
            [vars(t) for t in all_trials],
            f, indent=2
        )
    print(f"\nRaw data → {json_path}")

    # Markdown report
    report = print_report(all_trials)
    Path(args.output).write_text(report)
    print(f"Report → {args.output}")


if __name__ == "__main__":
    main()
