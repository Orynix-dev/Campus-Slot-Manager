import asyncio
from dataclasses import dataclass, field
from datetime import date, datetime
import re
import threading
import time
from typing import Callable, Optional

from playwright.async_api import async_playwright

URL = "https://learner.saveetha.in/academicevents/event-booking/"

EXAM_OPTIONS = (
    "CIA-I EXAM",
    "CIA-II EXAM",
    "VIVA",
    "Module Assessment",
)

DEFAULT_ROOM = "Any Room"
ROOM_OPTIONS = (
    "1851",
    "1852",
    "4851",
    "4731",
    "4852",
)

DEFAULT_CONFIG = {
    "exam_name": "CIA-I EXAM",
    "exam_date": "November 16, 2026",
    "start_time": "08:00 AM",
    "end_time": "09:00 AM",
    "room_number": DEFAULT_ROOM,
    "purpose": "Academic",
    "checking_interval": 1.0,
}

# Preserve existing defaults for direct CLI fallback
TARGET_NAME = DEFAULT_CONFIG["exam_name"]
TARGET_DATE = "Nov 16, 2026"
TARGET_TIMES = ["3:00 p.m. - 4:29 p.m."]
PURPOSE = DEFAULT_CONFIG["purpose"]
CHECK_INTERVAL = 0.1


@dataclass
class BotConfig:
    exam_name: str
    exam_date_raw: str
    target_date: str
    date_candidates: list[str]
    start_time_raw: str
    end_time_raw: str
    target_times: list[str]
    purpose: str
    checking_interval: float
    room_number: str = DEFAULT_ROOM

    @property
    def check_interval(self) -> float:
        return self.checking_interval


@dataclass
class BotCallbacks:
    on_log: Callable[[str, str], None] = lambda msg, level="info": None
    on_status: Callable[..., None] = lambda **kwargs: None


@dataclass
class _MonitorRuntimeState:
    checks: int = 0
    last_exam_found_logged: bool = False
    last_slot_state: Optional[str] = None
    last_already_booked_logged: bool = False
    last_booking_closed_logged: bool = False
    last_waitlist_full_logged: bool = False
    last_full_logged: bool = False
    last_disabled_logged: bool = False
    last_unavailable_logged: bool = False
    last_exam_not_found_logged: bool = False
    last_time_not_found_logged: bool = False
    last_room_not_found_logged: bool = False
    logged_card_by_index: dict[int, str] = field(default_factory=dict)
    logged_stage_by_index: dict[int, str] = field(default_factory=dict)
    last_scan_ms: float = 0.0
    last_snapshot_ms: float = 0.0
    last_match_ms: float = 0.0
    last_reload_ms: float = 0.0
    last_dom_wait_ms: float = 0.0
    last_wait_ms: float = 0.0
    last_cycle_ms: float = 0.0


@dataclass
class _ScanOutcome:
    matched_exam: bool = False
    matched_exam_and_date: bool = False
    matched_slot_any_room: bool = False
    matched_slot: bool = False
    matched_booking_closed: bool = False
    matched_already_booked: bool = False
    matched_full: bool = False
    matched_unavailable: bool = False
    handled_click_attempt: bool = False
    click_verify_ms: float = 0.0


def parse_and_format_date(date_str: str) -> tuple[str, list[str]]:
    """
    Convert user-provided exam date (e.g. 'November 16, 2026', 'Nov 16, 2026',
    '2026-11-16') into the website's display format ('Nov 16, 2026') and
    return matching candidate strings.
    """
    cleaned = re.sub(r"\s+", " ", (date_str or "").strip())
    if not cleaned:
        raise ValueError("Exam Date is required.")

    # Normalize ordinal suffixes like 16th -> 16
    cleaned_no_ord = re.sub(r"\b(\d{1,2})(st|nd|rd|th)\b", r"\1", cleaned, flags=re.IGNORECASE)
    # Normalize "Sept" -> "Sep" for strptime
    cleaned_norm = re.sub(r"\bSept\.?\b", "Sep", cleaned_no_ord, flags=re.IGNORECASE)

    formats = [
        "%B %d, %Y",
        "%b %d, %Y",
        "%b. %d, %Y",
        "%B %d %Y",
        "%b %d %Y",
        "%Y-%m-%d",
        "%d %B %Y",
        "%d %b %Y",
        "%d-%m-%Y",
        "%d/%m/%Y",
        "%m/%d/%Y",
    ]

    parsed_date: Optional[date] = None
    for fmt in formats:
        try:
            parsed_date = datetime.strptime(cleaned_norm, fmt).date()
            break
        except ValueError:
            continue

    if parsed_date is None:
        raise ValueError(
            "Invalid Exam Date. Use a format like 'November 16, 2026' or 'Nov 16, 2026'."
        )

    abbr_month = parsed_date.strftime("%b")
    full_month = parsed_date.strftime("%B")
    day = parsed_date.day
    year = parsed_date.year

    canonical = f"{abbr_month} {day}, {year}"

    candidates: list[str] = [
        canonical,
        f"{abbr_month} {day:02d}, {year}",
        f"{abbr_month}. {day}, {year}",
        f"{abbr_month}. {day:02d}, {year}",
        f"{full_month} {day}, {year}",
        f"{full_month} {day:02d}, {year}",
    ]

    if parsed_date.month == 9:
        candidates.extend([
            f"Sept {day}, {year}",
            f"Sept. {day}, {year}",
            f"Sept {day:02d}, {year}",
        ])

    # Deduplicate preserving order
    unique_candidates = list(dict.fromkeys(candidates))
    return canonical, unique_candidates


def _parse_single_time_parts(time_str: str, label: str = "Time") -> tuple[int, int, int]:
    """
    Parse a 12-hour or 24-hour time string into (hour_24, minute, minutes_since_midnight).
    """
    cleaned = re.sub(r"\s+", " ", (time_str or "").strip())
    if not cleaned:
        raise ValueError(f"{label} is required.")

    # Normalize a.m. / p.m. variants
    normalized = re.sub(
        r"\b([ap])\.?\s*m\.?\b",
        lambda m: f"{m.group(1).lower()}m",
        cleaned,
        flags=re.IGNORECASE,
    )

    match_12h = re.match(r"^(\d{1,2})(?::(\d{2}))?\s*(am|pm)$", normalized, flags=re.IGNORECASE)
    if match_12h:
        hour = int(match_12h.group(1))
        minute = int(match_12h.group(2) or 0)
        ampm = match_12h.group(3).lower()
        if not (1 <= hour <= 12) or not (0 <= minute <= 59):
            raise ValueError(f"Invalid {label}: '{time_str}'.")
        hour_24 = (0 if hour == 12 else hour) + (12 if ampm == "pm" else 0)
        total_minutes = hour_24 * 60 + minute
        return hour_24, minute, total_minutes

    match_24h = re.match(r"^(\d{1,2}):(\d{2})$", normalized)
    if match_24h:
        hour_24 = int(match_24h.group(1))
        minute = int(match_24h.group(2))
        if not (0 <= hour_24 <= 23) or not (0 <= minute <= 59):
            raise ValueError(f"Invalid {label}: '{time_str}'.")
        total_minutes = hour_24 * 60 + minute
        return hour_24, minute, total_minutes

    raise ValueError(
        f"Invalid {label} '{time_str}'. Use a format like '08:00 AM' or '15:00'."
    )


def _single_time_variants(hour_24: int, minute: int) -> list[str]:
    """
    Generate exact college website representations for a parsed time:
    - Screenshot Django 'P' style: '8 a.m.' (omits :00 when minute == 0)
    - Original bot.py style: '8:00 a.m.' / '3:00 p.m.'
    - Dotless am/pm fallback + noon/midnight
    """
    is_am = hour_24 < 12
    hour_12 = 12 if (hour_24 % 12 == 0) else (hour_24 % 12)
    period_dotted = "a.m." if is_am else "p.m."
    period_plain = "am" if is_am else "pm"

    long_dotted = f"{hour_12}:{minute:02d} {period_dotted}"
    long_plain = f"{hour_12}:{minute:02d} {period_plain}"

    if minute == 0:
        short_dotted = f"{hour_12} {period_dotted}"
        short_plain = f"{hour_12} {period_plain}"
        variants = [short_dotted, long_dotted, short_plain, long_plain]
        if hour_24 == 12:
            variants.append("noon")
        elif hour_24 == 0:
            variants.append("midnight")
        return list(dict.fromkeys(variants))

    return [long_dotted, long_plain]


