"""Give every queued video of a channel a publish time, following that channel's slot rules.

usage: python publish/schedule.py [--channel KEY] [--start YYYY-MM-DD] [--dry-run]

Rules live in config/channels/<key>.json "schedule": a time zone and a list of {match, times}. The first rule
whose match (a filename pattern) fits the video decides its slot times. Each slot time takes one video per day.
  enludus-apps (default, as before): America/New_York, day<N>-* at 12:00 ET, everything else at 16:00 ET
      (winter: 12:00 ET = 9:00 PT = 02:00 JST next day; 16:00 ET = 06:00 JST next day)
  iceland: Asia/Tokyo, episodes 19:00 JST; shorts (names *_S<n>, e.g. 001_R01_S1) the day after the episode:
      07:30 / 12:15 / 17:30 / 21:30 JST (use --start <that day>)
Slots already used are read from the channel's scheduled_log (publish/scheduled.json for the default channel,
publish/scheduled-iceland.json for iceland), kept in the repo.
Writes privacyStatus "private" + publishAt into each queued .json, so YouTube publishes it on time by itself.
"""
import argparse, datetime as dt, fnmatch, glob, json, os, sys
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "common"))
import channels  # noqa: E402

ap = argparse.ArgumentParser(); ap.add_argument("--channel"); ap.add_argument("--start"); ap.add_argument("--dry-run", action="store_true"); a = ap.parse_args()
cfg = channels.load(a.channel)
Q = channels.rel(cfg["queue"]); LOG = channels.rel(cfg["scheduled_log"])
TZ = ZoneInfo(cfg["schedule"]["timezone"]); RULES = cfg["schedule"]["rules"]
taken = json.load(open(LOG)) if os.path.exists(LOG) else {}
now = dt.datetime.now(TZ)
start = dt.date.fromisoformat(a.start) if a.start else (now + dt.timedelta(hours=2)).date()


def times_for(name):
    for r in RULES:
        if fnmatch.fnmatch(name, r["match"]):
            return [dt.time.fromisoformat(t) for t in r["times"]]
    sys.exit(f"{name}: no schedule rule matches")


def next_slot(name):
    day = start
    while True:
        for tm in times_for(name):
            t = dt.datetime.combine(day, tm, TZ)
            if t > now + dt.timedelta(minutes=30) and t.isoformat() not in taken.values():
                return t
        day += dt.timedelta(days=1)


# series first (by day number), then the rest by name (iceland: by the episode number at the front of the name)
files = sorted(glob.glob(os.path.join(Q, "*.json")))
files.sort(key=lambda f: (0 if os.path.basename(f).startswith("day") else 1,
                          int(''.join(c for c in os.path.basename(f).split('-')[0].split('_')[0] if c.isdigit()) or 0), f))
for f in files:
    name = os.path.basename(f)[:-5]
    if name in taken:
        print(f"{name}: already scheduled {taken[name]}"); continue
    t = next_slot(name)
    taken[name] = t.isoformat()
    meta = json.load(open(f, encoding="utf-8")); meta["privacyStatus"] = "private"
    meta["publishAt"] = t.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    jst = t.astimezone(ZoneInfo("Asia/Tokyo")); et = t.astimezone(ZoneInfo("America/New_York"))
    print(f"{name}: {t:%a %b %d %H:%M} {cfg['schedule']['timezone']}  ({jst:%m/%d %H:%M} JST, {et:%m/%d %H:%M} ET)")
    if not a.dry_run:
        json.dump(meta, open(f, "w", encoding="utf-8"), ensure_ascii=False, indent=2); open(f, "a", encoding="utf-8").write("\n")
if not a.dry_run:
    json.dump(taken, open(LOG, "w"), indent=2)
