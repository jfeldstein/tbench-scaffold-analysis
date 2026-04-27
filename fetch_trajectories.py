"""
fetch_trajectories.py — Download tbench.ai trajectory JSON files via the Next.js Server Action.

Architecture:
  1. POST to the trial page URL with Next.js Server Action headers.
     The server returns a Supabase signed URL for the trajectory JSON.
  2. GET the signed URL to download the raw ATIF trajectory JSON.
  3. Save to --cache-dir / {scaffold} / {trial_id}-traj.json

Known blockers (as of 2026-04-25):
  - BLOCKER 1: The VM proxy (localhost:3128) blocks both tbench.ai and supabase.co
    with X-Proxy-Error: blocked-by-allowlist. Run this script from a machine with
    direct internet access, or set HTTPS_PROXY to a permissive proxy.
  - BLOCKER 2: Supabase storage returns 503 for all trajectory files, indicating
    the files have not been uploaded to the bucket. The signed URL mechanism works
    (200 from the tbench.ai server action) but the downstream storage fetch fails.
    If tbench.ai populates the storage bucket, re-run without other changes.

Usage:
  python fetch_trajectories.py \\
    --scaffold mini-swe-agent \\
    --cache-dir ./cache \\
    --max-tasks 20 \\
    [--task-checksums checksums.json]

  python fetch_trajectories.py --scaffold terminus-2 --cache-dir ./cache

Discovered via Chrome MCP interception (2026-04-25):
  Next.js Server Action endpoint: POST {trial_page_url}
  Required headers:
    next-action: 60b8d61c7979e7548dc2018fa9ab98569fc42f6b19
    next-router-state-tree: (see ROUTER_STATE_TREE below)
    Accept: text/x-component
  Request body (JSON array): ["<trial_uuid>", "trajectory"]
  Response: RSC stream, line starting with '1:' contains the signed URL string.

  Signed URL format:
    https://jccajjvblmajkbwqsmaz.supabase.co/storage/v1/object/sign/trials/{trial_id}-traj.json?token=...&download=
  Token TTL: 60 seconds — fetch immediately after receiving.
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

try:
    import requests
except ImportError:
    print("pip install requests --break-system-packages")
    sys.exit(1)

# ── Constants ────────────────────────────────────────────────────────────────

BASE_URL = "https://www.tbench.ai"
SUPABASE_HOST = "https://jccajjvblmajkbwqsmaz.supabase.co"

NEXT_ACTION_HASH = "60b8d61c7979e7548dc2018fa9ab98569fc42f6b19"

ROUTER_STATE_TREE = json.dumps([
    "", {
        "children": ["leaderboard", {
            "children": ["terminal-bench", {
                "children": ["__PAGE__", {}]
            }]
        }]
    }
])

SCAFFOLDS = {
    "mini-swe-agent": f"{BASE_URL}/leaderboard/terminal-bench/2.0/mini-swe-agent/unknown/gpt-5%40openai",
    "terminus-2":     f"{BASE_URL}/leaderboard/terminal-bench/2.0/terminus-2/2.0.0/gpt-5%40openai",
}

HEADERS_BASE = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    "Accept": "text/x-component",
    "next-action": NEXT_ACTION_HASH,
    "next-router-state-tree": ROUTER_STATE_TREE,
    "Content-Type": "application/json",
}

UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
SIGNED_URL_RE = re.compile(r'1:"(https://[^"]+)"')


# ── Helpers ───────────────────────────────────────────────────────────────────

def get_trial_ids(session: requests.Session, scaffold_url: str, task_checksum: str) -> list[str]:
    """Fetch the task page HTML and extract trial UUIDs."""
    url = f"{scaffold_url}/{task_checksum}"
    try:
        r = session.get(url, timeout=15)
        r.raise_for_status()
        ids = list(dict.fromkeys(UUID_RE.findall(r.text)))  # deduplicated, order-preserved
        return ids[:5]  # max 5 trials per task
    except Exception as e:
        print(f"  [warn] Failed to fetch task page {url}: {e}")
        return []


def get_signed_url(session: requests.Session, trial_page_url: str, trial_id: str) -> str | None:
    """Call the Next.js Server Action to get a fresh Supabase signed URL."""
    body = json.dumps([trial_id, "trajectory"])
    try:
        r = session.post(
            trial_page_url,
            data=body,
            headers=HEADERS_BASE,
            timeout=15,
        )
        r.raise_for_status()
        m = SIGNED_URL_RE.search(r.text)
        if m:
            return m.group(1)
        print(f"  [warn] No signed URL in response for {trial_id}: {r.text[:200]}")
        return None
    except Exception as e:
        print(f"  [warn] Server action failed for {trial_id}: {e}")
        return None


def download_trajectory(session: requests.Session, signed_url: str, out_path: Path) -> bool:
    """Download the trajectory JSON from the Supabase signed URL."""
    try:
        r = session.get(signed_url, timeout=30)
        if r.status_code == 503:
            print(f"  [warn] Supabase 503 — file not in storage bucket (known blocker)")
            return False
        r.raise_for_status()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(r.content)
        return True
    except Exception as e:
        print(f"  [warn] Download failed: {e}")
        return False


def fetch_trial_page_html(session: requests.Session, trial_page_url: str, out_path: Path) -> bool:
    """Fallback: save the rendered trial page HTML when trajectory JSON unavailable."""
    try:
        r = session.get(trial_page_url, timeout=20)
        r.raise_for_status()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(r.text, encoding="utf-8")
        return True
    except Exception as e:
        print(f"  [warn] HTML fallback failed: {e}")
        return False


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Fetch tbench.ai trajectory files")
    parser.add_argument("--scaffold", choices=list(SCAFFOLDS.keys()), required=True)
    parser.add_argument("--cache-dir", default="./cache")
    parser.add_argument("--max-tasks", type=int, default=None)
    parser.add_argument("--task-checksums", default=None,
                        help="JSON file: list of [task_name, checksum, pass_rate] triples")
    parser.add_argument("--failing-only", action="store_true", default=True,
                        help="Only fetch trials for tasks with pass_rate < 1.0")
    parser.add_argument("--html-fallback", action="store_true", default=True,
                        help="Fall back to saving HTML page when JSON unavailable")
    args = parser.parse_args()

    cache_dir = Path(args.cache_dir)
    scaffold_url = SCAFFOLDS[args.scaffold]

    # Load task list
    if args.task_checksums:
        tasks = json.loads(Path(args.task_checksums).read_text())
    else:
        # Default: all 89 tasks from mini-swe-agent leaderboard (checksums are scaffold-agnostic)
        tasks_file = Path(__file__).parent / "task_checksums.json"
        if tasks_file.exists():
            tasks = json.loads(tasks_file.read_text())
        else:
            print(f"task_checksums.json not found at {tasks_file}. "
                  f"Pass --task-checksums <file> with a list of [name, checksum, pass_rate] triples.")
            sys.exit(1)

    if args.failing_only:
        tasks = [t for t in tasks if t[2] < 1.0]
        print(f"Filtered to {len(tasks)} tasks with pass_rate < 1.0")

    if args.max_tasks:
        tasks = tasks[:args.max_tasks]

    print(f"Fetching {len(tasks)} tasks from {args.scaffold}")
    print(f"Cache dir: {cache_dir}")
    print()

    session = requests.Session()
    session.headers.update({"User-Agent": HEADERS_BASE["User-Agent"]})

    results = {"fetched": 0, "supabase_503": 0, "html_fallback": 0, "failed": 0}

    for i, (task_name, checksum, pass_rate) in enumerate(tasks):
        print(f"[{i+1}/{len(tasks)}] {task_name} (pass={pass_rate})")

        trial_ids = get_trial_ids(session, scaffold_url, checksum)
        if not trial_ids:
            print(f"  No trial IDs found")
            continue

        print(f"  {len(trial_ids)} trials: {', '.join(t[:8] for t in trial_ids)}")

        for trial_id in trial_ids:
            trial_page_url = f"{scaffold_url}/{checksum}/{trial_id}"
            json_out = cache_dir / args.scaffold / f"{trial_id}-traj.json"
            html_out = cache_dir / args.scaffold / f"{trial_id}-page.html"

            if json_out.exists():
                print(f"  {trial_id[:8]}... cached")
                results["fetched"] += 1
                continue

            # Try JSON via server action → Supabase
            signed_url = get_signed_url(session, trial_page_url, trial_id)
            if signed_url:
                ok = download_trajectory(session, signed_url, json_out)
                if ok:
                    print(f"  {trial_id[:8]}... ✓ JSON saved ({json_out.stat().st_size} bytes)")
                    results["fetched"] += 1
                    time.sleep(0.2)
                    continue
                else:
                    results["supabase_503"] += 1

            # Fallback: save HTML
            if args.html_fallback and not html_out.exists():
                ok = fetch_trial_page_html(session, trial_page_url, html_out)
                if ok:
                    print(f"  {trial_id[:8]}... ✓ HTML fallback ({html_out.stat().st_size} bytes)")
                    results["html_fallback"] += 1
                else:
                    results["failed"] += 1
            elif html_out.exists():
                print(f"  {trial_id[:8]}... HTML cached")
                results["html_fallback"] += 1

            time.sleep(0.3)  # be polite

    print()
    print("── Summary ──────────────────────────────────────────────────────")
    print(f"JSON fetched:    {results['fetched']}")
    print(f"Supabase 503:    {results['supabase_503']}  (files not in storage — known blocker)")
    print(f"HTML fallback:   {results['html_fallback']}")
    print(f"Failed:          {results['failed']}")
    print()
    print("Next step: python analyze_trajectories.py --cache-dir", cache_dir,
          "--scaffold", args.scaffold, "--output failure_modes.md")


if __name__ == "__main__":
    main()