def parse_single_time(time_str: str, label: str = "Time") -> tuple[str, int]:
    """
    Parse a 12-hour or 24-hour time string and convert it to canonical
    college website format, e.g. '08:00 AM' -> '8:00 a.m.', '15:00' -> '3:00 p.m.'.
    Returns (formatted_time, minutes_since_midnight).
    """
    hour_24, minute, total_minutes = _parse_single_time_parts(time_str, label)
    is_am = hour_24 < 12
    hour_12 = 12 if (hour_24 % 12 == 0) else (hour_24 % 12)
    period = "a.m." if is_am else "p.m."
    return f"{hour_12}:{minute:02d} {period}", total_minutes


def format_time_range(start_time: str, end_time: str) -> str:
    """
    Convert start and end time inputs into the canonical website slot string,
    e.g. '8:00 a.m. - 9:29 a.m.' or '3:00 p.m. - 4:29 p.m.'.
    """
    start_formatted, start_minutes = parse_single_time(start_time, "Start Time")
    end_formatted, end_minutes = parse_single_time(end_time, "End Time")

    if end_minutes <= start_minutes:
        raise ValueError("End Time must be later than Start Time.")

    return f"{start_formatted} - {end_formatted}"


def format_time_range_candidates(start_time: str, end_time: str) -> list[str]:
    """
    Generate all valid website session-time match candidates exclusively from
    the user-selected start and end times (e.g. '8 a.m. - 9:29 a.m.' and
    '8:00 a.m. - 9:29 a.m.'). Never substitutes another time slot.
    """
    sh24, smin, s_total = _parse_single_time_parts(start_time, "Start Time")
    eh24, emin, e_total = _parse_single_time_parts(end_time, "End Time")

    if e_total <= s_total:
        raise ValueError("End Time must be later than Start Time.")

    canonical = format_time_range(start_time, end_time)
    start_variants = _single_time_variants(sh24, smin)
    end_variants = _single_time_variants(eh24, emin)

    candidates = [canonical]
    for sv in start_variants:
        for ev in end_variants:
            candidates.append(f"{sv} - {ev}")

    return list(dict.fromkeys(candidates))


def build_bot_config(payload: dict) -> BotConfig:
    """Validate incoming configuration payload and normalize date/time formats."""
    exam_name_raw = re.sub(r"\s+", " ", str(payload.get("exam_name", "")).strip())
    if not exam_name_raw:
        raise ValueError("Exam Name is required.")

    exam_lookup = {opt.lower(): opt for opt in EXAM_OPTIONS}
    exam_name = exam_lookup.get(exam_name_raw.lower())
    if exam_name is None:
        allowed = ", ".join(EXAM_OPTIONS)
        raise ValueError(f"Unsupported Exam Name '{exam_name_raw}'. Choose one of: {allowed}.")

    exam_date_raw = str(payload.get("exam_date", "")).strip()
    target_date, date_candidates = parse_and_format_date(exam_date_raw)

    start_time_raw = str(payload.get("start_time", "")).strip()
    end_time_raw = str(payload.get("end_time", "")).strip()
    target_times = format_time_range_candidates(start_time_raw, end_time_raw)

    room_raw = payload.get("room_number", DEFAULT_ROOM)
    room_norm = re.sub(r"\s+", " ", str(room_raw or "")).strip()
    if not room_norm or room_norm.lower() == DEFAULT_ROOM.lower():
        room_number = DEFAULT_ROOM
    elif room_norm in ROOM_OPTIONS:
        room_number = room_norm
    else:
        allowed_rooms = ", ".join((DEFAULT_ROOM, *ROOM_OPTIONS))
        raise ValueError(
            f"Unsupported Room Number '{room_norm}'. Choose one of: {allowed_rooms}."
        )

    purpose = re.sub(r"\s+", " ", str(payload.get("purpose", "")).strip())
    if not purpose:
        raise ValueError("Purpose is required.")

    interval_raw = payload.get("checking_interval", payload.get("check_interval", 1))
    try:
        checking_interval = float(interval_raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("Checking Interval must be a valid number.") from exc

    if checking_interval < 0.1 or checking_interval > 3600:
        raise ValueError("Checking Interval must be between 0.1 and 3600 seconds.")

    return BotConfig(
        exam_name=exam_name,
        exam_date_raw=exam_date_raw,
        target_date=target_date,
        date_candidates=date_candidates,
        start_time_raw=start_time_raw,
        end_time_raw=end_time_raw,
        target_times=target_times,
        room_number=room_number,
        purpose=purpose,
        checking_interval=checking_interval,
    )


async def sleep_with_stop(seconds: float, stop_event: threading.Event) -> bool:
    """Sleep in small slices so Stop Bot responds immediately. Returns False if stopped."""
    if stop_event.is_set():
        return False

    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.0, seconds)
    while True:
        if stop_event.is_set():
            return False
        remaining = deadline - loop.time()
        if remaining <= 0:
            return True
        await asyncio.sleep(min(0.1, remaining))


_STATUS_SUFFIX_RE = re.compile(
    r"\s*(?:waitlist\s+full|waitlisted|waitlist|booking\s+closed|"
    r"booking\s+open|already\s+booked|booked|available|full|open|closed)\s*$",
    re.IGNORECASE,
)

_METADATA_LINE_RE = re.compile(
    r"(?:\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z.]*\s+\d{1,2},\s+\d{4}\b|"
    r"^\s*venue\s*:|^\s*class\s*attendance\s*:|^\s*classattendance\s*:|"
    r"^\s*reward\s+points\s*:|^\s*booking\s+window\s*:|^\s*cancellation\s+ends\s*:|"
    r"^\s*capacity\s*:|^\s*waitlist\s*:|^\s*purpose\b|"
    r"^\s*book\s+now\s*$|^\s*join\s+wait)",
    re.IGNORECASE,
)

_NON_SESSION_START_RE = re.compile(
    r"^\s*(?:booking\s+window|cancellation\s+ends)\s*:",
    re.IGNORECASE,
)

_NON_SESSION_INLINE_RE = re.compile(
    r"\b(?:booking\s+window|cancellation\s+ends)\s*:.*$",
    re.IGNORECASE,
)

_CARD_SECTION_START_RE = re.compile(
    r"^\s*(?:venue|class\s*attendance|classattendance|reward\s+points|"
    r"capacity|waitlist|purpose|book\s+now|join\s+wait|"
    r"booking\s+closed|booking\s+open|already\s+booked|waitlist\s+full)\b",
    re.IGNORECASE,
)

_SESSION_LINE_HINT_RE = re.compile(
    r"(?:·|•|\b\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)\s*-\s*\d{1,2})",
    re.IGNORECASE,
)

_EXPLICIT_TIME_RANGE_RE = re.compile(
    r"\b\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)\s*[-–—−]\s*"
    r"\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)",
    re.IGNORECASE,
)

_ARROW_OR_TIME_CONTINUATION_RE = re.compile(
    r"(?:→|->|^\s*(?:a\.?m\.?|p\.?m\.?)\b)",
    re.IGNORECASE,
)


_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
_HYPHEN_VARIANTS_RE = re.compile(r"[\u2010\u2011\u2012\u2013\u2014\u2015\u2212\-]")


def _normalize_unicode(text: str) -> str:
    """Strip invisible zero-width chars and normalize Unicode spaces."""
    cleaned = _ZERO_WIDTH_RE.sub("", text or "")
    return cleaned.replace("\u00a0", " ").replace("\u202f", " ")


def _extract_session_text(text: str) -> str:
    """
    Return card text excluding 'Booking Window:' and 'Cancellation Ends:' lines
    (and their wrapped continuation lines) so session date/time matchers only
    inspect actual examination session lines.
    """
    kept_lines: list[str] = []
    in_non_session_block = False

    for raw_line in _normalize_unicode(text).splitlines():
        line = raw_line.strip()
        if not line:
            in_non_session_block = False
            continue

        if _NON_SESSION_START_RE.match(line):
            in_non_session_block = True
            continue

        if in_non_session_block:
            if _CARD_SECTION_START_RE.match(line):
                in_non_session_block = False
            elif (
                not _ARROW_OR_TIME_CONTINUATION_RE.search(line)
                and _SESSION_LINE_HINT_RE.search(line)
            ):
                in_non_session_block = False
            else:
                continue

        cleaned = _NON_SESSION_INLINE_RE.sub("", line).strip()
        if cleaned:
            kept_lines.append(cleaned)

    return "\n".join(kept_lines)


