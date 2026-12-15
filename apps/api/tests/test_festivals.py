"""Festival dates. Easter is checked against an independent library for EVERY year, the Islamic conversion against the browser's own calendar data (ICU),
and the astronomy-based dates against official dates the author remembered (a regression check, NOT an authoritative source)."""
import datetime as dt
import json
import pathlib

import pytest
from dateutil.easter import easter as dateutil_easter

from app.services import festivals as f
from tests.conftest import signup

D = dt.date.fromisoformat


def ev(year, key):
    return [e for e in f.events_for_year(year) if e["key"] == key]


# ----------------------------------------------------------------- confirmed kinds
def test_easter_matches_an_independent_library_for_every_year_to_2099():
    assert [y for y in range(1900, 2100) if f.easter(y) != dateutil_easter(y)] == []
    assert [str(f.easter(y)) for y in (2024, 2025, 2026, 2027, 2038, 2099)] == ["2024-03-31", "2025-04-20", "2026-04-05", "2027-03-28", "2038-04-25", "2099-04-12"]


def test_easter_based_days_keep_their_distance_from_easter():
    for y in (1950, 2026, 2099):
        e = f.easter(y)
        assert D(ev(y, "good-friday")[0]["date"]) == e - dt.timedelta(days=2) and D(ev(y, "palm-sunday")[0]["date"]) == e - dt.timedelta(days=7)
        assert D(ev(y, "ash-wednesday")[0]["date"]) == e - dt.timedelta(days=46) and ev(y, "easter")[0]["confidence"] == "confirmed"


def test_fixed_days_fall_on_their_dates_and_only_from_the_year_they_began():
    e26 = {x["key"]: x["date"] for x in f.events_for_year(2026)}
    assert e26["republic-day"] == "2026-01-26" and e26["independence-day"] == "2026-08-15" and e26["christmas"] == "2026-12-25" and e26["gandhi-jayanti"] == "2026-10-02"
    assert e26["yoga-day"] == "2026-06-21" and e26["womens-day"] == "2026-03-08" and e26["labour-day"] == "2026-05-01" and e26["constitution-day"] == "2026-11-26"
    assert "yoga-day" not in {x["key"] for x in f.events_for_year(2010)}
    assert "kargil-vijay-diwas" not in {x["key"] for x in f.events_for_year(1990)} and "kargil-vijay-diwas" in {x["key"] for x in f.events_for_year(2000)}
    assert all(x["confidence"] == "confirmed" for x in f.events_for_year(2030) if x["source"] in ("Fixed calendar date", "Computed (Gregorian Easter)"))


# ----------------------------------------------------------------- Islamic (estimated)
def test_the_islamic_conversion_agrees_with_the_browsers_own_islamic_civil_calendar_for_1900_to_2099():
    """The reference is ICU's islamic-civil calendar (Node here, the browser in the calendar page): the thing that produces the Hijri numbers in the cells.
    (The `convertdate` library was NOT used: it follows the astronomical epoch, a different convention, so every date differs.)"""
    ref = json.loads((pathlib.Path(__file__).parent / "fixtures" / "islamic_civil_icu.json").read_text())
    assert len(ref) > 5000
    bad = {k: (v, str(f.islamic_to_gregorian(*map(int, k.split("-"))))) for k, v in ref.items() if str(f.islamic_to_gregorian(*map(int, k.split("-")))) != v}
    assert bad == {}


def test_islamic_dates_match_the_hijri_numbers_the_calendar_cells_show():
    assert f.islamic_to_gregorian(1448, 6, 1) == dt.date(2026, 11, 12) and f.islamic_to_gregorian(1448, 6, 8) == dt.date(2026, 11, 19)  # what the calendar page showed
    k = {e["key"]: e for e in f.events_for_year(2026) if e["category"] == "islamic"}
    assert k["ramadan"]["date"] == "2026-02-18" and k["ramadan"]["end_date"] == "2026-03-19" and k["eid-al-fitr"]["date"] == "2026-03-20"
    assert k["eid-al-adha"]["date"] == "2026-05-27" and k["day-of-arafah"]["date"] == "2026-05-26" and k["hajj"]["date"] == "2026-05-25" and k["hajj"]["end_date"] == "2026-05-30"
    assert k["laylat-al-qadr"]["date"] == "2026-03-16"  # 1 Ramadan is 18 Feb, so the 27th is 16 Mar


def test_islamic_dates_are_never_shown_as_confirmed_and_say_why():
    for y in (2026, 2050, 2099):
        for e in f.events_for_year(y):
            if e["category"] == "islamic":
                assert e["confidence"] == "estimated" and "moon sighting" in e["note"]


