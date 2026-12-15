"""Festival and occasion dates for the calendar, 1950 to 2099 (fixed, Easter-based and Islamic days also from 1900).

How each kind is produced, and how far it can be trusted:
  * fixed        National and international days on a fixed date, plus Christmas. CONFIRMED.
  * easter       Palm Sunday, Ash Wednesday, Good Friday, Easter: the standard Gregorian computus. CONFIRMED.
  * islamic      The tabular Islamic (civil) calendar, the same rule the calendar page's small Hijri numbers use. ESTIMATED: the real date follows
                 moon sighting, can be one or two days later, and differs by country.
  * lunisolar    Hindu, Sikh, Jain and Buddhist festivals computed from real sun and moon positions for New Delhi (scripts/generate_festivals.py,
                 stored in data/festivals_lunisolar.json). ESTIMATED: regions and traditions can differ by a day.
Nothing is ever shown as confirmed unless it is a fixed or computus date."""
import datetime as dt
import json
import math
import pathlib
from functools import lru_cache

FIRST_YEAR, LAST_YEAR = 1900, 2099
_RAW = json.loads((pathlib.Path(__file__).resolve().parents[1] / "data" / "festivals_lunisolar.json").read_text(encoding="utf-8"))
LUNI_RANGE = tuple(_RAW["range"])

CATEGORIES = [
    {"id": "islamic", "label": "Islamic"}, {"id": "hindu", "label": "Hindu"}, {"id": "christian", "label": "Christian"}, {"id": "sikh", "label": "Sikh"},
    {"id": "buddhist", "label": "Buddhist"}, {"id": "jain", "label": "Jain"}, {"id": "national", "label": "Indian national and cultural"}, {"id": "international", "label": "International"},
]
NOT_INCLUDED = [
    {"name": "Losar", "reason": "The Tibetan New Year follows the Tibetan lunar calendar, whose month rules differ between traditions, so no single date can be computed honestly."},
    {"name": "Vesak", "reason": "Vesak is kept on different full moons in different countries (in some years a month earlier than Buddha Purnima), so it is not included."},
]