def _match_exact_exam_title_in_text(
    text: str,
    exam_name: str,
    title_candidates: Optional[list[str]] = None,
) -> bool:
    """
    Match the card's examination title using exact normalized title matching
    (handling wrapped multi-line titles and trailing status badges like 'Booking Closed'
    or 'Full'), without false partial/substring matches.
    """
    target_lower = re.sub(r"\s+", " ", _normalize_unicode(exam_name)).strip().lower()
    if not target_lower:
        return False

    if title_candidates:
        for raw in title_candidates:
            norm = re.sub(r"\s+", " ", _normalize_unicode(raw)).strip()
            if not norm:
                continue
            if norm.lower() == target_lower:
                return True
            cleaned = _STATUS_SUFFIX_RE.sub("", norm).strip()
            if cleaned.lower() == target_lower:
                return True

    lines = [
        re.sub(r"\s+", " ", ln).strip()
        for ln in _normalize_unicode(text).splitlines()
        if ln.strip()
    ]
    if not lines:
        return False

    # 1. Exact single-line match (with optional trailing status pill stripped)
    for line in lines:
        if line.lower() == target_lower:
            return True
        cleaned_line = _STATUS_SUFFIX_RE.sub("", line).strip()
        if cleaned_line.lower() == target_lower:
            return True

    # 2. Wrapped header lines before date/venue/action metadata
    header_lines: list[str] = []
    for line in lines:
        if _METADATA_LINE_RE.search(line):
            break
        header_lines.append(line)

    if header_lines:
        joined = re.sub(r"\s+", " ", " ".join(header_lines)).strip()
        if joined.lower() == target_lower:
            return True
        cleaned_header = _STATUS_SUFFIX_RE.sub("", joined).strip()
        if cleaned_header.lower() == target_lower:
            return True

    return False


async def _card_matches_exact_title(card, text: str, exam_name: str) -> bool:
    """Check card text and title/heading elements for an exact title match."""
    if _match_exact_exam_title_in_text(text, exam_name):
        return True

    target_lower = re.sub(r"\s+", " ", _normalize_unicode(exam_name)).strip().lower()
    try:
        title_loc = card.locator(
            "h1, h2, h3, h4, h5, h6, .card-title, [class*='title'], strong"
        )
        count = min(await title_loc.count(), 6)
        for idx in range(count):
            raw = await title_loc.nth(idx).inner_text()
            norm = re.sub(r"\s+", " ", _normalize_unicode(raw)).strip()
            if norm.lower() == target_lower:
                return True
            cleaned = _STATUS_SUFFIX_RE.sub("", norm).strip()
            if cleaned.lower() == target_lower:
                return True
    except Exception:
        pass

    return False


def _match_card_date(text: str, config: BotConfig) -> bool:
    session_text = _extract_session_text(text)
    normalized_lower = re.sub(r"\s+", " ", session_text.lower())
    for date_cand in config.date_candidates:
        pattern = rf"(?<![a-z0-9]){re.escape(date_cand.lower())}(?![0-9])"
        if re.search(pattern, normalized_lower):
            return True
    return False


def _match_card_time(text: str, config: BotConfig) -> Optional[str]:
    session_text = _extract_session_text(text)
    normalized = _HYPHEN_VARIANTS_RE.sub("-", session_text.lower())
    normalized = re.sub(r"\s+", " ", normalized)
    normalized = re.sub(r"\s*-\s*", " - ", normalized)

    for target_time in config.target_times:
        time_pattern = rf"(?<![a-z0-9:]){re.escape(target_time.lower())}(?![:\d])"
        if re.search(time_pattern, normalized):
            return target_time
    return None


def _read_card_booking_status(text: str, badges: Optional[list[str]] = None) -> str:
    """Read explicit booking status from card text/badges while ignoring metadata labels."""
    badge_lowers = [
        re.sub(r"\s+", " ", b).strip().lower()
        for b in (badges or [])
        if b and b.strip()
    ]
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines() if ln.strip()]
    header_lines: list[str] = []
    for line in lines:
        if _METADATA_LINE_RE.search(line):
            break
        header_lines.append(line.lower())
    header_lower = " ".join(header_lines)
    lower = re.sub(r"\s+", " ", text.lower())

    if "booking closed" in badge_lowers or re.search(r"\bbooking\s+closed\b", lower):
        return "Booking Closed"
    if (
        any(b in {"booked", "already booked"} for b in badge_lowers)
        or re.search(r"\b(?:already\s+)?booked\b", lower)
    ):
        return "Booked"
    if "waitlist full" in badge_lowers or re.search(r"\bwaitlist\s+full\b", lower):
        return "Waitlist Full"
    if (
        "full" in badge_lowers
        or any(ln.lower() == "full" for ln in lines[:4])
        or re.search(r"\bfull\s*$", header_lower)
    ):
        return "Full"
    if "booking open" in badge_lowers or re.search(r"\bbooking\s+open\b", lower):
        return "Booking Open"
    if (
        "open" in badge_lowers
        or any(ln.lower() == "open" for ln in lines[:4])
        or re.search(r"\bopen\s*$", header_lower)
    ):
        return "Open"
    return ""


def _extract_card_venue(text: str) -> str:
    """
    Extract the card's Venue value strictly from 'Venue:' label lines
    (supporting inline 'Venue: 1851' or wrapped 'Venue:\\n1851').
    """
    lines = _normalize_unicode(text).splitlines()
    for idx, raw_line in enumerate(lines):
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        match = re.search(r"\bvenue\s*:\s*(.*)$", line, re.IGNORECASE)
        if not match:
            continue
        candidate = match.group(1).strip()
        if not candidate and idx + 1 < len(lines):
            candidate = re.sub(r"\s+", " ", lines[idx + 1]).strip()
        if candidate:
            candidate = re.split(
                r"\b(?:class\s*attendance|classattendance|reward\s+points|"
                r"booking\s+window|cancellation\s+ends|capacity|waitlist|"
                r"purpose|book\s+now|join\s+wait)\b",
                candidate,
                maxsplit=1,
                flags=re.IGNORECASE,
            )[0].strip()
        if candidate:
            return candidate
    return ""


def _match_card_room(text: str, config: BotConfig) -> bool:
    """
    Verify selected room number strictly against the card's Venue field.
    Returns True for Any Room.
    """
    room = getattr(config, "room_number", DEFAULT_ROOM) or DEFAULT_ROOM
    if room.lower() == DEFAULT_ROOM.lower():
        return True
    venue = _extract_card_venue(text)
    if not venue:
        return False
    return bool(re.search(rf"(?<!\d){re.escape(room)}(?!\d)", venue))


def _extract_card_details(
    text: str,
    target_date: str,
    target_time: Optional[str],
    card_status: str,
    buttons: Optional[list[str]] = None,
) -> dict[str, str]:
    """Capture structured telemetry fields from a matching event card."""
    session_text = _extract_session_text(text)
    session_norm = re.sub(r"\s+", " ", session_text).strip()

    displayed_time = target_time or "Not matched"
    time_match = _EXPLICIT_TIME_RANGE_RE.search(session_norm)
    if time_match:
        displayed_time = re.sub(r"\s+", " ", time_match.group(0)).strip()

    venue = _extract_card_venue(text) or "N/A"
    cap_match = re.search(r"capacity\s*:\s*(\d+\s*/\s*\d+)", text, re.IGNORECASE)
    wl_match = re.search(r"waitlist\s*:\s*(\d+\s*/\s*\d+)", text, re.IGNORECASE)
    capacity = re.sub(r"\s+", "", cap_match.group(1)) if cap_match else "N/A"
    waitlist = re.sub(r"\s+", "", wl_match.group(1)) if wl_match else "N/A"

    clean_buttons = [re.sub(r"\s+", " ", b).strip() for b in (buttons or []) if b and b.strip()]
    buttons_str = ", ".join(clean_buttons) if clean_buttons else "None"
    status_str = card_status or "Unspecified"

    compact_raw = re.sub(r"\s+", " ", text).strip()
    if len(compact_raw) > 220:
        compact_raw = compact_raw[:217] + "..."

    return {
        "date": target_date,
        "time": displayed_time,
        "venue": venue,
        "status": status_str,
        "capacity": capacity,
        "waitlist": waitlist,
        "buttons": buttons_str,
        "preview": compact_raw,
    }


def _match_target_slot_in_text(text: str, config: BotConfig) -> Optional[str]:
    """
    Match exact exam title, date, user-selected time slot, and room number.
    """
    if not _match_exact_exam_title_in_text(text, config.exam_name):
        return None
    if not _match_card_date(text, config):
        return None
    matched_time = _match_card_time(text, config)
    if matched_time is None:
        return None
    if not _match_card_room(text, config):
        return None
    return matched_time


# =============================================
# FIND ENABLED BOOK NOW BUTTON (PRESERVED)
# =============================================

