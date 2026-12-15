#!/usr/bin/env python3
"""Generates apps/api/app/data/festivals_lunisolar.json: the festivals that follow the Hindu lunisolar calendar (panchang), 1950 to 2099.

Method (all astronomy comes from PyEphem; no date is typed in by hand):
  * New moons start the lunar months (amanta). A month is named after the zodiac sign the Sun ENTERS during it (sidereal, Lahiri ayanamsa).
    A month in which the Sun changes no sign is an adhika (extra) month and is skipped: festivals fall in the regular month.
  * tithi = floor((Moon longitude - Sun longitude) / 12 degrees) + 1, so 1 to 15 is Shukla (bright) and 16 to 30 is Krishna (dark) paksha.
  * Each festival is placed on the day its tithi prevails at the customary time (sunrise, midday, afternoon, sunset, evening or midnight)
    for New Delhi, with the usual fallbacks (udaya tithi, skipped tithi, merged kshaya month). Holika Dahan avoids Bhadra.
    Different cities and traditions can differ by a day, so every date from this file is shown as ESTIMATED.
Run:  pip install ephem && python scripts/generate_festivals.py"""
import bisect, datetime as dt, json, math, pathlib, sys
import ephem

Y0, Y1 = 1950, 2099
IST = dt.timedelta(hours=5, minutes=30)
OUT = pathlib.Path(__file__).resolve().parents[1] / "apps/api/app/data/festivals_lunisolar.json"
obs = ephem.Observer(); obs.lat, obs.lon, obs.elevation = "28.6139", "77.2090", 0  # New Delhi
SUN, MOON = ephem.Sun(), ephem.Moon()
MONTH_OF_SIGN = ["Chaitra", "Vaishakha", "Jyeshtha", "Ashadha", "Shravana", "Bhadrapada", "Ashvin", "Kartika", "Margashirsha", "Pausha", "Magha", "Phalguna"]
SAMPLES = ["sunrise", "madhyahna", "aparahna", "sunset", "pradosh", "nishita"]


def ayan(d): return 23.8528 + 0.013969 * (2000 + (float(d) - 36525.0) / 365.2425 - 2000)  # Lahiri, close enough to place a Sun sign


def lons(d):
    SUN.compute(d); MOON.compute(d)
    return math.degrees(ephem.Ecliptic(SUN, epoch=d).lon) % 360, math.degrees(ephem.Ecliptic(MOON, epoch=d).lon) % 360


def tithi(d):
    s, m = lons(d)
    return int(((m - s) % 360) / 12) + 1


NM, SIGNS = [], []
d = ephem.previous_new_moon("1949/10/01")
while d < ephem.Date("2100/06/01"):
    NM.append(float(d)); SIGNS.append(int(((lons(d)[0] - ayan(d)) % 360) / 30))
    d = ephem.next_new_moon(ephem.Date(float(d) + 1))
MONTHS = [(MONTH_OF_SIGN[SIGNS[i + 1]], SIGNS[i] == SIGNS[i + 1]) for i in range(len(NM) - 1)]  # (name, adhika)


def month_at(t): return MONTHS[bisect.bisect_right(NM, float(t)) - 1]


_cache = {}


def sun_times(day):
    if day not in _cache:
        mid = ephem.Date(dt.datetime(day.year, day.month, day.day) - IST)
        obs.date = mid; sr = obs.next_rising(SUN)
        obs.date = mid; ss = obs.next_setting(SUN)
        _cache[day] = (float(sr), float(ss))
    return _cache[day]


def kaal(day, which):
    sr, ss = sun_times(day)
    nsr = sun_times(day + dt.timedelta(days=1))[0]
    return {"sunrise": sr, "madhyahna": sr + 0.5 * (ss - sr), "aparahna": sr + 0.7 * (ss - sr), "sunset": ss, "pradosh": ss + 0.05, "nishita": ss + 0.5 * (nsr - ss)}[which]


def daterange(a, b):
    while a <= b:
        yield a
        a += dt.timedelta(days=1)