# id, name, month, day, category, religion, region, since, description
FIXED = [
    ("republic-day", "Republic Day", 1, 26, "national", "National", "India", 1950, "Marks the day the Constitution of India came into effect in 1950."),
    ("independence-day", "Independence Day", 8, 15, "national", "National", "India", 1947, "Celebrates India's independence from British rule in 1947."),
    ("gandhi-jayanti", "Gandhi Jayanti", 10, 2, "national", "National", "India", 1948, "Birth anniversary of Mahatma Gandhi. Also the International Day of Non-Violence."),
    ("ambedkar-jayanti", "Dr. B. R. Ambedkar Jayanti", 4, 14, "national", "National", "India", 1928, "Birth anniversary of Dr. B. R. Ambedkar, the chief architect of the Constitution."),
    ("constitution-day", "Constitution Day", 11, 26, "national", "National", "India", 2015, "Samvidhan Divas. Marks the adoption of the Constitution in 1949."),
    ("childrens-day-india", "Children's Day", 11, 14, "national", "National", "India", 1957, "Birth anniversary of Jawaharlal Nehru, observed as Children's Day in India."),
    ("teachers-day", "Teachers' Day", 9, 5, "national", "National", "India", 1962, "Birth anniversary of Dr. Sarvepalli Radhakrishnan, honouring teachers."),
    ("national-youth-day", "National Youth Day", 1, 12, "national", "National", "India", 1985, "Birth anniversary of Swami Vivekananda."),
    ("national-science-day", "National Science Day", 2, 28, "national", "National", "India", 1987, "Commemorates the discovery of the Raman effect."),
    ("national-education-day", "National Education Day", 11, 11, "national", "National", "India", 2008, "Birth anniversary of Maulana Abul Kalam Azad."),
    ("army-day", "Army Day", 1, 15, "national", "National", "India", 1949, "Honours the Indian Army."),
    ("kargil-vijay-diwas", "Kargil Vijay Diwas", 7, 26, "national", "National", "India", 1999, "Commemorates India's victory in the 1999 Kargil conflict."),
    ("national-sports-day", "National Sports Day", 8, 29, "national", "National", "India", 2012, "Birth anniversary of hockey player Major Dhyan Chand."),
    ("womens-day", "International Women's Day", 3, 8, "international", "International", "Global", 1975, "Celebrates women's achievements and calls for equality."),
    ("world-health-day", "World Health Day", 4, 7, "international", "International", "Global", 1950, "Organised by the World Health Organization."),
    ("earth-day", "Earth Day", 4, 22, "international", "International", "Global", 1970, "Supports environmental protection."),
    ("labour-day", "Labour Day", 5, 1, "international", "International", "Global", 1900, "International Workers' Day."),
    ("childrens-day-international", "International Children's Day", 6, 1, "international", "International", "Global", 1950, "Observed in many countries to promote children's welfare."),
    ("world-environment-day", "World Environment Day", 6, 5, "international", "International", "Global", 1974, "The United Nations day for environmental action."),
    ("yoga-day", "International Yoga Day", 6, 21, "international", "International", "Global", 2015, "Declared by the United Nations in 2014."),
    ("world-teachers-day", "World Teachers' Day", 10, 5, "international", "International", "Global", 1994, "Honours teachers worldwide."),
    ("world-food-day", "World Food Day", 10, 16, "international", "International", "Global", 1981, "Raises awareness of hunger and food security."),
    ("all-saints-day", "All Saints' Day", 11, 1, "christian", "Christian", "Global", 1900, "Honours all saints."),
    ("christmas", "Christmas", 12, 25, "christian", "Christian", "Global", 1900, "Celebrates the birth of Jesus Christ."),
]
LUNI = {  # id: (name, category, religion, region, description)
    "makar-sankranti": ("Makar Sankranti", "hindu", "Hindu", "India", "The Sun enters Makara (Capricorn). A harvest festival with many regional names."),
    "pongal": ("Pongal", "hindu", "Hindu", "Tamil Nadu", "The Tamil harvest festival (Thai Pongal), kept on the day of Makar Sankranti."),
    "maha-shivaratri": ("Maha Shivaratri", "hindu", "Hindu", "India", "The great night of Lord Shiva, on the dark fortnight's fourteenth night in Magha."),
    "holika-dahan": ("Holika Dahan", "hindu", "Hindu", "India", "The bonfire on the eve of Holi, on Phalguna Purnima."),
    "holi": ("Holi", "hindu", "Hindu", "India", "The festival of colours, the day after Holika Dahan."),
    "ram-navami": ("Ram Navami", "hindu", "Hindu", "India", "The birth of Lord Rama, on the ninth day of the bright fortnight in Chaitra."),
    "raksha-bandhan": ("Raksha Bandhan", "hindu", "Hindu", "India", "Celebrates the bond between brothers and sisters, on Shravana Purnima."),
    "janmashtami": ("Janmashtami", "hindu", "Hindu", "India", "The birth of Lord Krishna, on the eighth day of the dark fortnight."),
    "ganesh-chaturthi": ("Ganesh Chaturthi", "hindu", "Hindu", "India", "The birth of Lord Ganesha, on the fourth day of the bright fortnight in Bhadrapada."),
    "navratri": ("Navratri (Sharad)", "hindu", "Hindu", "India", "Nine nights of worship of Goddess Durga, from the first day of the bright fortnight in Ashvin."),
    "durga-puja": ("Durga Puja", "hindu", "Hindu", "West Bengal and eastern India", "The main days of Durga worship, from Shashthi to Vijayadashami."),
    "dussehra": ("Dussehra (Vijayadashami)", "hindu", "Hindu", "India", "The victory of good over evil, on the tenth day of the bright fortnight in Ashvin."),
    "karwa-chauth": ("Karwa Chauth", "hindu", "Hindu", "North India", "A fast observed by married women, on the fourth day of the dark fortnight."),
    "diwali": ("Diwali", "hindu", "Hindu", "India", "The festival of lights. Lakshmi Puja is on the new moon night (Amavasya)."),
    "onam": ("Onam (Thiruvonam)", "hindu", "Hindu", "Kerala", "The main day of Kerala's harvest festival, when the Moon is in the Thiruvonam star in Chingam."),
    "bandi-chhor-divas": ("Bandi Chhor Divas", "sikh", "Sikh", "Punjab and worldwide", "Marks the release of Guru Hargobind Ji, kept on the day of Diwali."),
    "guru-nanak-jayanti": ("Guru Nanak Jayanti (Gurpurab)", "sikh", "Sikh", "Punjab and worldwide", "The birth anniversary of Guru Nanak Dev Ji, on Kartika Purnima."),
    "guru-gobind-singh-jayanti": ("Guru Gobind Singh Jayanti", "sikh", "Sikh", "Punjab and worldwide", "The birth anniversary of Guru Gobind Singh Ji (lunar date)."),
    "vaisakhi": ("Vaisakhi", "sikh", "Sikh", "Punjab and worldwide", "The Sun enters Mesha. Marks the founding of the Khalsa in 1699 and the harvest festival."),
    "buddha-purnima": ("Buddha Purnima", "buddhist", "Buddhist", "India and South Asia", "Celebrates the birth, enlightenment and passing of the Buddha, on Vaishakha Purnima."),
    "mahavir-jayanti": ("Mahavir Jayanti", "jain", "Jain", "India", "The birth of Lord Mahavira, on the thirteenth day of the bright fortnight in Chaitra."),
    "paryushan": ("Paryushan", "jain", "Jain", "India", "Eight days of fasting and reflection that end with Samvatsari."),
    "samvatsari": ("Samvatsari", "jain", "Jain", "India", "The last day of Paryushan, the day of forgiveness."),
}
_BY_YEAR: dict[int, list] = {}
for _e in _RAW["events"]:
    _BY_YEAR.setdefault(int(_e["date"][:4]), []).append(_e)