async def find_action_button(card):

    # -----------------------------------------
    # BOOK NOW
    # -----------------------------------------

    buttons = card.get_by_role(
        "button",
        name="Book Now",
        exact=True
    )

    count = await buttons.count()

    for i in range(count):

        button = buttons.nth(i)

        try:

            visible = await button.is_visible()
            enabled = await button.is_enabled()

            if visible and enabled:

                return button, "BOOK NOW"

        except Exception:
            continue

    # -----------------------------------------
    # JOIN WAITLIST
    # -----------------------------------------

    waitlist_names = [
        "Join Waitlist",
        "Join Wait List",
        "Join waiting list",
        "Join Waiting List"
    ]

    for name in waitlist_names:

        buttons = card.get_by_role(
            "button",
            name=name,
            exact=True
        )

        count = await buttons.count()

        for i in range(count):

            button = buttons.nth(i)

            try:

                visible = await button.is_visible()
                enabled = await button.is_enabled()

                if visible and enabled:

                    return button, "WAITLIST"

            except Exception:
                continue

    return None, None


# =============================================
# VERIFY ACTUAL BOOKING CONFIRMATION
# =============================================

async def _collect_visible_notices(page) -> str:
    selectors = [
        "[role='alert']",
        ".alert",
        ".toast",
        ".toast-body",
        ".swal2-popup",
        ".swal-modal",
        ".modal.show",
        "[class*='alert']",
        "[class*='toast']",
        "[class*='snackbar']",
    ]
    snippets: list[str] = []
    for selector in selectors:
        try:
            loc = page.locator(selector)
            count = min(await loc.count(), 5)
            for idx in range(count):
                item = loc.nth(idx)
                if await item.is_visible():
                    txt = re.sub(r"\s+", " ", (await item.inner_text()).strip())
                    if txt:
                        snippets.append(txt)
        except Exception:
            continue
    return " | ".join(snippets)


_CARD_SNAPSHOT_JS = """(elements, examLower) => elements.map((card, index) => {
    const isVisible = (el) => Boolean(
        el && (el.offsetParent !== null || el.getClientRects().length > 0)
    );
    const clean = (s) => (s || "").trim();
    const rawText = typeof card.innerText === "string"
        ? card.innerText
        : (card.textContent || "");
    const titles = Array.from(
        card.querySelectorAll("h1, h2, h3, h4, h5, h6, .card-title, [class*='title'], strong")
    ).slice(0, 6).map((el) => clean(el.innerText || el.textContent)).filter(Boolean);
    const badges = Array.from(
        card.querySelectorAll(".badge, [class*='badge'], [class*='pill'], [class*='status']")
    ).slice(0, 8).map((el) => clean(el.innerText || el.textContent)).filter(Boolean);
    let bookNowVisible = false;
    let bookNowEnabled = false;
    const buttons = Array.from(
        card.querySelectorAll("button, a.btn, input[type='button'], input[type='submit']")
    ).filter(isVisible).slice(0, 8).map((el) => {
        const label = clean(el.innerText || el.value || el.textContent);
        if (!label) return "";
        const disabled = Boolean(
            el.disabled
            || el.getAttribute("disabled") !== null
            || el.getAttribute("aria-disabled") === "true"
            || el.classList.contains("disabled")
        );
        if (/^book\\s+now$/i.test(label)) {
            bookNowVisible = true;
            if (!disabled) bookNowEnabled = true;
        }
        return disabled ? `${label} (disabled)` : label;
    }).filter(Boolean);
    const normCompact = rawText.replace(/\\s+/g, " ").toLowerCase();
    const domSnippet = (
        examLower && normCompact.includes(examLower) && card.outerHTML
    ) ? card.outerHTML.replace(/\\s+/g, " ").trim().slice(0, 480) : "";
    return {
        index,
        text: rawText.trim(),
        titles,
        badges,
        buttons,
        bookNowVisible,
        bookNowEnabled,
        domSnippet,
    };
})"""


async def _snapshot_cards_fast(page, exam_name: str = "") -> Optional[list[dict]]:
    """
    Collect normalized DOM metadata for all `div.card` elements in one IPC call.
    Returns None when evaluate_all is unavailable or raises so callers safely
    fall back to per-locator Playwright queries.
    """
    cards = page.locator("div.card")
    if not hasattr(cards, "evaluate_all"):
        return None
    exam_lower = re.sub(r"\s+", " ", _normalize_unicode(exam_name)).strip().lower()
    try:
        snapshot = await cards.evaluate_all(_CARD_SNAPSHOT_JS, exam_lower)
    except TypeError:
        try:
            snapshot = await cards.evaluate_all(_CARD_SNAPSHOT_JS)
        except Exception:
            return None
    except Exception:
        return None
    if not isinstance(snapshot, list):
        return None
    return snapshot


async def _probe_book_now_state(card) -> tuple[bool, bool]:
    """Safely inspect Book Now visibility and enabledness without clicking."""
    try:
        buttons = card.get_by_role("button", name="Book Now", exact=True)
        count = await buttons.count()
        any_visible = False
        for idx in range(count):
            btn = buttons.nth(idx)
            vis = await btn.is_visible()
            if vis:
                any_visible = True
                if await btn.is_enabled():
                    return True, True
        return any_visible, False
    except Exception:
        return False, False


def _log_card_stage_diagnostics(
    callbacks: BotCallbacks,
    state: _MonitorRuntimeState,
    config: BotConfig,
    card_count: int,
    card_index: int,
    text: str,
    badges: Optional[list[str]],
    buttons: Optional[list[str]],
    date_matched: bool,
    target_time_found: Optional[str],
    card_status: str,
    book_now_visible: bool,
    book_now_enabled: bool,
    rejection_reason: str,
    dom_snippet: str = "",
    room_matched: Optional[bool] = None,
) -> None:
    """Emit throttled stage-by-stage matching diagnostics for target exam cards."""
    session_norm = re.sub(r"\s+", " ", _extract_session_text(text)).strip()
    if len(session_norm) > 180:
        session_norm = session_norm[:177] + "..."

    time_match = _EXPLICIT_TIME_RANGE_RE.search(
        _HYPHEN_VARIANTS_RE.sub("-", session_norm)
    )
    extracted_time = (
        re.sub(r"\s+", " ", time_match.group(0)).strip()
        if time_match
        else (target_time_found or "None")
    )
    venue = _extract_card_venue(text) or "N/A"
    if room_matched is None:
        room_matched = _match_card_room(text, config)
    status_str = card_status or "Unspecified"
    clean_buttons = [
        re.sub(r"\s+", " ", b).strip() for b in (buttons or []) if b and b.strip()
    ]
    buttons_str = ", ".join(clean_buttons) if clean_buttons else "None"

    stage_key = (
        f"{card_count}|{date_matched}|{extracted_time}|{target_time_found}|"
        f"{venue}|{room_matched}|{status_str}|{book_now_visible}|{book_now_enabled}|"
        f"{rejection_reason}"
    )
    if state.logged_stage_by_index.get(card_index) == stage_key:
        return

    callbacks.on_log(
        f"Card diagnostic [#{card_index + 1}]: cards_found={card_count} | "
        f"title_match=True | date_match={date_matched} | "
        f"session_text=\"{session_norm}\" | extracted_time=\"{extracted_time}\" | "
        f"time_match={target_time_found or 'None'} | "
        f"room_match={room_matched} | venue=\"{venue}\" | "
        f"target_room=\"{config.room_number}\" | "
        f"candidates={config.target_times} | status={status_str} | "
        f"book_now_visible={book_now_visible} | book_now_enabled={book_now_enabled} | "
        f"buttons=[{buttons_str}] | rejected=\"{rejection_reason}\"",
        "info" if rejection_reason == "Matched — ready" else "warning",
    )
    if dom_snippet:
        callbacks.on_log(f"Card DOM [#{card_index + 1}]: {dom_snippet}", "info")
    state.logged_stage_by_index[card_index] = stage_key


async def _find_matching_card_text(page, config: BotConfig) -> Optional[str]:
    snapshot = await _snapshot_cards_fast(page)
    if snapshot is not None:
        for item in snapshot:
            text = str(item.get("text") or "")
            titles = item.get("titles") or []
            if (
                _match_exact_exam_title_in_text(
                    text, config.exam_name, title_candidates=titles
                )
                and _match_card_date(text, config)
                and _match_card_time(text, config) is not None
                and _match_card_room(text, config)
            ):
                return text
        return None

    cards = page.locator("div.card")
    try:
        card_count = await cards.count()
    except Exception:
        return None

    for i in range(card_count):
        card = cards.nth(i)
        try:
            txt = await card.inner_text()
        except Exception:
            continue
        if (
            await _card_matches_exact_title(card, txt, config.exam_name)
            and _match_card_date(txt, config)
            and _match_card_time(txt, config) is not None
            and _match_card_room(txt, config)
        ):
            return txt
    return None


