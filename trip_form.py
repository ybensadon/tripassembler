"""Trip-form fields for the chip-first plan card.

Origin is optional. It is sent only for a road trip from home, as the drive
start, with travel mode Drive. Every other style leaves origin empty and the
map starts at the arrival airport or the first stop.
"""
from __future__ import annotations

import re

TRIP_STYLES = ("one_base", "several_stops", "road_trip_home")
STYLE_LABELS = {
    "one_base": "one base: one hotel or rental, with day trips",
    "several_stops": "several stops: move between places during the trip, no home start",
    "road_trip_home": "road trip from home: drive from the start, with stops along the way",
}
PACE_VALUES = ("Relaxed pace", "Balanced pace", "Packed itinerary")
BUDGET_LEVELS = ("cheap", "mid", "comfortable", "splurge")
BUDGET_LEVEL_LABELS = {
    "cheap": "keep it cheap",
    "mid": "mid-range",
    "comfortable": "comfortable",
    "splurge": "splurge",
}
SPEND_VALUES = ("stays", "food", "experiences", "getting_around")
SPEND_LABELS = {
    "stays": "stays",
    "food": "food",
    "experiences": "experiences",
    "getting_around": "getting around",
}
WHEN_CHIPS = (
    ("A weekend", "2 nights"),
    ("3–4 nights", "3–4 nights"),
    ("A week", "7 nights", "About a week"),
    ("2 weeks", "14 nights"),
)
WHO_CHIPS = (
    ("Solo", "Solo"),
    ("2 adults", "Couple"),
    ("With kids", "Family with kids", "Family with kids"),
    ("Friends", "Group of friends", "Group of friends"),
)
PACE_CHIPS = (
    ("Relaxed", "Relaxed pace"),
    ("Balanced", "Balanced pace"),
    ("Packed", "Packed itinerary"),
)
INTEREST_CHIPS = (
    ("Food", "Food"),
    ("Nature", "Nature"),
    ("Museums", "Museums"),
    ("Nightlife", "Nightlife"),
)
MUST_CHIPS = (
    ("Walkable", "Walkable"),
    ("No car", "No car"),
    ("Private pool", "Private pool"),
    ("Quiet", "Quiet"),
    ("Near beach", "Near beach"),
    ("Pet-friendly", "Pet-friendly"),
)
BUDGET_CHIPS = (
    ("Cheap", "cheap", "Keep it cheap"),
    ("Mid-range", "mid"),
    ("Comfortable", "comfortable"),
    ("Splurge", "splurge"),
)
SPEND_CHIPS = (
    ("Stays", "stays"),
    ("Food", "food"),
    ("Experiences", "experiences"),
    ("Getting around", "getting_around"),
)
# A real list of ISO 4217 codes travelers actually pay in. Not a price.
CURRENCIES = (
    "USD", "EUR", "GBP", "CAD", "AUD", "NZD", "CHF", "JPY", "CNY", "HKD", "SGD",
    "KRW", "INR", "THB", "MYR", "IDR", "PHP", "VND", "AED", "SAR", "ILS", "TRY",
    "ZAR", "SEK", "NOK", "DKK", "PLN", "CZK", "HUF", "RON", "MXN", "BRL", "ARS",
    "CLP", "COP", "PEN",
)
_AMOUNT_RE = re.compile(r"^\d+(?:\.\d{1,2})?$")
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")

DRIVE_START_ERROR = "Add where the drive starts so the map can begin there."
CURRENCY_ERROR = "Choose a currency."
AMOUNT_ERROR = "Enter the amount in numbers."
EMPTY_SUMMARY = ""


def _clean(value, limit=240):
    return " ".join(str(value or "").split())[:limit].strip()


def normalize_trip_style(value):
    key = _clean(value, 40).lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "one_base": "one_base",
        "onebase": "one_base",
        "base": "one_base",
        "stay": "one_base",
        "several_stops": "several_stops",
        "several": "several_stops",
        "stops": "several_stops",
        "multi": "several_stops",
        "road_trip_home": "road_trip_home",
        "road_trip": "road_trip_home",
        "roadtrip": "road_trip_home",
        "drive": "road_trip_home",
    }
    return aliases.get(key, "")


