#!/usr/bin/env python3
"""Local live-score tracker for MeetScoresOnline (personal use).

Runs a small web server that proxies MSO's JSON endpoints with caching and
a global throttle, so several open tabs never hit MSO more than one tracker would.

    python3 server.py            # then open http://localhost:8765
"""
import html
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "8765"))
MSO = "https://www.meetscoresonline.com"
UA = "Mozilla/5.0 (personal score tracker)"
HERE = os.path.dirname(os.path.abspath(__file__))
# Comma-separated MSO meet IDs. When set, only these meets are served and the
# home page jumps straight to the first one (keeps a public deploy from being
# used as an open proxy to MSO).
MEETS = [int(x) for x in os.environ.get("MEETS", "").replace(" ", "").split(",") if x]
# Comma-separated MSO athlete IDs that get a history page (#/athlete/<id>).
ATHLETES = [int(x) for x in os.environ.get("ATHLETES", "").replace(" ", "").split(",") if x]
# Level the standings and live log show by default (a visitor can change it).
DEFAULT_LEVEL = os.environ.get("DEFAULT_LEVEL", "").strip()
# Gyms to highlight (case-insensitive prefix match), e.g. "MLG,Main Line".
TEAM = [x.strip() for x in os.environ.get("TEAM", "").split(",") if x.strip()]
HOST = os.environ.get("HOST", "0.0.0.0" if os.environ.get("RENDER") else "127.0.0.1")

# Politeness knobs
MIN_UPSTREAM_GAP = 2.0     # seconds between any two requests to MSO
LIVE_TTL = 20              # live feed cache
SCORES_MAX_AGE = 120       # refetch full results at least this often while watched
DONE_TTL = 6 * 3600        # once a meet is over, check MSO at most this often (only if someone visits)
SCORES_MIN_AGE = 20        # ...and never more often than this
HOME_TTL = 300
INFO_TTL = 3600
ATHLETE_TTL = 3600
ERROR_BACKOFF = 30         # after a failed MSO request, wait this long before retrying it

EVENTS = {
    "ARTW": ["VT", "UB", "BB", "FX"],
    "ARTM": ["FX", "PH", "SR", "VT", "PB", "HB"],
}

_upstream_lock = threading.Lock()
_last_upstream = [0.0]
_cache = {}
_cache_lock = threading.Lock()