def _evaluate_card_confirmation(
    card_text: str,
    pre_card_text: str,
    action_type: str,
) -> Optional[str]:
    lower = re.sub(r"\s+", " ", card_text.lower())
    pre_lower = re.sub(r"\s+", " ", pre_card_text.lower())

    if action_type == "BOOK NOW":
        if re.search(r"\bbooked\b", lower) and not re.search(r"\bbooked\b", pre_lower):
            return "Target card status changed to BOOKED."
        confirm_pat = r"\b(booking confirmed|confirmed|registered|cancel booking)\b"
        if re.search(confirm_pat, lower) and not re.search(confirm_pat, pre_lower):
            return "Target card shows booking confirmation status."
        if (
            "book now" in pre_lower
            and "book now" not in lower
            and re.search(r"\bbooked\b", lower)
        ):
            return "Book Now replaced by BOOKED status."
    elif action_type == "WAITLIST":
        waitlist_pat = (
            r"\b(waitlisted|on waitlist|joined waitlist|"
            r"already in waitlist|leave waitlist|cancel waitlist)\b"
        )
        if re.search(waitlist_pat, lower) and not re.search(waitlist_pat, pre_lower):
            return "Target card shows waitlist confirmation status."
        if re.search(r"\bbooked\b", lower) and not re.search(r"\bbooked\b", pre_lower):
            return "Target card status changed to BOOKED."

    return None


async def verify_booking_confirmation(
    page,
    config: BotConfig,
    action_type: str,
    pre_card_text: str,
    stop_event: threading.Event,
) -> tuple[bool, str, str]:
    """
    Inspect the actual page/card state after clicking to confirm booking or waitlist
    succeeded. Never fabricates success.
    Returns (confirmed, detail_message, outcome_type['confirmed'|'failed'|'unverified']).
    """
    success_patterns = (
        r"\b(booked successfully|booking confirmed|successfully booked|event booked|"
        r"slot booked|booking successful|waitlist confirmed|joined waitlist|"
        r"added to waitlist|successfully joined|registration confirmed)\b"
    )
    error_patterns = (
        r"\b(booking failed|failed to book|waitlist full|slot full|no seats|"
        r"already booked|purpose is required|please enter purpose|not eligible|"
        r"registration closed|event closed|session expired|error occurred|unable to book)\b"
    )

    specific_room = (
        config.room_number
        if getattr(config, "room_number", DEFAULT_ROOM) != DEFAULT_ROOM
        else None
    )
    saw_success_notice = ""
    notice_ticks = 0

    # Poll live DOM updates for up to ~4.2 seconds with fast 0.15s cadence
    for _ in range(28):
        if stop_event.is_set():
            return False, "Stopped while verifying booking confirmation.", "unverified"

        notice_text = await _collect_visible_notices(page)
        notice_lower = notice_text.lower()

        if notice_lower:
            if re.search(error_patterns, notice_lower):
                return False, notice_text, "failed"
            if re.search(success_patterns, notice_lower):
                if specific_room is None:
                    return True, notice_text, "confirmed"
                saw_success_notice = notice_text

        current_card_text = await _find_matching_card_text(page, config)
        if current_card_text is not None:
            card_confirm = _evaluate_card_confirmation(
                current_card_text, pre_card_text, action_type
            )
            if card_confirm:
                detail_msg = (
                    f"{card_confirm} (Room: {specific_room})"
                    if specific_room
                    else card_confirm
                )
                return True, detail_msg, "confirmed"

        if saw_success_notice:
            notice_ticks += 1
            if notice_ticks >= 6:
                break

        await asyncio.sleep(0.15)

    # Fallback: reload once and inspect the matching card to confirm actual persisted state
    if stop_event.is_set():
        return False, "Stopped while verifying booking confirmation.", "unverified"

    try:
        await page.reload(wait_until="domcontentloaded", timeout=10000)
        await asyncio.sleep(0.5)
    except Exception:
        pass

    notice_text = await _collect_visible_notices(page)
    notice_lower = notice_text.lower()
    if notice_lower:
        if re.search(error_patterns, notice_lower):
            return False, notice_text, "failed"
        if re.search(success_patterns, notice_lower):
            if specific_room is None:
                return True, notice_text, "confirmed"
            saw_success_notice = notice_text

    reloaded_card_text = await _find_matching_card_text(page, config)
    if reloaded_card_text is not None:
        card_confirm = _evaluate_card_confirmation(
            reloaded_card_text, pre_card_text, action_type
        )
        if card_confirm:
            detail_msg = (
                f"{card_confirm} (Room: {specific_room})"
                if specific_room
                else card_confirm
            )
            return True, detail_msg, "confirmed"

    if specific_room and saw_success_notice:
        return (
            False,
            f"Page alert seen ('{saw_success_notice}'), but Room {specific_room} card "
            "did not confirm booking status.",
            "unverified",
        )

    return (
        False,
        "No booking confirmation detected on the page after click.",
        "unverified",
    )


# =============================================
# CHECK TARGET CARD (PRESERVED CORE LOGIC)
# =============================================

