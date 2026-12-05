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
HOST = os.environ.get("HOST", "0.0.0.0" if os.environ.get("RENDER") else "127.0.0.1")

# Politeness knobs
MIN_UPSTREAM_GAP = 2.0     # seconds between any two requests to MSO
LIVE_TTL = 20              # live feed cache
SCORES_MAX_AGE = 120       # refetch full results at least this often while watched
SCORES_MIN_AGE = 20        # ...and never more often than this
HOME_TTL = 300
INFO_TTL = 3600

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


def cached(key, ttl, fn):
    with _cache_lock:
        hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        val = fn()
    except Exception as e:  # serve stale data rather than fail
        if hit:
            print("upstream error, serving stale %s: %s" % (key, e), file=sys.stderr)
            return hit[1]
        raise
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


# Per-meet state for deciding when full results need a refetch
_watch = {}


def poll(meetid):
    live = cached(("live", meetid), LIVE_TTL, lambda: get_live(meetid))
    w = _watch.setdefault(meetid, {"sig": None, "at": 0, "scores": None})
    sig = (live.get("modified"), live["progress"].get("posted"),
           max([x["scoresid"] for x in live["recent"]] or [0]))
    age = time.time() - w["at"]
    if w["scores"] is None or (age >= SCORES_MIN_AGE and (sig != w["sig"] or age >= SCORES_MAX_AGE)):
        try:
            w["scores"] = get_scores(meetid)
            w["at"] = time.time()
            w["sig"] = sig
        except Exception as e:
            if w["scores"] is None:
                raise
            print("scores refetch failed, keeping old: %s" % e, file=sys.stderr)
    return {"live": live, "scores": w["scores"], "scoresFetchedAt": w["at"], "serverTime": time.time()}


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
                return self.send(200, json.dumps({"meets": MEETS}))
            if path == "/api/meets":
                if MEETS:
                    return self.send(200, json.dumps([]))
                return self.send(200, json.dumps(cached("meets", HOME_TTL, get_meets)))
            m = re.fullmatch(r"/api/meet/(\d+)(/poll)?", path)
            if m:
                mid = int(m.group(1))
                if MEETS and mid not in MEETS:
                    return self.send(404, json.dumps({"error": "This tracker is set up for meet %s only" % MEETS[0]}))
                if m.group(2):
                    return self.send(200, json.dumps(poll(mid)))
                return self.send(200, json.dumps(cached(("info", mid), INFO_TTL, lambda: get_info(mid))))
            return self.send(404, json.dumps({"error": "not found"}))
        except Exception as e:
            print("error on %s: %r" % (path, e), file=sys.stderr)
            return self.send(502, json.dumps({"error": "MSO request failed: %s" % e}))


if __name__ == "__main__":
    print("Gym score tracker on http://localhost:%d" % PORT)
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()