def fetch(url, data=None):
    """One throttled request to MSO. Returns text."""
    with _upstream_lock:
        wait = MIN_UPSTREAM_GAP - (time.time() - _last_upstream[0])
        if wait > 0:
            time.sleep(wait)
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        req = urllib.request.Request(url, data=body, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.read().decode("utf-8", "replace")
        finally:
            _last_upstream[0] = time.time()


_failed = {}  # key -> (time, error) of the last failed upstream fetch


def cached(key, ttl, fn):
    """Shared cache: however many people have the page open, MSO is asked at
    most once per ttl for each key. Failures back off for ERROR_BACKOFF."""
    with _cache_lock:
        hit = _cache.get(key)
        fail = _failed.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    if fail and time.time() - fail[0] < ERROR_BACKOFF:
        if hit:
            return hit[1]
        raise RuntimeError("MSO unavailable, retrying shortly (%s)" % fail[1])
    try:
        val = fn()
    except Exception as e:  # serve stale data rather than fail
        with _cache_lock:
            _failed[key] = (time.time(), e)
        if hit:
            print("upstream error, serving stale %s: %s" % (key, e), file=sys.stderr)
            return hit[1]
        raise
    with _cache_lock:
        _failed.pop(key, None)
    with _cache_lock:
        _cache[key] = (time.time(), val)
    return val


def un(s):
    return html.unescape(s or "").strip()


def num(s):
    try:
        return float(s) if s not in (None, "") else None
    except ValueError:
        return None


# ---------- upstream parsers ----------

def get_meets():
    """Meet cards from the MSO home page."""
    h = fetch(MSO + "/")
    out = []
    for m in re.finditer(r'<div class="meet-container([^"]*)"([^>]*)>(.*?)</div></div></div>', h, re.S):
        cls, attrs, inner = m.groups()
        a = dict(re.findall(r'data-([a-z-]+)="([^"]*)"', attrs))
        if "meetid" not in a:
            continue
        def pick(pat):
            x = re.search(pat, inner, re.S)
            return un(re.sub(r"<[^>]+>", "", x.group(1))) if x else ""
        status_cls = re.search(r"status-(\d+)", cls)
        out.append({
            "meetid": int(a["meetid"]),
            "state": a.get("state", ""),
            "type": a.get("event-type", ""),
            "name": pick(r'<h3 class="title">(.*?)</h3>'),
            "status": pick(r'<p class="meet-status[^"]*">(.*?)</p>'),
            "badge": pick(r'<span class="meet-status-badge[^"]*">(.*?)</span>'),
            "city": pick(r'<div class="meet-city[^"]*">(.*?)</div>'),
            "dates": pick(r'<div class="meet-dates">(.*?)(?:</div>|$)'),
            "active": "meet-active" in cls,
            "statusCode": int(status_cls.group(1)) if status_cls else None,
        })
    seen, uniq = set(), []
    for m in out:
        if m["meetid"] not in seen:
            seen.add(m["meetid"])
            uniq.append(m)
    return uniq


def _blob(h, name):
    i = h.find(name + "={")
    if i < 0:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(h[i + len(name) + 1:])
        return obj
    except ValueError:
        return None


def get_info(meetid):
    h = fetch("%s/R%d" % (MSO, meetid))
    meet = _blob(h, "Meet") or {}
    sess = (_blob(h, "Session") or {}).get("result", {}).get("row", [])
    etype = meet.get("EventType") or "ARTW"
    return {
        "meetid": meetid,
        "name": un(meet.get("MeetName")),
        "type": etype,
        "events": EVENTS.get(etype, EVENTS["ARTW"]),
        "host": un(meet.get("HostClub")),
        "city": un(meet.get("MeetCity")),
        "state": un(meet.get("MeetState")),
        "dates": un(meet.get("meetfulldate_long")),
        "sessions": [{"session": s.get("session"), "level": s.get("level"),
                      "div": s.get("div"), "total": int(s.get("total") or 0)} for s in sess],
        "msoUrl": "%s/R%d" % (MSO, meetid),
        "endDate": meet.get("meettodate") or "",
    }


def get_live(meetid):
    raw = fetch("%s/Ajax.LiveScores.aspx?p_meetid=%d&p_TimeLive=600" % (MSO, meetid))
    r = json.loads(raw)["results"][0]
    rows = (r.get("result") or {}).get("row") or []
    subs = [((s.get("result") or {}).get("row") or [{}]) for s in (r.get("subresults") or [])]
    status = subs[0][0] if len(subs) > 0 and subs[0] else {}
    prog = subs[1][0] if len(subs) > 1 and subs[1] else {}
    return {
        "status": un(status.get("StatusText")),
        "statusCode": status.get("Status"),
        "modified": status.get("ScoresModified"),
        "progress": {
            "session": prog.get("CurrentSession"),
            "rotation": prog.get("Rotation"),
            "totalRotations": prog.get("TotalRotations"),
            "posted": prog.get("ScoresPosted"),
            "total": prog.get("TotalScores"),
            "pct": prog.get("PercentageComplete"),
        },
        "recent": [{
            "scoresid": int(x.get("scoresid") or 0),
            "gymnastid": int(x.get("gymnastid") or 0),
            "name": un(x.get("full_name")),
            "gym": un(x.get("gym")),
            "event": x.get("Event"),
            "score": num(x.get("EventScore")),
            "place": x.get("EventPlace"),
            "aa": num(x.get("AAScore")),
            "aaPlace": x.get("AAPlace"),
            "secondsAgo": int(x.get("TimeLive") or 0),
            "change": x.get("ChangeType"),
        } for x in rows],
    }


def get_scores(meetid):
    raw = fetch("%s/Ajax.ProjectsJson.msoMeet.aspx?_cpn=999999" % MSO,
                {"query_name": "lookup_scores", "p_meetid": str(meetid)})
    r = json.loads(raw)["results"][0]
    if r.get("error"):
        raise RuntimeError(r["error"])
    out = []
    for x in (r.get("result") or {}).get("row") or []:
        n = len(EVENTS.get(x.get("EventType"), EVENTS["ARTW"]))
        out.append({
            "scoresid": int(x.get("scoresid") or 0),
            "gymnastid": int(x.get("gymnastid") or 0),
            "name": un(x.get("fullname")),
            "gym": un(x.get("gym")),
            "session": x.get("sess"),
            "level": x.get("level"),
            "div": x.get("div"),
            "type": x.get("EventType"),
            "scores": [num(x.get("EventScore%d" % i)) for i in range(1, n + 1)],
            "places": [x.get("EventPlace%d" % i) or None for i in range(1, n + 1)],
            "aa": num(x.get("AAScore")),
            "aaPlace": x.get("AAPlace") or None,
        })
    return out


def get_athlete(gid):
    """An athlete's whole MSO history, parsed from their MyScores page."""
    h = fetch("%s/Athlete.MyScores/%d" % (MSO, gid))
    det = re.search(r"MSO_Athlete\.details\s*=\s*(\{.*?\});", h)
    name = ""
    if det:
        try:
            name = un(json.loads(det.group(1)).get("name"))
        except ValueError:
            pass
    text = lambda s: un(re.sub(r"<[^>]+>", "", s or ""))
    meets = []
    rows = list(re.finditer(r'<tr data-meetid="(\d+)"[^>]*data-view="([^"]+)"[^>]*data-season="([^"]*)"[^>]*class="aaview"[^>]*>(.*?)</tr>', h, re.S))
    for i, m in enumerate(rows):
        meetid, view, season, inner = m.groups()
        tds = re.findall(r"<td[^>]*>(.*?)</td>", inner, re.S)
        if len(tds) < 4:
            continue
        lvl = re.search(r'<span class="level">(.*?)</span>', tds[2], re.S)
        div = re.search(r'<span class="div">(.*?)</span>', tds[2], re.S)
        aa = re.findall(r"<span[^>]*>(.*?)</span>", tds[3], re.S)
        # Event scores live in the hidden row that follows (same data-view).
        end = rows[i + 1].start() if i + 1 < len(rows) else len(h)
        block = h[m.end():end]
        events = []
        for e in re.finditer(r'data-event="(\w+)".*?<td class="score">(.*?)</td>\s*<td class="place[^"]*">(.*?)</td>', block, re.S):
            if e.group(1) == "AA":
                continue
            events.append({"event": e.group(1), "score": num(text(e.group(2))), "place": text(e.group(3)) or None})
        level = text(lvl.group(1)) if lvl else ""
        meets.append({
            "meetid": int(meetid), "season": season, "name": text(tds[0]), "gym": text(tds[1]),
            "level": re.sub(r"^Level\s*", "", level), "div": text(div.group(1)) if div else "",
            "aa": num(text(aa[0])) if aa else None, "aaPlace": (text(aa[1]) if len(aa) > 1 else "") or None,
            "events": events, "url": "%s/results/%s/%d" % (MSO, meetid, gid),
        })
    for m in meets:  # MSO shows ".000" for meets with no scores yet
        if not m["aa"]:
            m["aa"] = None
        for e in m["events"]:
            if not e["score"]:
                e["score"] = None
    # Meets MSO doesn't have scores for (e.g. scored on ScoreCat), entered by
    # hand in extra_results.json: {"<gymnastid>": [{meet fields...}]}. An entry
    # replaces an MSO meet with the same meetid or name, otherwise it's added.
    try:
        with open(os.path.join(HERE, "extra_results.json")) as f:
            extra = json.load(f).get(str(gid), [])
    except (OSError, ValueError):
        extra = []
    for x in extra:
        x = dict(x, manual=True)
        same = [i for i, m in enumerate(meets)
                if (x.get("meetid") and m["meetid"] == x.get("meetid")) or m["name"].lower() == x.get("name", "").lower()]
        if same:
            meets[same[0]] = dict(meets[same[0]], **x)
        else:
            meets.append(x)
    return {"id": gid, "name": name, "meets": meets, "msoUrl": "%s/Athlete.MyScores/%d" % (MSO, gid),
            "fetchedAt": time.time()}


def meet_done(meetid, live=None):
    """True once MSO marks the meet complete (status 3), or 36 hours after
    its last scheduled day, in case the scorekeeper never marks it."""
    if live is None:
        live = (_cache.get(("live", meetid)) or (0, {}))[1]
    if str(live.get("statusCode") or "") == "3":
        return True
    info = (_cache.get(("info", meetid)) or (0, {}))[1]
    try:
        end = time.mktime(time.strptime(info.get("endDate", ""), "%m/%d/%Y"))
        return time.time() > end + 86400 + 36 * 3600
    except (ValueError, OverflowError):
        return False


# Per-meet state for deciding when full results need a refetch
_watch = {}
_poll_lock = threading.Lock()


def poll(meetid):
    with _poll_lock:
        if ("info", meetid) not in _cache:  # needed for the end date
            try:
                cached(("info", meetid), INFO_TTL, lambda: get_info(meetid))
            except Exception:
                pass
        done = meet_done(meetid)
        live = cached(("live", meetid), DONE_TTL if done else LIVE_TTL, lambda: get_live(meetid))
        done = meet_done(meetid, live)
        w = _watch.setdefault(meetid, {"sig": None, "at": 0, "scores": None, "failed": 0})
        sig = (live.get("modified"), live["progress"].get("posted"),
               max([x["scoresid"] for x in live["recent"]] or [0]))
        age = time.time() - w["at"]
        backing_off = time.time() - w["failed"] < ERROR_BACKOFF
        if w["scores"] is None and backing_off:
            raise RuntimeError("MSO unavailable, retrying shortly")
        if w["scores"] is None or (not backing_off and age >= SCORES_MIN_AGE and (sig != w["sig"] or age >= (DONE_TTL if done else SCORES_MAX_AGE))):
            try:
                w["scores"] = get_scores(meetid)
                w["at"] = time.time()
                w["sig"] = sig
            except Exception as e:
                w["failed"] = time.time()
                if w["scores"] is None:
                    raise
                print("scores refetch failed, keeping old: %s" % e, file=sys.stderr)
        record(meetid, live, w["scores"])
        return {"live": live, "scores": w["scores"], "scoresFetchedAt": w["at"], "serverTime": time.time(), "done": done}


# ---------- score log (every score in the order it was posted) ----------
#
# Times come from MSO's live feed ("posted N seconds ago"), which only covers
# the last 10 minutes. Anything that shows up in the full results without
# having been in the live feed is logged at the time we noticed it and marked
# approx. Saved to disk so a restart of the same instance keeps it (Render's
# free tier wipes the disk on redeploy or after sleeping).

LOG_MAX = 5000
_logs = {}
_log_lock = threading.Lock()


def _log_path(meetid):
    return os.path.join(HERE, "log-%d.json" % meetid)


def _get_log(meetid):
    lg = _logs.get(meetid)
    if lg is None:
        lg = {"entries": [], "seen": {}, "seq": 0, "baselined": False}
        try:
            with open(_log_path(meetid)) as f:
                saved = json.load(f)
            # Drop repeats (same gymnast, event and score), keeping the earliest.
            uniq, keys = [], set()
            for e in sorted(saved.get("entries", []), key=lambda e: (e["t"], e["id"])):
                k = (e["scoresid"], e["event"], e["score"])
                if k not in keys:
                    keys.add(k)
                    uniq.append(e)
            lg["entries"] = uniq
            lg["seq"] = max([e["id"] for e in uniq] or [0])
            lg["seen"] = saved.get("seen") or {}
            # A snapshot without "seen": rebuild it from the entries so the
            # live feed doesn't log the same scores again.
            for e in uniq:
                evs = EVENTS["ARTM"] if e["event"] in ("PH", "SR", "PB", "HB") else EVENTS["ARTW"]
                if e["event"] in evs:
                    lg["seen"]["%d:%d" % (e["scoresid"], evs.index(e["event"]))] = e["score"]
            lg["baselined"] = bool(saved.get("seen"))
        except (OSError, ValueError):
            pass
        _logs[meetid] = lg
    return lg


def _save_log(meetid, lg):
    tmp = _log_path(meetid) + ".tmp"
    try:
        with open(tmp, "w") as f:
            json.dump({"entries": lg["entries"], "seen": lg["seen"]}, f)
        os.replace(tmp, _log_path(meetid))
    except OSError as e:
        print("could not save log: %s" % e, file=sys.stderr)


def record(meetid, live, scores):
    """Add any score we haven't logged yet. Called after every poll."""
    now = time.time()
    by_id = {r["scoresid"]: r for r in scores or []}
    with _log_lock:
        lg = _get_log(meetid)
        seen, added = lg["seen"], []

        def add(sid, ev_i, score, place, t, approx, extra):
            key = "%d:%d" % (sid, ev_i)
            old = seen.get(key)
            if score is None or old == score:
                return
            seen[key] = score
            r = by_id.get(sid, {})
            evs = EVENTS.get(r.get("type"), EVENTS["ARTW"])
            lg["seq"] += 1
            e = {
                "id": lg["seq"], "t": round(t), "approx": approx,
                "scoresid": sid, "name": r.get("name") or extra.get("name", ""),
                "gym": r.get("gym") or extra.get("gym", ""),
                "level": r.get("level"), "session": r.get("session"), "div": r.get("div"),
                "event": evs[ev_i] if 0 <= ev_i < len(evs) else str(ev_i + 1),
                "score": score, "place": place or None,
                "aa": extra.get("aa", r.get("aa")), "aaPlace": extra.get("aaPlace", r.get("aaPlace")),
                "corrected": old is not None,
            }
            added.append(e)

        # 1) Live feed: exact posting times. If a score was corrected, the feed
        #    can hold both versions, so keep only the newest per gymnast+event.
        newest = {}
        for x in live.get("recent") or []:
            try:
                k = (x["scoresid"], int(x["event"]) - 1)
            except (TypeError, ValueError):
                continue
            if k not in newest or x["secondsAgo"] < newest[k]["secondsAgo"]:
                newest[k] = x
        for (sid, ev_i), x in sorted(newest.items(), key=lambda kv: -kv[1]["secondsAgo"]):
            add(sid, ev_i, x["score"], x["place"], now - x["secondsAgo"], False, x)

        # 2) Full results: catch anything the live feed missed.
        if scores is not None:
            for r in scores:
                for i, s in enumerate(r["scores"]):
                    if s is None:
                        continue
                    if not lg["baselined"]:
                        seen.setdefault("%d:%d" % (r["scoresid"], i), s)  # already posted before we started
                    else:
                        add(r["scoresid"], i, s, r["places"][i], now, True, {})
            lg["baselined"] = True

        if added:
            added.sort(key=lambda e: e["t"])
            lg["entries"].extend(added)
            lg["entries"].sort(key=lambda e: (e["t"], e["id"]))
            del lg["entries"][:-LOG_MAX]
            _save_log(meetid, lg)


def get_log(meetid, since):
    try:
        poll(meetid)
    except Exception as e:  # still return what we have
        print("poll for log failed: %s" % e, file=sys.stderr)
    live = (_cache.get(("live", meetid)) or (0, {}))[1]
    with _log_lock:
        lg = _get_log(meetid)
        entries = [e for e in lg["entries"] if e["id"] > since]
        latest = lg["seq"]
    return {"entries": entries, "latest": latest, "serverTime": time.time(), "done": meet_done(meetid),
            "status": live.get("status"), "progress": live.get("progress") or {}}


def watcher():
    """Keep logging the configured meets even when nobody has the page open
    (while the server is awake)."""
    while True:
        for mid in MEETS:
            if meet_done(mid):  # meet is over: stop checking MSO in the background
                continue
            try:
                poll(mid)
            except Exception as e:
                print("watcher poll failed for %s: %s" % (mid, e), file=sys.stderr)
        live = any(not meet_done(m) and re.search(r"prog|live|session", ((_cache.get(("live", m)) or (0, {}))[1].get("status") or ""), re.I)
                   for m in MEETS)
        time.sleep(LIVE_TTL if live else 120)


# ---------- HTTP ----------

class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            if path in ("/", "/index.html"):
                with open(os.path.join(HERE, "index.html"), "rb") as f:
                    return self.send(200, f.read(), "text/html")
            if path == "/healthz":
                return self.send(200, json.dumps({"ok": True}))
            if path == "/api/config":
                star = []
                for gid in ATHLETES:  # athletes with a page are starred by default
                    try:
                        star.append(cached(("athlete", gid), ATHLETE_TTL, lambda: get_athlete(gid))["name"])
                    except Exception:
                        pass
                return self.send(200, json.dumps({"meets": MEETS, "athletes": ATHLETES,
                                                  "defaultLevel": DEFAULT_LEVEL, "star": star, "team": TEAM}))
            m = re.fullmatch(r"/api/athlete/(\d+)", path)
            if m:
                gid = int(m.group(1))
                if gid not in ATHLETES:
                    return self.send(404, json.dumps({"error": "No page set up for this athlete"}))
                return self.send(200, json.dumps(cached(("athlete", gid), ATHLETE_TTL, lambda: get_athlete(gid))))
            if path == "/api/meets":
                if MEETS:
                    return self.send(200, json.dumps([]))
                return self.send(200, json.dumps(cached("meets", HOME_TTL, get_meets)))
            m = re.fullmatch(r"/api/meet/(\d+)(/poll|/log)?", path)
            if m:
                mid = int(m.group(1))
                if MEETS and mid not in MEETS:
                    return self.send(404, json.dumps({"error": "This tracker is set up for meet %s only" % MEETS[0]}))
                if m.group(2) == "/log":
                    qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                    try:
                        since = int((qs.get("since") or ["0"])[0])
                    except ValueError:
                        since = 0
                    return self.send(200, json.dumps(get_log(mid, since)))
                if m.group(2):
                    return self.send(200, json.dumps(poll(mid)))
                return self.send(200, json.dumps(cached(("info", mid), INFO_TTL, lambda: get_info(mid))))
            return self.send(404, json.dumps({"error": "not found"}))
        except Exception as e:
            print("error on %s: %r" % (path, e), file=sys.stderr)
            return self.send(502, json.dumps({"error": "MSO request failed: %s" % e}))


if __name__ == "__main__":
    print("Gym score tracker on http://localhost:%d" % PORT)
    if MEETS and os.environ.get("NO_WATCHER") != "1":
        threading.Thread(target=watcher, daemon=True).start()
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()