def test_a_gregorian_year_holds_each_islamic_festival_once_or_twice_never_zero():
    for y in range(1950, 2100):
        keys = [e["key"] for e in f.events_for_year(y)]
        for k in ("eid-al-fitr", "eid-al-adha", "islamic-new-year", "ashura", "mawlid", "ramadan"):
            assert 1 <= keys.count(k) <= 2, (y, k, keys.count(k))


# ----------------------------------------------------------------- astronomy-based (estimated)
KNOWN = {"diwali": ["2022-10-24", "2023-11-12", "2024-10-31", "2025-10-20", "2026-11-08"], "holi": ["2022-03-18", "2023-03-08", "2024-03-25", "2025-03-14", "2026-03-04"],
         "dussehra": ["2022-10-05", "2023-10-24", "2024-10-12", "2025-10-02", "2026-10-20"], "ganesh-chaturthi": ["2022-08-31", "2023-09-19", "2024-09-07", "2025-08-27", "2026-09-14"],
         "raksha-bandhan": ["2022-08-11", "2023-08-30", "2024-08-19", "2025-08-09", "2026-08-28"], "janmashtami": ["2022-08-18", "2023-09-07", "2024-08-26", "2025-08-16", "2026-09-04"],
         "maha-shivaratri": ["2022-03-01", "2023-02-18", "2024-03-08", "2025-02-26", "2026-02-15"], "ram-navami": ["2022-04-10", "2023-03-30", "2024-04-17", "2025-04-06", "2026-03-26"],
         "karwa-chauth": ["2022-10-13", "2023-11-01", "2024-10-20", "2025-10-10", "2026-10-29"], "guru-nanak-jayanti": ["2022-11-08", "2023-11-27", "2024-11-15", "2025-11-05", "2026-11-24"],
         "buddha-purnima": ["2022-05-16", "2023-05-05", "2024-05-23", "2025-05-12", "2026-05-01"], "mahavir-jayanti": ["2022-04-14", "2023-04-04", "2024-04-21", "2025-04-10", "2026-03-31"],
         "navratri": ["2022-09-26", "2023-10-15", "2024-10-03", "2025-09-22", "2026-10-11"], "onam": ["2022-09-08", "2023-08-29", "2024-09-15", "2025-09-05"],
         "makar-sankranti": ["2022-01-14", "2023-01-15", "2024-01-15", "2025-01-14", "2026-01-14"], "vaisakhi": ["2022-04-14", "2023-04-14", "2024-04-13", "2025-04-14"]}


def test_computed_festival_dates_stay_within_one_day_of_the_known_official_dates():
    diffs = {(k, w): (D(ev(int(w[:4]), k)[0]["date"]) - D(w)).days for k, ws in KNOWN.items() for w in ws}
    assert {k: v for k, v in diffs.items() if abs(v) > 1} == {}
    exact = sum(1 for v in diffs.values() if v == 0)
    assert exact / len(diffs) >= 0.9, f"only {exact} of {len(diffs)} exact"  # measured earlier: 73 of 78


@pytest.mark.parametrize("key,window", [("diwali", ((10, 12), (11, 15))), ("holi", ((2, 18), (3, 30))), ("dussehra", ((9, 20), (10, 30))), ("ganesh-chaturthi", ((8, 18), (9, 25))),
                                        ("raksha-bandhan", ((7, 20), (9, 5))), ("janmashtami", ((8, 1), (9, 15))), ("maha-shivaratri", ((1, 25), (3, 15))), ("ram-navami", ((3, 20), (4, 25))),
                                        ("karwa-chauth", ((9, 30), (11, 15))), ("guru-nanak-jayanti", ((10, 25), (12, 5))), ("buddha-purnima", ((4, 15), (6, 5))), ("onam", ((8, 15), (9, 20)))])
def test_every_festival_falls_in_its_seasonal_window_in_every_year_from_1950_to_2099(key, window):
    (m1, d1), (m2, d2) = window
    for y in range(1950, 2100):
        got = ev(y, key)
        assert len(got) == 1, (y, key, len(got))
        assert dt.date(y, m1, d1) <= D(got[0]["date"]) <= dt.date(y, m2, d2), (y, key, got[0]["date"])


