# Raw trajectory JSON

This directory is where `fetch_trajectories.py` writes per-trial ATIF trajectory JSON files (one per `{trial_uuid}-traj.json`).

**Nothing is committed here.** Two reasons:

1. **Supabase 503.** As of 2026-04-25, `tbench.ai`'s storage bucket returns 503 for every trajectory file request. The Next.js Server Action that issues signed URLs works correctly — the downstream object fetch fails because the files are not in the bucket. There is nothing to commit.
2. **Reproducibility.** When the bucket is populated, anyone can rerun `fetch_trajectories.py` to repopulate this directory. The HTML cache (in `./cache/` at the repo root) is what the analysis actually reads from today, and it's `.gitignore`'d for the same reason — it's large and rebuildable.

If you have a way to access the trajectory JSONs (a different bucket, an exported dataset, etc.), drop them here as `{trial_uuid}-traj.json` and `analyze_trajectories.py` will pick them up.
