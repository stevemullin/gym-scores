# Gymnastics score sites: how they fit together (probed 2026-12-05)

## The short version
MeetScoresOnline (MSO) is the source. The other two show MSO's data again.

| Site | What it is | Tech | Data access |
|---|---|---|---|
| meetscoresonline.com | Source of record. Meets push scores to it (live scoring software or uploads) | ASP.NET + Prototype.js, client-side JSON | Undocumented JSON endpoints, no login, no Cloudflare |
| meetscoresnow.com | Lightweight mobile front end. Footer: "Information provided by MeetScoresOnline.com". Uses MSO event IDs | PHP, server-rendered | HTML only, behind Cloudflare bot check. Empty for meets without MSO live data |
| mymeetscores.com | Aggregator/archive: Top 100, personal bests, team rankings, crowd-added scores | Perl (`mmsmeet4.pl`), server-rendered | HTML only, behind Cloudflare bot check. Has its own meet IDs (e.g. 96934 = MSO 37099) |

The lag differences come from this chain: scoring table -> MSO -> (copy/scrape on a schedule) -> MSN / MMS.
Meets that don't use MSO's live scoring only show up after someone uploads the final results.

## MSO endpoints (verified working without login)
IDs: `meetid` (URL /R37099), `eventid` (34267, also used by MeetScoresNow), `gymnastid`, `scoresid`.

1. Live feed (what the site polls)
   `GET https://www.meetscoresonline.com/Ajax.LiveScores.aspx?p_meetid=37099&p_TimeLive=240`
   QueryID `realtime_scores`. Rows = scores stored in the last N seconds (TimeLive = seconds since stored).
   Fields: scoresid, meetid, TimeLive, gymnastid, usagnum, compnum, full_name, Event, ScoreType, ...

2. Full results for a session/level/division
   `POST https://www.meetscoresonline.com/Ajax.ProjectsJson.msoMeet.aspx?_cpn=999999`
   body: `query_name=lookup_scores&p_meetid=37099&p_session=A01` (also p_level, p_division, p_gym, p_gymnastid, p_eventid)
   Rows: fullname, gym, sess, level, div, EventType (ARTW/ARTM), EventScore1-6, EventPlace1-6, AAScore, AAPlace, FigB* ...
   Event order ARTW: VT, UB, BB, FX. ARTM: FX, PH, SR, VT, PB, HB.
   Names are lightly obfuscated with HTML entities ("C&#111;ra") - html.unescape() fixes it.

3. Session list: embedded in the R page HTML as `Session={"result":{"row":[...]}}` (meetid, eventid, session, level, div, total).
   Other queries in mso.Projects.014.js: lookup_meet, lookup_sessionsAll, lookup_gymnast, lookup_club, etc.
   Other projects: msoGymnast, msoClub, msoEvent, Live.

## Rules / caution
- MSO footer: "Data is for personal use only; scraping or commercial use is prohibited."
- robots.txt: `Crawl-delay: 10`.
- Personal-use dashboard polling a few meets politely is the realistic lane. Don't republish or build a public product on it without asking MSO.
- Endpoints are undocumented and change (the JS has recent edits), so expect breakage.