def easter(year: int) -> dt.date:
    """Gregorian Easter (the Meeus/Jones/Butcher computus)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    el = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * el) // 451
    month = (h + el - 7 * m + 114) // 31
    return dt.date(year, month, (h + el - 7 * m + 114) % 31 + 1)


def islamic_to_gregorian(y: int, m: int, d: int) -> dt.date:
    """Tabular Islamic (civil) calendar, epoch Friday 16 July 622 (Julian). Months are 1 to 12."""
    jd = d + math.ceil(29.5 * (m - 1)) + (y - 1) * 354 + (3 + 11 * y) // 30 + 1948439.5 - 1
    jd += 0.5
    z = int(jd)
    a = z if z < 2299161 else z + 1 + int((z - 1867216.25) / 36524.25) - int((z - 1867216.25) / 36524.25) // 4
    b = a + 1524
    c = int((b - 122.1) / 365.25)
    dd = int(365.25 * c)
    e = int((b - dd) / 30.6001)
    day = b - dd - int(30.6001 * e)
    month = e - 1 if e < 14 else e - 13
    return dt.date(c - 4716 if month > 2 else c - 4715, month, day)


_NOTE_I = "The real date follows moon sighting. It can be one or two days later and differs by country (India is often a day after Saudi Arabia)."
_NOTE_L = "Computed from the sun and moon for New Delhi. Regions and traditions can differ by a day. Confirm with your local panchang."
_SRC_L = "Computed from sun and moon positions (New Delhi)"
ISLAMIC = (  # key, name, month, day, end month, end day, description
    ("islamic-new-year", "Islamic New Year", 1, 1, None, None, "The first day of Muharram."),
    ("ashura", "Ashura (Muharram)", 1, 10, None, None, "The tenth day of Muharram."),
    ("mawlid", "Mawlid (Milad-un-Nabi)", 3, 12, None, None, "Marks the birth of the Prophet Muhammad, on 12 Rabi' al-awwal."),
    ("ramadan", "Ramadan", 9, 1, 10, 0, "The month of fasting. The range runs to the eve of Eid al-Fitr."),
    ("laylat-al-qadr", "Laylat al-Qadr", 9, 27, None, None, "The Night of Power, commonly observed on the night of the 27th of Ramadan (it may be any odd night of the last ten)."),
    ("eid-al-fitr", "Eid al-Fitr", 10, 1, None, None, "Marks the end of Ramadan."),
    ("hajj", "Hajj", 12, 8, 12, 13, "The pilgrimage to Mecca, from 8 to 13 Dhu al-Hijjah."),
    ("day-of-arafah", "Day of Arafah", 12, 9, None, None, "The day pilgrims stand at Mount Arafat."),
    ("eid-al-adha", "Eid al-Adha (Bakrid)", 12, 10, None, None, "The festival of sacrifice, on 10 Dhu al-Hijjah."),
)


def _ev(key, name, day, category, religion, region, description, confidence, source, note="", end=None):
    return {"id": f"{key}-{day.year}", "key": key, "name": name, "date": day.isoformat(), "end_date": end.isoformat() if end else None, "category": category, "religion": religion,
            "region": region, "description": description, "confidence": confidence, "source": source, "note": note}


@lru_cache(maxsize=256)
def events_for_year(year: int) -> list[dict]:
    if not FIRST_YEAR <= year <= LAST_YEAR:
        raise ValueError(f"Festival dates are available for {FIRST_YEAR} to {LAST_YEAR}")
    out = []
    for key, name, m, d, cat, rel, region, since, desc in FIXED:
        if year >= since:
            out.append(_ev(key, name, dt.date(year, m, d), cat, rel, region, desc, "confirmed", "Fixed calendar date"))
    e = easter(year)
    for key, name, off, desc in (("palm-sunday", "Palm Sunday", -7, "Begins Holy Week, the Sunday before Easter."), ("ash-wednesday", "Ash Wednesday", -46, "The first day of Lent."),
                                 ("good-friday", "Good Friday", -2, "Commemorates the crucifixion of Jesus."), ("easter", "Easter", 0, "Celebrates the resurrection of Jesus.")):
        out.append(_ev(key, name, e + dt.timedelta(days=off), "christian", "Christian", "Global", desc, "confirmed", "Computed (Gregorian Easter)"))
    base = int((year - 622) * 33 / 32)
    for hy in range(base - 1, base + 3):
        for key, name, mm, dd, endm, endd, desc in ISLAMIC:
            day = islamic_to_gregorian(hy, mm, dd)
            if day.year != year:
                continue
            end = None
            if endm:
                end = islamic_to_gregorian(hy, endm, endd) if endd else islamic_to_gregorian(hy, endm, 1) - dt.timedelta(days=1)
            out.append(_ev(key, name, day, "islamic", "Islamic", "Global (Muslim communities)", desc, "estimated", "Tabular Islamic calendar", _NOTE_I, end))
    for raw in _BY_YEAR.get(year, []):
        info = LUNI.get(raw["id"])
        if not info:
            continue
        day = dt.date.fromisoformat(raw["date"])
        end = dt.date.fromisoformat(raw["end_date"]) if raw.get("end_date") else None
        out.append(_ev(raw["id"], *(info[0], day, info[1], info[2], info[3], info[4]), "estimated", _SRC_L, _NOTE_L, end))
        for alias, parent in (("pongal", "makar-sankranti"), ("bandi-chhor-divas", "diwali")):  # same day as their parent festival
            if raw["id"] == parent:
                n2, c2, r2, g2, d2 = LUNI[alias]
                out.append(_ev(alias, n2, day, c2, r2, g2, d2, "estimated", _SRC_L, _NOTE_L))
    out.sort(key=lambda x: (x["date"], x["name"]))
    return out


def coverage() -> dict:
    return {"years": [FIRST_YEAR, LAST_YEAR], "lunisolar_years": list(LUNI_RANGE),
            "note": f"Fixed days, Easter-based days and Islamic dates cover {FIRST_YEAR} to {LAST_YEAR}. Hindu, Sikh, Jain and Buddhist festival dates cover {LUNI_RANGE[0]} to {LUNI_RANGE[1]}.",
            "legend": {"confirmed": "A fixed or computed calendar date.", "estimated": "Calculated and can differ by a day or two (moon sighting, region or tradition)."}}
