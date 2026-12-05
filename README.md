# Meet Tracker

A small live-score page for one MeetScoresOnline meet, made for following along on a phone at the gym.

- **Live URL:** https://gym-scores-3ndk.onrender.com (Render free tier, workspace "pga app", service `gym-scores`)
- **Current meet:** 2026 Liberty Cup, MSO meet 37407 (`MEETS` env var on Render)
- **Repo:** github.com/stevemullin/gym-scores (private). Pushing to `main` redeploys.

## What it does
- Standings grouped by level and division, with each event's score and place plus all-around
- Filter by session, level or gym, or search by name
- Star gymnasts to pin them in a "My gymnasts" box (saved in that phone's browser)
- "Just posted" strip from MSO's live feed, and changed scores flash yellow
- Checks for new scores every 20 seconds while the meet is in progress (60 seconds otherwise), and pauses while the tab is hidden
- Optional phone alert when a starred gymnast gets a new score (the 🔔 button)

## How it gets data
`server.py` (plain Python, no dependencies) calls MSO's own JSON endpoints and caches the results.
All visitors share that cache, and the server waits at least 2 seconds between requests to MSO.
It reads the live feed at most every 20 seconds, and reloads the full results only when the feed shows something new (at least every 2 minutes).
See FINDINGS.md for the endpoints.

## Change the meet
In Render, set `MEETS` to the new MSO ID (the number after `/R` in the meet URL; comma-separate several).
Changing env vars through the API doesn't redeploy on its own, so start a manual deploy afterward.
If `MEETS` is empty, the home page lists every meet on MSO.

## Run locally
```
python3 server.py            # http://localhost:8765
MEETS=37407 python3 server.py
```

## Notes
- Free Render sleeps after 15 minutes with no visitors. The first load after that takes about 50 seconds.
- MSO data is for personal use only (their terms). Keep this private.
