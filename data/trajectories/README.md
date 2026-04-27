# Raw trajectory JSON (not used by the analysis)

This directory exists for `fetch_trajectories.py` — an optional script that tries to download per-trial ATIF trajectory JSON from `tbench.ai`'s Supabase storage. It is **not** part of the working analysis pipeline. `analyze_trajectories.py` reads rendered HTML pages from `tbench.ai` directly and doesn't touch this directory.

Nothing is committed here, and the analysis doesn't need it.

If you ever want to populate it: run `fetch_trajectories.py`. Today it returns Supabase 503s because the bucket isn't populated. If that changes, files land here as `{trial_uuid}-traj.json`.