def find(a, b, month, tno, when):
    """The day in [a, b] on which tithi `tno` of the regular (not adhika) month `month` is observed.
    1) the day it prevails at the festival's own time of day; 2) otherwise at sunrise (udaya tithi); 3) otherwise the day a skipped tithi fell on;
    4) otherwise any day it is present at a sampled time; 5) a kshaya (dropped) month merges two names, so accept the following name too."""
    days = list(daterange(a, b))
    hit = lambda x, w: month_at(kaal(x, w)) == (month, False) and tithi(kaal(x, w)) == tno
    for stage in ([when], ["sunrise"]):
        hits = [x for x in days if any(hit(x, w) for w in stage)]
        if hits:
            return hits[0]
    for x in days:
        t1, t2 = tithi(kaal(x, "sunrise")), tithi(kaal(x + dt.timedelta(days=1), "sunrise"))
        if t1 == (tno - 2) % 30 + 1 and t2 == tno % 30 + 1 and month_at(kaal(x, "sunrise"))[0] == month:
            return x
    hits = [x for x in days if any(hit(x, w) for w in SAMPLES)]
    if hits:
        return hits[0]
    merged = {month, MONTH_OF_SIGN[(MONTH_OF_SIGN.index(month) + 1) % 12]}
    relaxed = lambda x, w: month_at(kaal(x, w))[0] in merged and not month_at(kaal(x, w))[1] and tithi(kaal(x, w)) == tno
    for stage in ([when], ["sunrise"], SAMPLES):
        hits = [x for x in days if any(relaxed(x, w) for w in stage)]
        if hits:
            return hits[0]
    raise LookupError(f"{month} tithi {tno} between {a} and {b}")


def karana(t):
    s_, m_ = lons(t)
    return int(((m_ - s_) % 360) / 6)  # 0..59 half-tithis. 28 is Vishti (Bhadra), the first half of Purnima


def bhadra_end(t):
    for step in range(1, 145):  # 10-minute steps for a day
        if karana(float(t) + step / 144.0) != 28:
            return float(t) + step / 144.0
    return float(t) + 1


def holika_dahan_day(a, b):
    """Purnima at pradosh (early evening). Holika Dahan is not done in Bhadra: if Bhadra covers that evening and does not end before midnight
    while Purnima still lasts, the rite moves to the next evening."""
    d1 = find(a, b, "Phalguna", 15, "pradosh"); t = kaal(d1, "pradosh")
    if karana(t) == 28:
        end = bhadra_end(t)
        if not (end < kaal(d1, "nishita") and tithi(end) == 15):
            d1 = d1 + dt.timedelta(days=1)
    return d1


def ingress(a, b, target, shift=True):
    """The IST date the Sun enters sidereal longitude `target` (0 = Mesha, 270 = Makara). With shift, after sunset counts as the next day."""
    lo = ephem.Date(dt.datetime(a.year, a.month, a.day) - IST); hi = ephem.Date(dt.datetime(b.year, b.month, b.day) - IST)
    sid = lambda t: (lons(t)[0] - ayan(t)) % 360
    for _ in range(60):
        mid = (float(lo) + float(hi)) / 2
        if (sid(mid) - target + 180) % 360 - 180 < 0:
            lo = mid
        else:
            hi = mid
    t = ephem.Date(hi); day = (t.datetime() + IST).date()
    return day if (not shift or float(t) < sun_times(day)[1]) else day + dt.timedelta(days=1)


def onam(year):
    """Thiruvonam: the Moon in the Shravana star (280 to 293.33 degrees, sidereal) while the Sun is in Simha (Chingam). The star at sunrise decides;
    if the Moon crossed it between two sunrises, the first later sampled time of day that sees it decides. The star can occur twice in Chingam:
    the LATER one is Onam, because Atham (nine days before) must also fall in Chingam."""
    for when in SAMPLES[:4]:
        hits = []
        for x in daterange(dt.date(year, 8, 10), dt.date(year, 9, 25)):
            t = ephem.Date(kaal(x, when)); s_, m_ = lons(t)
            if int(((s_ - ayan(t)) % 360) / 30) == 4 and 280 <= (m_ - ayan(t)) % 360 < 293.3333:
                hits.append(x)
        if hits:
            return hits[-1]
    raise LookupError(f"Onam {year}")


def D(y, m, d): return dt.date(y, m, d)


out, fails = [], []


def add(i, day, end=None):
    out.append({"id": i, "date": day.isoformat(), **({"end_date": end.isoformat()} if end else {})})