def normalize_pace(value):
    text = _clean(value, 40).lower()
    if text in {"relaxed", "relaxed pace"}:
        return "Relaxed pace"
    if text in {"balanced", "balanced pace"}:
        return "Balanced pace"
    if text in {"packed", "packed pace", "packed itinerary"}:
        return "Packed itinerary"
    return ""


def normalize_budget_level(value):
    key = _clean(value, 40).lower().replace("-", " ").replace("_", " ")
    aliases = {
        "cheap": "cheap",
        "keep it cheap": "cheap",
        "mid": "mid",
        "mid range": "mid",
        "midrange": "mid",
        "comfortable": "comfortable",
        "splurge": "splurge",
    }
    return aliases.get(key, "")


def normalize_spend(value):
    found = []
    for part in re.split(r"\s*[,;/]\s*", str(value or "")):
        key = _clean(part, 40).lower().replace("-", "_").replace(" ", "_")
        if key in {"gettingaround", "transport", "getting_around"}:
            key = "getting_around"
        if key in SPEND_VALUES and key not in found:
            found.append(key)
    return found


def normalize_currency(value):
    code = _clean(value, 8).upper()
    return code if code in CURRENCIES else ""


def normalize_amount(value):
    """'' when empty, the digits when it is a number, None when it is not."""
    text = _clean(value, 20).replace(",", "").replace(" ", "")
    if not text:
        return ""
    if _AMOUNT_RE.fullmatch(text):
        return text
    return None


def is_road_trip(fields):
    fields = fields or {}
    if normalize_trip_style(fields.get("trip_style")) == "road_trip_home":
        return True
    mode = _clean(fields.get("travel_mode"), 20).lower()
    # An old draft or a /between link that asked to drive is a road trip.
    return mode == "drive"


def apply_style_mode(fields):
    """Set trip_style and travel_mode from the new chips or an old drive link.

    A drive with a start becomes road_trip_home. Any other style sends no
    origin requirement and keeps Fly only when an old link asked to fly.
    """
    out = dict(fields or {})
    style = normalize_trip_style(out.get("trip_style"))
    mode = _clean(out.get("travel_mode"), 20).lower()
    if mode in {"flying", "flight", "flights"}:
        mode = "fly"
    elif mode in {"driving", "car"}:
        mode = "drive"
    elif mode not in {"fly", "drive", "either"}:
        mode = ""
    if style == "road_trip_home" or (not style and mode == "drive"):
        out["trip_style"] = "road_trip_home"
        out["travel_mode"] = "drive"
    elif style:
        out["trip_style"] = style
        out["travel_mode"] = mode or "either"
    else:
        out["trip_style"] = ""
        out["travel_mode"] = mode or "either"
    return out


def origin_required(fields):
    return is_road_trip(fields)


def iso_dates(text):
    """Real YYYY-MM-DD dates in a notes field, in the order they were written."""
    return _ISO_DATE_RE.findall(str(text or ""))


def _who_label(who):
    key = _clean(who, 80).lower()
    return {
        "solo": "solo",
        "couple": "2 adults",
        "family with kids": "a family with kids",
        "group of friends": "a group of friends",
    }.get(key, _clean(who, 80))


def _when_label(when):
    text = _clean(when, 80)
    for option in WHEN_CHIPS:
        value = option[1]
        summary = option[2] if len(option) > 2 else option[0]
        if text.lower() == value.lower():
            return summary
    return text


def _pace_label(pace):
    key = normalize_pace(pace).lower()
    return {
        "relaxed pace": "at a relaxed pace",
        "balanced pace": "at a balanced pace",
        "packed itinerary": "at a packed pace",
    }.get(key, "")


def format_amount(amount):
    """Group digits the way en-US Intl.NumberFormat does, so 2500 is 2,500."""
    text = str(amount or "")
    if "." in text:
        whole, frac = text.split(".", 1)
        grouped = f"{int(whole):,}"
        return f"{grouped}.{frac}" if frac else grouped
    return f"{int(text):,}"


def _interest_phrase(interests, must):
    items = []
    for raw in (interests, must):
        for part in re.split(r"\s*,\s*", str(raw or "")):
            bit = _clean(part, 60)
            if bit and bit.lower() not in {item.lower() for item in items}:
                items.append(bit[0].lower() + bit[1:] if bit[:1].isupper() and bit[1:2].islower() else bit)
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + f", and {items[-1]}"