async def _process_matched_target_card(
    page,
    card,
    card_count: int,
    card_index: int,
    text: str,
    target_time_found: str,
    config: BotConfig,
    state: _MonitorRuntimeState,
    outcome: _ScanOutcome,
    callbacks: BotCallbacks,
    stop_event: threading.Event,
    match_start: float,
    badges: Optional[list[str]] = None,
    buttons: Optional[list[str]] = None,
    book_now_visible: Optional[bool] = None,
    book_now_enabled: Optional[bool] = None,
    dom_snippet: str = "",
) -> bool:
    """
    Validate booking status, log structured target-card diagnostics, enforce
    safety checks (Booking Closed / Already Booked / Full), and click/verify
    when an enabled action button is confirmed.
    """
    outcome.matched_slot = True
    state.last_time_not_found_logged = False
    state.last_room_not_found_logged = False

    venue_display = _extract_card_venue(text) or config.room_number
    if state.last_slot_state != "found":
        callbacks.on_log(
            f"Target slot found: {config.exam_name} | "
            f"{config.target_date} | {target_time_found} | Venue: {venue_display}",
            "highlight",
        )
        state.last_slot_state = "found"

    card_status = _read_card_booking_status(text, badges=badges)

    action_button = None
    action_type: Optional[str] = None
    if card_status not in {"Booking Closed", "Booked"}:
        action_button, action_type = await find_action_button(card)

    if book_now_visible is None or book_now_enabled is None:
        book_now_visible, book_now_enabled = await _probe_book_now_state(card)

    effective_buttons = buttons
    if effective_buttons is None:
        if action_type == "BOOK NOW":
            effective_buttons = ["Book Now"]
        elif action_type == "WAITLIST":
            effective_buttons = ["Join Waitlist"]
        else:
            effective_buttons = []

    waitlist_full = False
    waitlist_match = re.search(
        r"waitlist\s*:\s*(\d+)\s*/\s*(\d+)",
        text,
        re.IGNORECASE,
    )
    if waitlist_match:
        current = int(waitlist_match.group(1))
        maximum = int(waitlist_match.group(2))
        if current >= maximum:
            waitlist_full = True

    if card_status == "Booking Closed":
        rejection = "Booking Closed"
    elif card_status == "Booked":
        rejection = "Already booked"
    elif card_status == "Full" and (
        action_button is None or action_type != "WAITLIST" or waitlist_full
    ):
        rejection = "Slot status is Full (no open waitlist)"
    elif action_button is None:
        rejection = "Book Now / Join Waitlist not visible or disabled"
    elif action_type == "WAITLIST" and waitlist_full:
        rejection = "Waitlist is full"
    else:
        rejection = "Matched — ready"

    _log_card_stage_diagnostics(
        callbacks=callbacks,
        state=state,
        config=config,
        card_count=card_count,
        card_index=card_index,
        text=text,
        badges=badges,
        buttons=effective_buttons,
        date_matched=True,
        target_time_found=target_time_found,
        card_status=card_status,
        book_now_visible=book_now_visible,
        book_now_enabled=book_now_enabled,
        rejection_reason=rejection,
        dom_snippet=dom_snippet,
    )

    details = _extract_card_details(
        text,
        config.target_date,
        target_time_found,
        card_status,
        buttons=effective_buttons,
    )
    details_key = (
        f"{details['date']}|{details['time']}|{details['venue']}|{details['status']}|"
        f"{details['capacity']}|{details['waitlist']}|{details['buttons']}"
    )
    if state.logged_card_by_index.get(card_index) != details_key:
        callbacks.on_log(
            f"Matched card [#{card_index + 1}]: date={details['date']} | "
            f"time={details['time']} | venue={details['venue']} | "
            f"status={details['status']} | capacity={details['capacity']} | "
            f"waitlist={details['waitlist']} | buttons=[{details['buttons']}] | "
            f"text=\"{details['preview']}\"",
            "info",
        )
        state.logged_card_by_index[card_index] = details_key

    # -------------------------------------
    # READ BOOKING STATUS BEFORE ANY CLICK
    # -------------------------------------
    if card_status == "Booking Closed":
        outcome.matched_booking_closed = True
        if not state.last_booking_closed_logged:
            callbacks.on_log(
                "Booking status: Booking Closed. Skipping booking/waitlist click.",
                "warning",
            )
            state.last_booking_closed_logged = True
        return False

    if card_status == "Booked":
        outcome.matched_already_booked = True
        if not state.last_already_booked_logged:
            callbacks.on_log("Slot status is BOOKED (Already booked).", "warning")
            state.last_already_booked_logged = True
        return False

    # -------------------------------------
    # WAITLIST CAPACITY
    # -------------------------------------
    if waitlist_match and waitlist_full and not state.last_waitlist_full_logged:
        callbacks.on_log(
            f"Waitlist is FULL ({int(waitlist_match.group(1))}/"
            f"{int(waitlist_match.group(2))}).",
            "warning",
        )
        state.last_waitlist_full_logged = True

    if card_status == "Full" and (
        action_button is None or action_type != "WAITLIST" or waitlist_full
    ):
        outcome.matched_full = True
        if not state.last_full_logged:
            callbacks.on_log(
                "Slot status is Full. No booking action available.",
                "warning",
            )
            state.last_full_logged = True
        return False

    if action_button is None:
        outcome.matched_unavailable = True
        if not state.last_disabled_logged:
            callbacks.on_log(
                "Book Now is not enabled yet. Waiting for availability...",
                "warning",
            )
            state.last_disabled_logged = True
        return False

    # Reset throttled waiting flags once an enabled action appears
    state.last_disabled_logged = False
    state.last_unavailable_logged = False
    state.last_booking_closed_logged = False
    state.last_full_logged = False

    if action_type == "BOOK NOW":
        callbacks.on_log("Book Now available.", "success")
        callbacks.on_status(activity="Book Now available — preparing booking")
    elif action_type == "WAITLIST":
        if waitlist_full:
            outcome.matched_unavailable = True
            return False
        callbacks.on_log("Waitlist available.", "warning")
        callbacks.on_status(activity="Waitlist available — preparing to join")

    # -------------------------------------
    # PURPOSE
    # -------------------------------------
    purpose = card.locator(
        "input[placeholder='Purpose for attending'], "
        "input[name='purpose']"
    ).first
    if await purpose.count() == 0:
        purpose = card.locator("input").first
    if await purpose.count() > 0:
        try:
            await purpose.fill(config.purpose)
            callbacks.on_log(f"Purpose entered: {config.purpose}", "info")
        except Exception as e:
            callbacks.on_log(f"Purpose input warning: {e}", "warning")

    # -------------------------------------
    # CLICK & GENUINE CONFIRMATION
    # -------------------------------------
    try:
        await action_button.scroll_into_view_if_needed()

        if not (await action_button.is_visible() and await action_button.is_enabled()):
            callbacks.on_log(
                "Button became disabled before click. Waiting for next check...",
                "warning",
            )
            outcome.matched_unavailable = True
            return False

        # Re-read the actual card's live Venue and slot fields right before clicking
        try:
            live_card_text = await card.inner_text()
        except Exception:
            live_card_text = text

        if _match_target_slot_in_text(live_card_text, config) is None:
            live_venue = _extract_card_venue(live_card_text) or "N/A"
            callbacks.on_log(
                f"Pre-click verification blocked click: expected room '{config.room_number}', "
                f"found Venue='{live_venue}'.",
                "warning",
            )
            outcome.matched_unavailable = True
            return False

        state.last_match_ms = (time.perf_counter() - match_start) * 1000.0
        click_phase_start = time.perf_counter()
        try:
            await action_button.click(timeout=5000)
            outcome.handled_click_attempt = True

            if action_type == "BOOK NOW":
                callbacks.on_log("Booking button clicked.", "highlight")
                callbacks.on_status(
                    activity="Booking button clicked — verifying confirmation"
                )
            else:
                callbacks.on_log("Waitlist button clicked.", "highlight")
                callbacks.on_status(
                    activity="Waitlist button clicked — verifying confirmation"
                )

            confirmed, detail, verify_outcome = await verify_booking_confirmation(
                page, config, action_type, text, stop_event
            )
        finally:
            outcome.click_verify_ms += (time.perf_counter() - click_phase_start) * 1000.0

        if confirmed:
            if action_type == "BOOK NOW":
                callbacks.on_log(
                    f"Booking confirmation detected. ({detail})",
                    "success",
                )
                callbacks.on_status(
                    activity="Booking confirmed.",
                    booking_result="Booking confirmed.",
                )
            else:
                callbacks.on_log(
                    f"Waitlist joined. ({detail})",
                    "success",
                )
                callbacks.on_status(
                    activity="Waitlist joined.",
                    booking_result="Waitlist joined.",
                )
            return True

        if verify_outcome == "failed":
            callbacks.on_log(
                f"Booking failed: {detail}. Continuing monitoring...",
                "error",
            )
            callbacks.on_status(
                activity="Booking failed — continuing checks",
                booking_result="Booking failed.",
                error=detail,
            )
        else:
            callbacks.on_log(
                f"Booking confirmation not detected. ({detail}) "
                "Resuming availability checks...",
                "warning",
            )
            callbacks.on_status(
                activity="Booking confirmation not detected — continuing checks",
                booking_result="Booking confirmation not detected.",
            )
        return False

    except Exception as e:
        callbacks.on_log(f"Error occurred during click: {e}. Checking again...", "error")
        callbacks.on_status(error=str(e))
        return False