def put(label, fn):
    try:
        fn()
    except LookupError as e:
        fails.append(f"{label}: {e}")


for y in range(Y0, Y1 + 1):
    def holi():
        h = holika_dahan_day(D(y, 2, 10), D(y, 3, 31)); add("holi", h + dt.timedelta(days=1)); add("holika-dahan", h)
    def samv():
        sam = find(D(y, 8, 10), D(y, 10, 10), "Bhadrapada", 5, "sunrise"); add("samvatsari", sam); add("paryushan", sam - dt.timedelta(days=7), sam)
    def navratri():
        nav = find(D(y, 9, 10), D(y, 11, 10), "Ashvin", 1, "sunrise"); dus = find(D(y, 9, 10), D(y, 11, 10), "Ashvin", 10, "aparahna")
        add("navratri", nav, dus - dt.timedelta(days=1)); add("dussehra", dus)
        add("durga-puja", find(D(y, 9, 10), D(y, 11, 10), "Ashvin", 6, "sunrise"), dus)
    put(f"holi {y}", holi)
    put(f"maha-shivaratri {y}", lambda: add("maha-shivaratri", find(D(y, 1, 20), D(y, 3, 25), "Magha", 29, "nishita")))
    put(f"ram-navami {y}", lambda: add("ram-navami", find(D(y, 3, 10), D(y, 5, 5), "Chaitra", 9, "madhyahna")))
    put(f"mahavir-jayanti {y}", lambda: add("mahavir-jayanti", find(D(y, 3, 10), D(y, 5, 10), "Chaitra", 13, "sunrise")))
    put(f"buddha-purnima {y}", lambda: add("buddha-purnima", find(D(y, 4, 10), D(y, 6, 10), "Vaishakha", 15, "sunrise")))
    put(f"raksha-bandhan {y}", lambda: add("raksha-bandhan", find(D(y, 7, 10), D(y, 9, 15), "Shravana", 15, "sunrise")))
    put(f"janmashtami {y}", lambda: add("janmashtami", find(D(y, 7, 25), D(y, 9, 30), "Shravana", 23, "sunrise")))
    put(f"ganesh-chaturthi {y}", lambda: add("ganesh-chaturthi", find(D(y, 8, 10), D(y, 10, 10), "Bhadrapada", 4, "madhyahna")))
    put(f"samvatsari {y}", samv)
    put(f"navratri/dussehra/durga-puja {y}", navratri)
    put(f"karwa-chauth {y}", lambda: add("karwa-chauth", find(D(y, 9, 25), D(y, 11, 25), "Ashvin", 19, "sunset")))
    put(f"diwali {y}", lambda: add("diwali", find(D(y, 10, 1), D(y, 11, 30), "Ashvin", 30, "pradosh")))
    put(f"guru-nanak-jayanti {y}", lambda: add("guru-nanak-jayanti", find(D(y, 10, 20), D(y, 12, 15), "Kartika", 15, "sunrise")))
    put(f"guru-gobind-singh-jayanti {y}", lambda: add("guru-gobind-singh-jayanti", find(D(y - 1, 12, 5), D(y, 1, 31), "Pausha", 7, "sunrise")))
    put(f"makar-sankranti {y}", lambda: add("makar-sankranti", ingress(D(y, 1, 8), D(y, 1, 22), 270)))
    put(f"vaisakhi {y}", lambda: add("vaisakhi", ingress(D(y, 4, 8), D(y, 4, 20), 0, shift=False)))
    put(f"onam {y}", lambda: add("onam", onam(y)))
if fails:
    print(f"{len(fails)} festival(s) could not be placed:"); [print("  -", f) for f in fails]; sys.exit(1)
out.sort(key=lambda e: (e["date"], e["id"]))
seen, final = set(), []
for e in out:  # keep every event once, in its own calendar year
    k = (e["id"], e["date"])
    if k not in seen and Y0 <= int(e["date"][:4]) <= Y1:
        seen.add(k); final.append(e)
OUT.write_text(json.dumps({"generated_with": f"PyEphem {ephem.__version__}; New Delhi; Lahiri ayanamsa (approximate); amanta months", "range": [Y0, Y1], "events": final}, separators=(",", ":")), encoding="utf-8")
print(f"wrote {len(final)} events to {OUT}")
