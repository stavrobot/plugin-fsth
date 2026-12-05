#!/usr/bin/env -S uv run
# /// script
# dependencies = []
# ///

from __future__ import annotations

import json
import re
import sys
import urllib.parse
import urllib.request
from datetime import date as date_type
from datetime import time as time_type
from datetime import timedelta
from html.parser import HTMLParser
from pathlib import Path

AREAS = {
    "Πολεοδομικό Συγκρότημα Θεσσαλονίκης": "2A7EB1C6",
    "Πανόραμα-Πεύκα": "047CEFEF",
    "Ασβεστοχώρι/Εξοχή-Χορτιάτης-Φίλυρο": "18EB379D",
    "Δήμος Βόλβης": "A2E434BE",
    "Δήμος Δέλτα": "982DE89A",
    "Δήμος Θερμαϊκού": "F54DB154",
    "Δήμος Θέρμης": "B10CD132",
    "Δήμος Λαγκαδά": "578757B5",
    "Δήμος Χαλκηδόνας": "7A1379F0",
    "Δήμος Ωραιοκάστρου": "4544A39F",
}

# Cloudflare in front of the site answers 403 to the user agent urllib sends by
# default, and accepts a browser's.
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

LIST_URL = "https://efimeries.fsth.gr/iframe.aspx"

# Some areas capitalise the "Από" at the start of the hours, so both cases match.
HOURS_PATTERN = re.compile(r"[Αα]πό (\d{2}:\d{2}) έως (\d{2}:\d{2})")
EXTRA_SLOT_PATTERN = re.compile(
    r"Τρίτη, Πέμπτη & Παρασκευή \(εκτός αργιών\),\s*λειτουργούν και (\d{2}:\d{2})-(\d{2}:\d{2})"
)

# Tuesday, Thursday and Friday.
EXTRA_SLOT_WEEKDAYS = {1, 3, 4}

# The map link of every duty section carries the date the site actually rendered
# and a duty type. The extended-hours list, which the site serves for dates it
# knows nothing about, carries the date as well but has an empty duty type, which
# is what tells the two apart. The date picker marks the requested date as selected
# when it is one of the few days it offers.
RENDERED_DATE_PATTERN = re.compile(
    r"viewpharmaciesondutyonmap\.el\.aspx\?[^\"]*?[?&]DutyType=\d+&date=(\d{8})000000&"
)
SELECTED_DATE_PATTERN = re.compile(
    r'<option value="(\d{2}-\d{2}-\d{4})"\s+selected="selected"'
)

PHARMACY_FIELDS = {"area", "name", "address", "phone"}