async def check_for_booking(
    page,
    config: BotConfig,
    state: _MonitorRuntimeState,
    callbacks: BotCallbacks,
    stop_event: threading.Event,
) -> bool:
    scan_start = time.perf_counter()
    cards = page.locator("div.card")
    snapshot = await _snapshot_cards_fast(page, exam_name=config.exam_name)
    snapshot_ms = (time.perf_counter() - scan_start) * 1000.0
    state.last_snapshot_ms = snapshot_ms

    if snapshot is not None:
        card_count = len(snapshot)
    else:
        card_count = await cards.count()

    state.checks += 1
    callbacks.on_status(
        checks=state.checks,
        activity=(
            f"Checking examination availability (Check #{state.checks}, "
            f"{card_count} cards, cycle {state.last_cycle_ms:.0f} ms)"
        ),
    )

    if state.checks == 1:
        callbacks.on_log(
            f"Checking examination availability. Found {card_count} event card(s) "
            f"(snapshot {snapshot_ms:.1f} ms).",
            "info",
        )

    outcome = _ScanOutcome()
    match_start = time.perf_counter()

    if snapshot is not None:
        for item in snapshot:
            if stop_event.is_set():
                state.last_match_ms = (time.perf_counter() - match_start) * 1000.0
                state.last_scan_ms = (time.perf_counter() - scan_start) * 1000.0
                return False

            text = str(item.get("text") or "")
            titles = item.get("titles") or []
            if not _match_exact_exam_title_in_text(
                text, config.exam_name, title_candidates=titles
            ):
                continue

            outcome.matched_exam = True
            state.last_exam_not_found_logged = False
            if not state.last_exam_found_logged:
                callbacks.on_log(f"Target examination found: {config.exam_name}.", "info")
                state.last_exam_found_logged = True

            idx = int(item.get("index", 0))
            badges = item.get("badges") or []
            buttons = item.get("buttons") or []
            bn_vis = bool(item.get("bookNowVisible", False))
            bn_en = bool(item.get("bookNowEnabled", False))
            dom_snip = str(item.get("domSnippet") or "")

            date_matched = _match_card_date(text, config)
            if not date_matched:
                card_status = _read_card_booking_status(text, badges=badges)
                _log_card_stage_diagnostics(
                    callbacks=callbacks,
                    state=state,
                    config=config,
                    card_count=card_count,
                    card_index=idx,
                    text=text,
                    badges=badges,
                    buttons=buttons,
                    date_matched=False,
                    target_time_found=None,
                    card_status=card_status,
                    book_now_visible=bn_vis,
                    book_now_enabled=bn_en,
                    rejection_reason=(
                        f"date mismatch (expected one of {config.date_candidates})"
                    ),
                    dom_snippet=dom_snip,
                )
                continue

            outcome.matched_exam_and_date = True
            target_time_found = _match_card_time(text, config)
            if target_time_found is None:
                card_status = _read_card_booking_status(text, badges=badges)
                _log_card_stage_diagnostics(
                    callbacks=callbacks,
                    state=state,
                    config=config,
                    card_count=card_count,
                    card_index=idx,
                    text=text,
                    badges=badges,
                    buttons=buttons,
                    date_matched=True,
                    target_time_found=None,
                    card_status=card_status,
                    book_now_visible=bn_vis,
                    book_now_enabled=bn_en,
                    rejection_reason="time mismatch (none of target_times matched)",
                    dom_snippet=dom_snip,
                )
                continue

            outcome.matched_slot_any_room = True
            if not _match_card_room(text, config):
                card_status = _read_card_booking_status(text, badges=badges)
                card_venue = _extract_card_venue(text) or "N/A"
                _log_card_stage_diagnostics(
                    callbacks=callbacks,
                    state=state,
                    config=config,
                    card_count=card_count,
                    card_index=idx,
                    text=text,
                    badges=badges,
                    buttons=buttons,
                    date_matched=True,
                    target_time_found=target_time_found,
                    card_status=card_status,
                    book_now_visible=bn_vis,
                    book_now_enabled=bn_en,
                    rejection_reason=(
                        f"room mismatch (expected {config.room_number}, "
                        f"found {card_venue})"
                    ),
                    dom_snippet=dom_snip,
                    room_matched=False,
                )
                continue

            if await _process_matched_target_card(
                page,
                cards.nth(idx),
                card_count,
                idx,
                text,
                target_time_found,
                config,
                state,
                outcome,
                callbacks,
                stop_event,
                match_start,
                badges=badges,
                buttons=buttons,
                book_now_visible=bn_vis,
                book_now_enabled=bn_en,
                dom_snippet=dom_snip,
            ):
                state.last_scan_ms = (time.perf_counter() - scan_start) * 1000.0
                return True
    else:
        for i in range(card_count):
            if stop_event.is_set():
                state.last_match_ms = (time.perf_counter() - match_start) * 1000.0
                state.last_scan_ms = (time.perf_counter() - scan_start) * 1000.0
                return False

            card = cards.nth(i)
            try:
                text = await card.inner_text()
            except Exception:
                continue

            if not await _card_matches_exact_title(card, text, config.exam_name):
                continue

            outcome.matched_exam = True
            state.last_exam_not_found_logged = False
            if not state.last_exam_found_logged:
                callbacks.on_log(f"Target examination found: {config.exam_name}.", "info")
                state.last_exam_found_logged = True

            date_matched = _match_card_date(text, config)
            if not date_matched:
                card_status = _read_card_booking_status(text)
                bn_vis, bn_en = await _probe_book_now_state(card)
                _log_card_stage_diagnostics(
                    callbacks=callbacks,
                    state=state,
                    config=config,
                    card_count=card_count,
                    card_index=i,
                    text=text,
                    badges=None,
                    buttons=None,
                    date_matched=False,
                    target_time_found=None,
                    card_status=card_status,
                    book_now_visible=bn_vis,
                    book_now_enabled=bn_en,
                    rejection_reason=(
                        f"date mismatch (expected one of {config.date_candidates})"
                    ),
                )
                continue

            outcome.matched_exam_and_date = True
            target_time_found = _match_card_time(text, config)
            if target_time_found is None:
                card_status = _read_card_booking_status(text)
                bn_vis, bn_en = await _probe_book_now_state(card)
                _log_card_stage_diagnostics(
                    callbacks=callbacks,
                    state=state,
                    config=config,
                    card_count=card_count,
                    card_index=i,
                    text=text,
                    badges=None,
                    buttons=None,
                    date_matched=True,
                    target_time_found=None,
                    card_status=card_status,
                    book_now_visible=bn_vis,
                    book_now_enabled=bn_en,
                    rejection_reason="time mismatch (none of target_times matched)",
                )
                continue

            outcome.matched_slot_any_room = True
            if not _match_card_room(text, config):
                card_status = _read_card_booking_status(text)
                card_venue = _extract_card_venue(text) or "N/A"
                bn_vis, bn_en = await _probe_book_now_state(card)
                _log_card_stage_diagnostics(
                    callbacks=callbacks,
                    state=state,
                    config=config,
                    card_count=card_count,
                    card_index=i,
                    text=text,
                    badges=None,
                    buttons=None,
                    date_matched=True,
                    target_time_found=target_time_found,
                    card_status=card_status,
                    book_now_visible=bn_vis,
                    book_now_enabled=bn_en,
                    rejection_reason=(
                        f"room mismatch (expected {config.room_number}, "
                        f"found {card_venue})"
                    ),
                    room_matched=False,
                )
                continue

            if await _process_matched_target_card(
                page,
                card,
                card_count,
                i,
                text,
                target_time_found,
                config,
                state,
                outcome,
                callbacks,
                stop_event,
                match_start,
            ):
                state.last_scan_ms = (time.perf_counter() - scan_start) * 1000.0
                return True

    state.last_match_ms = max(
        0.0, (time.perf_counter() - match_start) * 1000.0 - outcome.click_verify_ms
    )
    state.last_scan_ms = (time.perf_counter() - scan_start) * 1000.0

    if not outcome.matched_exam and snapshot is not None and not state.last_exam_not_found_logged:
        sample_titles = [
            re.sub(r"\s+", " ", (it.get("titles") or [it.get("text", "")])[0]).strip()[:60]
            for it in snapshot[:5]
            if (it.get("titles") or it.get("text"))
        ]
        if sample_titles:
            callbacks.on_log(
                f"Exam title diagnostic: cards_found={card_count} | "
                f"target=\"{config.exam_name}\" | sample_titles={sample_titles}",
                "info",
            )

    if state.checks in (1, 2) or state.checks % 25 == 0:
        callbacks.on_log(
            f"Timing breakdown (Check #{state.checks}, {card_count} cards): "
            f"reload={state.last_reload_ms:.1f}ms | "
            f"dom_wait={state.last_dom_wait_ms:.1f}ms | "
            f"snapshot={state.last_snapshot_ms:.1f}ms | "
            f"match={state.last_match_ms:.1f}ms | "
            f"wait={state.last_wait_ms:.1f}ms | "
            f"cycle={state.last_cycle_ms:.1f}ms.",
            "info",
        )

    specific_room = config.room_number if config.room_number != DEFAULT_ROOM else None

    if not outcome.handled_click_attempt:
        if outcome.matched_already_booked:
            callbacks.on_status(
                activity=(
                    f"Room {specific_room} already booked."
                    if specific_room
                    else "Already booked."
                ),
                booking_result=(
                    f"Room {specific_room} Already booked."
                    if specific_room
                    else "Already booked."
                ),
            )
        elif outcome.matched_booking_closed:
            callbacks.on_status(
                activity=(
                    f"Room {specific_room} Booking Closed"
                    if specific_room
                    else "Booking Closed"
                ),
                booking_result=(
                    f"Room {specific_room} Booking Closed"
                    if specific_room
                    else "Booking Closed"
                ),
            )
        elif outcome.matched_full:
            callbacks.on_status(
                activity=(
                    f"Room {specific_room} Full — waiting for opening or waitlist"
                    if specific_room
                    else "Slot status: Full — waiting for opening or waitlist"
                ),
                booking_result=(
                    f"Room {specific_room} Full" if specific_room else "Full"
                ),
            )
        elif outcome.matched_unavailable:
            callbacks.on_status(
                activity=(
                    f"Room {specific_room} found — waiting for Book Now / Waitlist button"
                    if specific_room
                    else "Target slot found — waiting for Book Now / Waitlist button"
                ),
                booking_result=(
                    f"Room {specific_room} unavailable."
                    if specific_room
                    else "Slot unavailable."
                ),
            )
        elif outcome.matched_slot_any_room and not outcome.matched_slot and specific_room:
            callbacks.on_status(
                activity=f"Selected room {specific_room} not found",
                booking_result=f"Room {specific_room} not found",
            )
            if not state.last_room_not_found_logged:
                callbacks.on_log(
                    f"Selected room not found: {config.exam_name} | "
                    f"{config.target_date} | {config.target_times[0]} | "
                    f"Room: {specific_room}. Will not book other rooms.",
                    "warning",
                )
                state.last_room_not_found_logged = True
        elif outcome.matched_exam_and_date and not outcome.matched_slot:
            callbacks.on_status(
                activity="Selected time slot not found",
                booking_result="Selected time slot not found",
            )
            if not state.last_time_not_found_logged:
                callbacks.on_log(
                    f"Selected time slot not found: {config.exam_name} | "
                    f"{config.target_date} | {config.target_times[0]}.",
                    "warning",
                )
                state.last_time_not_found_logged = True
        elif outcome.matched_exam and not outcome.matched_exam_and_date:
            callbacks.on_status(
                activity="Target examination found — selected date not found",
                booking_result="Slot unavailable.",
            )
            if not state.last_unavailable_logged:
                callbacks.on_log(
                    "Target date slot not currently available on page. Continuing checks...",
                    "info",
                )
                state.last_unavailable_logged = True
        elif not outcome.matched_exam:
            callbacks.on_status(
                activity="Examination not found",
                booking_result="Examination not found",
            )
            if not state.last_exam_not_found_logged:
                callbacks.on_log(
                    f"Examination not found: {config.exam_name}.",
                    "warning",
                )
                state.last_exam_not_found_logged = True

    return False