def summary_sentence(fields):
    """One sentence built only from the answers. No extra facts."""
    fields = fields or {}
    where = _clean(fields.get("where"), 180)
    origin = _clean(fields.get("origin"), 120)
    style = normalize_trip_style(fields.get("trip_style"))
    if not style and _clean(fields.get("travel_mode"), 20).lower() == "drive" and (origin or where):
        style = "road_trip_home"
    if not where and not origin and not _clean(fields.get("when")) and not _clean(fields.get("who")):
        if not any(_clean(fields.get(key)) for key in ("pace", "interests", "must", "budget_level", "spend_more", "budget_total")):
            return EMPTY_SUMMARY
    if style == "road_trip_home" and where and origin:
        return f"A road trip from {origin} to {where}, with stops along the way."
    if style == "road_trip_home" and where:
        return f"A road trip to {where}, with stops along the way."

    length = _when_label(fields.get("when"))
    who = _who_label(fields.get("who"))
    if length and where:
        sentence = f"{length} in {where}"
    elif where:
        sentence = f"A trip to {where}"
    elif length:
        sentence = length
    else:
        sentence = ""
    if who:
        sentence = f"{sentence} for {who}" if sentence else who.capitalize()
    bits = []
    if sentence:
        bits.append(sentence)
    if style == "one_base":
        bits.append("from one base")
    elif style == "several_stops":
        bits.append("moving between several stops")
    elif style == "road_trip_home" and origin:
        bits.append(f"as a road trip from {origin}")
    pace = _pace_label(fields.get("pace"))
    if pace:
        bits.append(pace)
    interests = _interest_phrase(fields.get("interests"), fields.get("must"))
    if interests:
        bits.append(f"with {interests}")
    level = BUDGET_LEVEL_LABELS.get(normalize_budget_level(fields.get("budget_level")), "")
    if level:
        bits.append(f"on a {level} budget")
    spend = [SPEND_LABELS[key] for key in normalize_spend(fields.get("spend_more"))]
    if spend:
        phrase = spend[0] if len(spend) == 1 else (
            f"{spend[0]} and {spend[1]}" if len(spend) == 2 else ", ".join(spend[:-1]) + f", and {spend[-1]}"
        )
        bits.append(f"spending more on {phrase}")
    amount = normalize_amount(fields.get("budget_total"))
    currency = normalize_currency(fields.get("budget_currency"))
    if amount and currency:
        bits.append(f"with a total budget of {format_amount(amount)} {currency}")
    if not bits:
        return EMPTY_SUMMARY
    text = bits[0]
    if len(bits) > 1:
        text = bits[0] + ", " + ", ".join(bits[1:])
    if not text.endswith("."):
        text += "."
    return text


def prompt_lines(fields):
    """Extra planner lines for style, pace, and budget. No flight priority."""
    fields = apply_style_mode(fields or {})
    lines = []
    style = fields.get("trip_style") or ""
    if style:
        lines.append(("Trip style", STYLE_LABELS.get(style, style)))
    else:
        lines.append((
            "Trip style",
            "not specified, choose from the destination, length, pace and places listed",
        ))
    level = normalize_budget_level(fields.get("budget_level"))
    if level:
        lines.append(("Budget level", BUDGET_LEVEL_LABELS[level]))
    spend = [SPEND_LABELS[key] for key in normalize_spend(fields.get("spend_more"))]
    if spend:
        lines.append(("Spend more on", ", ".join(spend)))
    amount = normalize_amount(fields.get("budget_total"))
    currency = normalize_currency(fields.get("budget_currency"))
    if amount and currency:
        lines.append(("Set budget", f"{amount} {currency} for the whole trip"))
    return lines


def budget_problems(fields):
    """Field-level messages for the optional set-budget pair. Empty when fine."""
    amount = normalize_amount((fields or {}).get("budget_total"))
    currency = normalize_currency((fields or {}).get("budget_currency"))
    raw_currency = _clean((fields or {}).get("budget_currency"), 12)
    problems = {}
    if amount is None:
        problems["budget_total"] = AMOUNT_ERROR
    if amount and not currency:
        problems["budget_currency"] = CURRENCY_ERROR
    elif raw_currency and not currency:
        problems["budget_currency"] = CURRENCY_ERROR
    return problems