def test_the_lunisolar_dataset_is_complete_ordered_and_honest():
    raw = json.loads((pathlib.Path(f.__file__).parents[1] / "data" / "festivals_lunisolar.json").read_text())
    assert raw["range"] == [1950, 2099] and len(raw["events"]) > 3000
    assert raw["events"] == sorted(raw["events"], key=lambda e: (e["date"], e["id"]))
    for y in (1950, 2026, 2099):
        for e in f.events_for_year(y):
            if e["source"].startswith("Computed from sun"):
                assert e["confidence"] == "estimated" and "panchang" in e["note"]
                assert e["end_date"] is None or D(e["end_date"]) >= D(e["date"])
    assert ev(2026, "bandi-chhor-divas")[0]["date"] == ev(2026, "diwali")[0]["date"] and ev(2026, "pongal")[0]["date"] == ev(2026, "makar-sankranti")[0]["date"]


def test_every_requested_festival_exists_for_a_modern_year_and_what_is_left_out_is_said_openly():
    names = {e["name"] for e in f.events_for_year(2026)}
    for n in ("Ramadan", "Laylat al-Qadr", "Eid al-Fitr", "Hajj", "Day of Arafah", "Eid al-Adha (Bakrid)", "Islamic New Year", "Ashura (Muharram)", "Mawlid (Milad-un-Nabi)", "Diwali", "Holi",
              "Dussehra (Vijayadashami)", "Navratri (Sharad)", "Durga Puja", "Ganesh Chaturthi", "Janmashtami", "Raksha Bandhan", "Makar Sankranti", "Pongal", "Onam (Thiruvonam)",
              "Maha Shivaratri", "Ram Navami", "Karwa Chauth", "Christmas", "Good Friday", "Easter", "Palm Sunday", "Ash Wednesday", "All Saints' Day", "Guru Nanak Jayanti (Gurpurab)",
              "Vaisakhi", "Bandi Chhor Divas", "Buddha Purnima", "Mahavir Jayanti", "Paryushan", "Samvatsari", "Republic Day", "Independence Day", "Gandhi Jayanti",
              "Dr. B. R. Ambedkar Jayanti", "Constitution Day", "Children's Day", "Teachers' Day", "National Youth Day", "National Science Day", "National Education Day", "Army Day",
              "Kargil Vijay Diwas", "National Sports Day", "International Women's Day", "World Environment Day", "International Yoga Day", "World Health Day", "World Teachers' Day",
              "Earth Day", "World Food Day", "Labour Day", "International Children's Day"):
        assert n in names, n
    assert {n["name"] for n in f.NOT_INCLUDED} == {"Losar", "Vesak"}


def test_guru_gobind_singh_jayanti_appears_in_the_years_its_lunar_date_falls_in():
    years = [y for y in range(1951, 2099) if ev(y, "guru-gobind-singh-jayanti")]
    assert len(years) > 100 and any(len(ev(y, "guru-gobind-singh-jayanti")) == 2 for y in years)  # a lunar date can fall twice in one Gregorian year


def test_years_outside_the_range_are_refused():
    for y in (1899, 2100):
        with pytest.raises(ValueError):
            f.events_for_year(y)


# ----------------------------------------------------------------- the API
def url(ws, year):
    return f"/api/v1/workspaces/{ws}/festivals?year={year}"


def test_the_festival_api_needs_a_login_and_membership_and_validates_the_year(client, owner):
    h, ws = owner
    assert client.get(url(ws, 2026)).status_code == 401
    assert client.get(url(ws, 2026), headers=signup(client, "stranger@example.com")).status_code == 404
    for bad in ("1899", "2100", "abc", ""):
        assert client.get(f"/api/v1/workspaces/{ws}/festivals?year={bad}", headers=h).status_code == 422
    assert client.get(f"/api/v1/workspaces/{ws}/festivals", headers=h).status_code == 422


def test_the_festival_api_returns_dated_labelled_events_with_the_legend_and_what_is_left_out(client, owner):
    h, ws = owner
    j = client.get(url(ws, 2026), headers=h).json()
    assert j["year"] == 2026 and len(j["events"]) >= 55
    diwali = [e for e in j["events"] if e["key"] == "diwali"][0]
    assert diwali["date"] == "2026-11-08" and diwali["confidence"] == "estimated" and diwali["category"] == "hindu" and diwali["note"] and diwali["source"]
    assert {c["id"] for c in j["categories"]} == {"islamic", "hindu", "christian", "sikh", "buddhist", "jain", "national", "international"}
    assert set(j["coverage"]["legend"]) == {"confirmed", "estimated"} and {n["name"] for n in j["not_included"]} == {"Losar", "Vesak"}
    assert {e["category"] for e in j["events"]} <= {c["id"] for c in j["categories"]}
    assert client.get(url(ws, 2099), headers=h).json()["events"] and client.get(url(ws, 1950), headers=h).json()["events"]