# =============================================
# MANUAL LOGIN WAIT
# =============================================

async def wait_for_manual_login(
    page,
    callbacks: BotCallbacks,
    stop_event: threading.Event,
    login_confirmed_event: threading.Event,
) -> bool:
    """
    Wait strictly until the student manually logs in inside Chrome and clicks
    'Login Completed – Start Monitoring' in the controller dashboard.
    Never stores credentials or bypasses authentication/CAPTCHA.
    """
    callbacks.on_log("Waiting for student login.", "warning")
    callbacks.on_status(
        phase="waiting_login",
        activity="Waiting for manual login",
        booking_result="Waiting for manual login",
    )

    while not stop_event.is_set():
        if page.is_closed():
            callbacks.on_log("Browser window was closed during login.", "warning")
            return False

        if login_confirmed_event.is_set():
            try:
                current_url = (page.url or "").lower()
                if "academicevents/event-booking" not in current_url:
                    await page.goto(URL, wait_until="domcontentloaded", timeout=15000)
            except Exception as exc:
                callbacks.on_log(f"Navigation warning after login confirm: {exc}", "warning")
            callbacks.on_log("Login completed manually.", "success")
            return True

        if not await sleep_with_stop(0.25, stop_event):
            return False

    return False


# =============================================
# MAIN CONTROLLER ENTRYPOINT
# =============================================

async def run_bot_async(
    config: BotConfig,
    callbacks: BotCallbacks,
    stop_event: threading.Event,
    login_confirmed_event: threading.Event,
    close_browser_event: threading.Event,
):
    playwright_instance = None
    browser = None
    keep_browser_open = False

    try:
        callbacks.on_status(
            phase="starting",
            activity="Opening Chrome browser",
            booking_result="Launching Browser",
        )

        playwright_instance = await async_playwright().start()
        browser = await playwright_instance.chromium.launch(headless=False)
        page = await browser.new_page()

        try:
            await page.goto(URL, wait_until="domcontentloaded", timeout=20000)
        except Exception as exc:
            callbacks.on_log(
                f"Initial page load warning: {exc}. You can still log in once Chrome loads.",
                "warning",
            )

        callbacks.on_log("Chrome opened.", "info")

        logged_in = await wait_for_manual_login(
            page, callbacks, stop_event, login_confirmed_event
        )
        if not logged_in or stop_event.is_set():
            callbacks.on_log("Bot stopped.", "info")
            callbacks.on_status(
                phase="stopped",
                activity="Bot stopped",
                booking_result="Bot stopped.",
            )
            return

        callbacks.on_log(
            f"Monitoring started. Target: {config.exam_name} | {config.target_date} | "
            f"{config.target_times[0]} | Room: {config.room_number} | "
            f"Interval: {config.checking_interval}s",
            "info",
        )
        callbacks.on_status(
            phase="monitoring",
            activity="Monitoring started",
            booking_result="Monitoring Active",
        )

        runtime_state = _MonitorRuntimeState()
        prev_cycle_start: Optional[float] = None

        while not stop_event.is_set():
            cycle_start = time.perf_counter()
            if prev_cycle_start is not None:
                runtime_state.last_cycle_ms = (cycle_start - prev_cycle_start) * 1000.0
            prev_cycle_start = cycle_start
            try:
                if page.is_closed():
                    callbacks.on_log("Chrome window was closed by user.", "warning")
                    callbacks.on_log("Bot stopped.", "info")
                    callbacks.on_status(
                        phase="stopped",
                        activity="Browser closed",
                        booking_result="Bot stopped.",
                    )
                    break

                success = await check_for_booking(
                    page, config, runtime_state, callbacks, stop_event
                )

                if success:
                    keep_browser_open = True
                    callbacks.on_log(
                        "Bot stopped. Chrome remains open so you can inspect your confirmed slot.",
                        "success",
                    )
                    callbacks.on_status(
                        phase="completed",
                        activity="Completed — Chrome remains open",
                    )
                    break

                check_elapsed_s = time.perf_counter() - cycle_start
                prev_reload_s = (
                    runtime_state.last_reload_ms + runtime_state.last_dom_wait_ms
                ) / 1000.0
                remaining_wait = max(
                    0.0, config.checking_interval - (prev_reload_s + check_elapsed_s)
                )
                wait_start = time.perf_counter()
                if not await sleep_with_stop(remaining_wait, stop_event):
                    break
                runtime_state.last_wait_ms = (time.perf_counter() - wait_start) * 1000.0

                # ---------------------------------
                # REFRESH PAGE (PRESERVED & TIMED)
                # ---------------------------------
                reload_start = time.perf_counter()
                reload_ms = 0.0
                dom_wait_ms = 0.0
                try:
                    await page.reload(
                        wait_until="commit",
                        timeout=10000,
                    )
                    reload_commit = time.perf_counter()
                    reload_ms = (reload_commit - reload_start) * 1000.0
                    if hasattr(page, "wait_for_load_state"):
                        await page.wait_for_load_state("domcontentloaded", timeout=10000)
                        dom_wait_ms = (time.perf_counter() - reload_commit) * 1000.0
                except Exception:
                    if not stop_event.is_set():
                        callbacks.on_log("Page refresh failed. Continuing...", "warning")
                finally:
                    runtime_state.last_reload_ms = reload_ms
                    runtime_state.last_dom_wait_ms = dom_wait_ms

            except Exception as exc:
                if stop_event.is_set():
                    break
                callbacks.on_log(f"Error occurred: {exc}. Continuing automatically...", "error")
                callbacks.on_status(error=str(exc))
                check_elapsed_s = time.perf_counter() - cycle_start
                remaining_wait = max(0.0, config.checking_interval - check_elapsed_s)
                if not await sleep_with_stop(remaining_wait, stop_event):
                    break

        if not keep_browser_open and stop_event.is_set():
            callbacks.on_log("Bot stopped.", "info")
            callbacks.on_status(
                phase="stopped",
                activity="Bot stopped",
                booking_result="Bot stopped.",
            )

        # Keep Chrome open after confirmed booking until user closes it or restarts
        if keep_browser_open:
            callbacks.on_status(browser_open=True)
            while not close_browser_event.is_set():
                if not browser.is_connected() or page.is_closed():
                    break
                await asyncio.sleep(0.3)

    except Exception as exc:
        callbacks.on_log(f"Error occurred: {exc}", "error")
        callbacks.on_status(
            phase="error",
            activity="Error occurred",
            booking_result="Automation error.",
            error=str(exc),
        )
    finally:
        callbacks.on_status(browser_open=False)
        if browser is not None:
            try:
                if browser.is_connected():
                    await browser.close()
            except Exception:
                pass
        if playwright_instance is not None:
            try:
                await playwright_instance.stop()
            except Exception:
                pass


# =============================================
# STANDALONE CLI FALLBACK
# =============================================

async def main():
    config = build_bot_config(DEFAULT_CONFIG)
    stop_event = threading.Event()
    login_confirmed_event = threading.Event()
    close_browser_event = threading.Event()

    def cli_log(msg: str, level: str = "info"):
        print(f"[{level.upper()}] {msg}", flush=True)

    # In standalone CLI mode, mimic the original ENTER trigger after login
    def _cli_wait_enter():
        try:
            input("Complete login in Chrome, then press ENTER to start monitoring...")
            login_confirmed_event.set()
        except EOFError:
            pass

    threading.Thread(target=_cli_wait_enter, daemon=True).start()
    callbacks = BotCallbacks(on_log=cli_log)
    await run_bot_async(
        config, callbacks, stop_event, login_confirmed_event, close_browser_event
    )


if __name__ == "__main__":
    asyncio.run(main())