class ListParser(HTMLParser):
    """Turn the list page into sections, each with its heading and pharmacies."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.sections: list[dict] = []
        self.section: dict | None = None
        self.div_depth = 0
        self.tile_depth = 0
        self.field_depth = 0
        self.tile: dict | None = None
        self.field: str | None = None
        self.heading_parts: list[str] | None = None
        self.field_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "h2":
            self.heading_parts = []
            return
        if tag != "div":
            if tag == "a" and self.field == "address":
                self.tile["maps_url"] = attributes["href"]
            return
        self.div_depth += 1
        classes = (attributes.get("class") or "").split()
        if "PharmacyOnDuty_tile" in classes:
            if self.section is None:
                raise ValueError("the list has a pharmacy before any section heading")
            self.tile = {}
            self.tile_depth = self.div_depth
        elif (
            self.tile is not None
            and self.field is None
            and len(classes) == 1
            and classes[0].startswith("PharmacyOnDuty_tile_")
        ):
            self.field = classes[0][len("PharmacyOnDuty_tile_") :]
            self.field_depth = self.div_depth
            self.field_parts = []

    def handle_data(self, data: str) -> None:
        if self.heading_parts is not None:
            self.heading_parts.append(data)
        if self.field is not None:
            self.field_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "h2":
            heading = collapse_whitespace("".join(self.heading_parts))
            self.heading_parts = None
            self.section = {"heading": heading, "pharmacies": []}
            self.sections.append(self.section)
            return
        if tag != "div":
            return
        closed_depth = self.div_depth
        self.div_depth -= 1
        if self.field is not None and closed_depth == self.field_depth:
            self.tile[self.field] = collapse_whitespace("".join(self.field_parts))
            self.field = None
        elif self.tile is not None and closed_depth == self.tile_depth:
            if set(self.tile) - {"maps_url"} != PHARMACY_FIELDS:
                raise ValueError(
                    f"pharmacy row has unexpected fields: {sorted(self.tile)}"
                )
            self.section["pharmacies"].append(
                {
                    "area": self.tile["area"],
                    "name": self.tile["name"],
                    "address": self.tile["address"],
                    "phone": self.tile["phone"],
                    "maps_url": self.tile.get("maps_url", ""),
                }
            )
            self.tile = None


def collapse_whitespace(text: str) -> str:
    # The site marks up addresses with &nbsp; and indents its markup with newlines.
    return " ".join(text.split())


def minutes_since_midnight(text: str) -> int:
    """Return HH:MM as minutes past midnight, with 24:00 accepted as the end of a day."""
    hour_text, minute_text = text.split(":")
    hour, minute = int(hour_text), int(minute_text)
    if minute > 59 or hour * 60 + minute > 24 * 60:
        raise ValueError(f"{text} is not a time of day")
    return hour * 60 + minute


def is_open_at(window_start: int, window_end: int, minute: int) -> bool:
    """Return whether a time falls inside an opening window on the day of its list.

    A window ending at 00:00 or 24:00 runs until the end of the day. A window that
    crosses midnight is open from its start to the end of the day, and its tail on
    the next day belongs to the previous day's list and is left to the caller.
    """
    if crosses_midnight(window_start, window_end):
        return minute >= window_start
    return window_start <= minute < (window_end or 24 * 60)


def crosses_midnight(window_start: int, window_end: int) -> bool:
    # A window ending at 00:00, such as 21:00 to 00:00, stops at midnight and has
    # no tail on the next day, unlike one ending at 08:00 or at its own start.
    return window_end != 0 and window_end <= window_start


def main_hours(heading: str) -> tuple[int, int]:
    matches = HOURS_PATTERN.findall(heading)
    if len(matches) != 1:
        raise ValueError(
            f"Cannot tell when the section '{heading}' is open, because its heading "
            "has no single 'από HH:MM έως HH:MM' opening time. Run the tool "
            "without a time to get every section."
        )
    start, end = matches[0]
    return minutes_since_midnight(start), minutes_since_midnight(end)


def extra_slot_hours(heading: str) -> tuple[int, int] | None:
    matches = EXTRA_SLOT_PATTERN.findall(heading)
    if len(matches) != 1:
        return None
    start, end = matches[0]
    return minutes_since_midnight(start), minutes_since_midnight(end)


def timed_sections(sections: list[dict]) -> list[tuple[dict, int, int]]:
    """Pair every section with the opening window parsed from its heading."""
    return [(section, *main_hours(section["heading"])) for section in sections]


def fetch_sections(day: date_type, area_id: str) -> list[dict]:
    form_data = urllib.parse.urlencode(
        {"idAreaGroup": area_id, "date": day.strftime("%d-%m-%Y")}
    ).encode("ascii")
    request = urllib.request.Request(
        LIST_URL, data=form_data, headers={"User-Agent": BROWSER_USER_AGENT}
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        page = response.read().decode("utf-8")

    # The site never says that a date is unknown. It answers with another day's list,
    # or with a page that has no list at all, when it has none for the date, and it
    # has also been seen to do so intermittently for dates it does publish. Nothing
    # is used until the page is confirmed to be the list of the requested day.
    if not is_list_for_date(page, day):
        other_dates = sorted(
            set(RENDERED_DATE_PATTERN.findall(page))
            | {
                selected[6:] + selected[3:5] + selected[:2]
                for selected in SELECTED_DATE_PATTERN.findall(page)
            }
        )
        shown = (
            f"the list for {', '.join(other_dates)}"
            if other_dates
            else "a page without a duty list for it"
        )
        raise ValueError(
            f"No duty list for {day.isoformat()} could be confirmed: the site "
            f"returned {shown}. It does this when it has no list published for a "
            "date, and also intermittently for dates it does publish, so retry the "
            "call once before giving up."
        )

    parser = ListParser()
    parser.feed(page)
    parser.close()
    return parser.sections


def is_list_for_date(page: str, day: date_type) -> bool:
    """Return whether the page confirms that it is the duty list of the given day.

    A page that shows neither the requested date in its date picker nor in the map
    link of a section cannot be told apart from one for a date the site knows nothing
    about, so it does not count as a list even when it has no sections.
    """
    rendered_dates = set(RENDERED_DATE_PATTERN.findall(page))
    return day.strftime("%d-%m-%Y") in SELECTED_DATE_PATTERN.findall(page) or (
        rendered_dates == {day.strftime("%Y%m%d")}
    )


def with_list_date(sections: list[dict], day: date_type) -> list[dict]:
    return [{"date": day.isoformat(), **section} for section in sections]


def sections_open_at(
    timed: list[tuple[dict, int, int]], day: date_type, minute: int
) -> list[dict]:
    # The site marks a holiday on a Tuesday, Thursday or Friday by publishing a
    # Διημερεύοντα section, which closes the afternoon slot the clause excludes on holidays.
    is_holiday = any(
        section["heading"].startswith("Διημερεύοντα Φαρμακεία")
        for section, _, _ in timed
    )
    apply_extra_slot = day.weekday() in EXTRA_SLOT_WEEKDAYS and not is_holiday

    open_sections = []
    for section, start, end in timed:
        is_open = is_open_at(start, end, minute)
        extra_slot = extra_slot_hours(section["heading"])
        if extra_slot is not None and apply_extra_slot:
            is_open = is_open or is_open_at(extra_slot[0], extra_slot[1], minute)
        if is_open:
            open_sections.append(section)
    return open_sections


def open_sections_at(day: date_type, area_id: str, minute: int) -> list[dict]:
    timed = timed_sections(fetch_sections(day, area_id))
    open_sections = sections_open_at(timed, day, minute)

    # A window that crosses midnight runs into the small hours of the next day, but
    # the next day's list does not name those pharmacies, so the previous day's list
    # supplies them. It is always fetched, because a day's own sections cannot show
    # whether the night before still had pharmacies on duty.
    previous_day = day - timedelta(days=1)
    previous_timed = timed_sections(fetch_sections(previous_day, area_id))
    overnight_sections = [
        section
        for section, start, end in previous_timed
        if crosses_midnight(start, end) and minute < end
    ]
    return with_list_date(overnight_sections, previous_day) + with_list_date(
        open_sections, day
    )


def parse_parameters() -> tuple[date_type, int | None, str]:
    parameters = json.load(sys.stdin)

    date_text = parameters["date"]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_text):
        sys.exit(f"date must be YYYY-MM-DD, got {date_text!r}")
    day = date_type.fromisoformat(date_text)

    time_text = parameters.get("time")
    minute = None
    if time_text is not None:
        if not isinstance(time_text, str) or not re.fullmatch(
            r"\d{2}:\d{2}", time_text
        ):
            sys.exit(f"time must be HH:MM or left out, got {time_text!r}")
        hour_text, minute_text = time_text.split(":")
        time_of_day = time_type(int(hour_text), int(minute_text))
        minute = time_of_day.hour * 60 + time_of_day.minute

    area = parameters.get("area")
    if area is None:
        config = json.loads(Path("../config.json").read_text(encoding="utf-8"))
        area = config["area"]
    if area not in AREAS:
        sys.exit(f"area must be one of {', '.join(AREAS)}, got {area!r}")
    return day, minute, area


def main() -> None:
    day, minute, area = parse_parameters()
    area_id = AREAS[area]

    if minute is None:
        sections = with_list_date(fetch_sections(day, area_id), day)
    else:
        sections = open_sections_at(day, area_id, minute)

    json.dump(
        {"area": area, "date": day.isoformat(), "sections": sections},
        sys.stdout,
        ensure_ascii=False,
    )


main()
