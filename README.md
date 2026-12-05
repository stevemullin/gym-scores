# Meet Tracker

A small live-score page for one MeetScoresOnline meet, made for following along on a phone at the gym.

- **Live URL:** https://mlg.themullins.org (also https://gym-scores-3ndk.onrender.com) (Render free tier, workspace "pga app", service `gym-scores`)
- **Current meet:** 2026 Liberty Cup, MSO meet 37407 (`MEETS` env var on Render)
- **Domain:** Cloudflare CNAME `mlg` -> gym-scores-3ndk.onrender.com (DNS only, grey cloud), added as a custom domain on the Render service
- **Repo:** github.com/stevemullin/gym-scores (private). Pushing to `main` redeploys.

## What it does
- Standings grouped by level and division, with each event's score and place plus all-around
- Filter by session, level or gym, or search by name
- Star gymnasts to pin them in a "My gymnasts" box (saved in that phone's browser)
- "Just posted" strip from MSO's live feed, and changed scores flash yellow
- Checks for new scores every 20 seconds while the meet is in progress (60 seconds otherwise), and pauses while the tab is hidden
- Optional phone alert when a starred gymnast gets a new score (the 🔔 button)
- **Live log** (button on the meet page, or `#/meet/<id>/log`): every score in the order it was posted, newest first, with the time, event, place, and the same filters. Starred gymnasts are bold. Times marked `~` were noticed in the full results rather than the live feed, so they're approximate.

- **Athlete page** (`#/athlete/<id>`, linked by first name in the top bar): personal bests per event, all-around wins and podiums, a chart of all-around score by meet with level bands, season averages, and every meet with event scores and places. It reads the athlete's MSO "My Scores" page, cached for an hour. Only IDs listed in the `ATHLETES` env var work (Audrey is 1041821).

- **Defaults for family:** the standings and live log open on `DEFAULT_LEVEL` (6), athletes in `ATHLETES` are starred on a phone's first visit, and groups with a starred gymnast are listed first. Anyone can change filters or stars, and their choice sticks. Gymnasts from gyms in `TEAM` ("MLG,Main Line", prefix match) get a teal box in the standings, Just posted and live log.

- **Podium** (`#/meet/<id>/podium`, 🏆 button on the meet page): all-around podium for the first starred gymnast's level and division (or `?level=6&div=...`), revealed 3rd, 2nd, 1st with confetti, plus that gymnast's event placings and each event's top 3. Shows "Unofficial" until every gymnast in the division has four scores or the session ends.

## How it gets data
`server.py` (plain Python, no dependencies) calls MSO's own JSON endpoints and caches the results.
All visitors share that cache, and the server waits at least 2 seconds between requests to MSO.
It reads the live feed at most every 20 seconds, and reloads the full results only when the feed shows something new (at least every 2 minutes).
If an MSO request fails, it isn't retried for 30 seconds, and visitors keep seeing the last good data.
So the load on MSO stays the same however many people have the page open (tested: 20 phones refreshing constantly for a minute caused 8 MSO requests).
While the server is awake, a background loop keeps the live log recording even if nobody has the page open.
The log is also saved to a file and in each phone's browser. Render's free tier wipes the server's copy on redeploy or after it sleeps, so leave a tab open during the meet.
When a meet is over (MSO status 3 "Meet Complete", or 36 hours after its last scheduled day), the background loop stops checking it, visitors' requests reuse a 6-hour cache, and open pages stop refreshing and show "final results".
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
