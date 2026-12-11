"""Notification wording in English and Greek.

Short and specific, like the best apps: the title says what happened, the body says the details
that matter (where, when, what to do). Times are shown in the venue's or league's time zone, the
way the app shows them, with "today" and "tomorrow" when that is clearer than a date.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from app.modules.notifications.catalog import NotificationType as T
from app.modules.notifications.policy import zone

Locale = Literal["en", "el"]

_EN_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_EN_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_EL_DAYS = ("Δευ", "Τρί", "Τετ", "Πέμ", "Παρ", "Σάβ", "Κυρ")
_EL_MONTHS = ("Ιαν", "Φεβ", "Μαρ", "Απρ", "Μαΐ", "Ιουν", "Ιουλ", "Αυγ", "Σεπ", "Οκτ", "Νοε", "Δεκ")

_PROVIDERS = {"google": "Google", "facebook": "Facebook"}


@dataclass(frozen=True)
class Rendered:
    title: str
    body: str
    link: str


def when(iso: str | None, tz_name: str | None, locale: Locale, now: datetime) -> str:
    """'Today 19:00', 'Tomorrow 09:30' or 'Sat 12 Dec, 19:00' (Greek: 'Σήμερα 19:00'...)."""
    if not iso:
        return "Ώρα προς ανακοίνωση" if locale == "el" else "Time to be announced"
    tz = zone(tz_name)
    local = datetime.fromisoformat(iso).astimezone(tz)
    days = (local.date() - now.astimezone(tz).date()).days
    clock = f"{local:%H:%M}"
    if days == 0:
        return f"{'Σήμερα' if locale == 'el' else 'Today'} {clock}"
    if days == 1:
        return f"{'Αύριο' if locale == 'el' else 'Tomorrow'} {clock}"
    weekdays, months = (_EL_DAYS, _EL_MONTHS) if locale == "el" else (_EN_DAYS, _EN_MONTHS)
    return f"{weekdays[local.weekday()]} {local.day} {months[local.month - 1]}, {clock}"


def _clock(iso: str, tz_name: str | None) -> str:
    return f"{datetime.fromisoformat(iso).astimezone(zone(tz_name)):%H:%M}"


def _place(d: dict[str, Any]) -> str:
    return f"{d['field']} · {d['venue']}"


def _first(name: str) -> str:
    return (name or "").split(" ")[0]


def _score(item: dict[str, Any]) -> str:
    return f"{item['home']} {item['home_score']}–{item['away_score']} {item['away']}"


# --- One renderer per type ----------------------------------------------------------------------


def _booking_confirmed(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    at = when(d["start"], d["tz"], lc, now)
    if lc == "el":
        return "Η κράτηση επιβεβαιώθηκε", f"{_place(d)} · {at}. Κωδικός {d['reference']}."
    return "Booking confirmed", f"{_place(d)} · {at}. Reference {d['reference']}."


def _booking_cancelled(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    at = when(d["start"], d["tz"], lc, now)
    reason = d.get("reason")
    by_platform = bool(d.get("by_platform"))
    if lc == "el":
        body = (
            f"Η υποστήριξη του SportSpot ακύρωσε την κράτησή σου στο {d['venue']} ({d['field']}, {at})."
            if by_platform
            else f"Το {d['venue']} ακύρωσε την κράτησή σου ({d['field']}, {at})."
        )
        if reason:
            body += f" Λόγος: {reason}."
        if d.get("refunded"):
            body += " Τα χρήματα επιστρέφονται στην κάρτα σου."
        return "Η κράτησή σου ακυρώθηκε", body
    body = (
        f"SportSpot support cancelled your booking at {d['venue']} ({d['field']}, {at})."
        if by_platform
        else f"{d['venue']} cancelled your booking ({d['field']}, {at})."
    )
    if reason:
        body += f" Reason: {reason}."
    if d.get("refunded"):
        body += " Your payment is being refunded to your card."
    return "Your booking was cancelled", body


def _reminder_day(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    at = when(d["start"], d["tz"], lc, now)  # "Tomorrow 19:00" (or "Today" if held by quiet hours)
    hours = d.get("cancel_hours")
    if lc == "el":
        note = f" Δωρεάν ακύρωση έως {hours} ώρες πριν." if hours else ""
        return f"Το παιχνίδι σου: {at}", f"{_place(d)}.{note}"
    note = f" Free cancellation up to {hours}h before." if hours else ""
    return f"Your game: {at}", f"{_place(d)}.{note}"


def _reminder_soon(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    clock = _clock(d["start"], d["tz"])
    if lc == "el":
        return f"Το παιχνίδι σου ξεκινά στις {clock}", f"{_place(d)}. Πάτα για οδηγίες και στοιχεία επικοινωνίας."
    return f"Your game starts at {clock}", f"{_place(d)}. Tap for directions and the venue's contact."


def _review_prompt(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    if lc == "el":
        return (
            f"Πώς ήταν το παιχνίδι στο {d['venue']};",
            "Βαθμολόγησε το γήπεδο και βοήθησε άλλους παίκτες να διαλέξουν.",
        )
    return f"How was your game at {d['venue']}?", "Rate the venue and help other players choose."


def _review_reply(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    if lc == "el":
        return f"Το {d['venue']} απάντησε στην κριτική σου", d.get("excerpt") or "Πάτα για να τη διαβάσεις."
    return f"{d['venue']} replied to your review", d.get("excerpt") or "Tap to read it."


def _items(d: dict[str, Any]) -> list[dict[str, Any]]:
    """Batched types keep their entries in ``items``; older single-entry rows are the entry itself."""
    items = d.get("items")
    return items if isinstance(items, list) and items else [d]


def _listing(parts: list[str], lc: Locale, limit: int = 3) -> str:
    """'A, B and C' / 'A, B and 2 more' (Greek: 'A, B και άλλες 2')."""
    shown, rest = parts[:limit], len(parts) - limit
    if rest > 0:
        return ", ".join(shown) + (f" και άλλες {rest}" if lc == "el" else f" and {rest} more")
    if len(shown) == 1:
        return shown[0]
    return ", ".join(shown[:-1]) + (" και " if lc == "el" else " and ") + shown[-1]


def _venue_new_booking(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    items = sorted(_items(d), key=lambda i: i["start"])
    if len(items) > 1:
        slots = [f"{when(i['start'], i['tz'], lc, now)} ({i['field']})" for i in items]
        if lc == "el":
            return f"{len(items)} νέες κρατήσεις · {d['venue']}", _listing(slots, lc)
        return f"{len(items)} new bookings · {d['venue']}", _listing(slots, lc)
    b = items[0]
    at = when(b["start"], b["tz"], lc, now)
    paid = b.get("paid_online")
    if lc == "el":
        pay = "πληρωμένη με κάρτα" if paid else "πληρωμή στο γήπεδο"
        return f"Νέα κράτηση · {b['field']}", f"{b['customer']} · {at} · {b['price']} ({pay})"
    pay = "paid by card" if paid else "pay at the venue"
    return f"New booking · {b['field']}", f"{b['customer']} · {at} · {b['price']} ({pay})"


def _venue_booking_cancelled(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    items = sorted(_items(d), key=lambda i: i["start"])
    if len(items) > 1:
        slots = [f"{when(i['start'], i['tz'], lc, now)} ({i['field']})" for i in items]
        if lc == "el":
            return f"{len(items)} ακυρώσεις · {d['venue']}", f"Ξανά διαθέσιμες: {_listing(slots, lc)}"
        return f"{len(items)} bookings cancelled · {d['venue']}", f"Free again: {_listing(slots, lc)}"
    b = items[0]
    at = when(b["start"], b["tz"], lc, now)
    if lc == "el":
        return f"Ακύρωση κράτησης · {b['field']}", f"Ο/Η {b['customer']} ακύρωσε για {at}. Η ώρα είναι πάλι διαθέσιμη."
    return f"Booking cancelled · {b['field']}", f"{b['customer']} cancelled {at}. The slot is free again."


def _venue_payouts_ready(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    if lc == "el":
        return "Οι πληρωμές με κάρτα ενεργοποιήθηκαν", f"Οι παίκτες μπορούν πλέον να πληρώνουν online στο {d['venue']}."
    return "Card payments are live", f"Players can now pay online when they book {d['venue']}."


def _stars(rating: int) -> str:
    return "★" * rating + "☆" * (5 - rating)


def _venue_new_review(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    items = _items(d)
    if len(items) > 1:
        average = sum(int(i["rating"]) for i in items) / len(items)
        if lc == "el":
            return (
                f"{len(items)} νέες κριτικές για το {d['venue']}",
                f"Μέσος όρος {average:.1f} ★. Πάτα για να απαντήσεις.",
            )
        return f"{len(items)} new reviews for {d['venue']}", f"Average {average:.1f} ★. Tap to read and reply."
    r = items[0]
    excerpt = r.get("excerpt")
    stars = _stars(int(r["rating"]))
    if lc == "el":
        return f"Νέα κριτική για το {d['venue']}", f"{stars} από {r['author']}" + (f": «{excerpt}»" if excerpt else "")
    return f"New review for {d['venue']}", f"{stars} from {r['author']}" + (f": “{excerpt}”" if excerpt else "")


def _venue_weekly_summary(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    change = d.get("revenue_change")
    trend = f" ({change:+d}%)" if isinstance(change, int) and change != 0 else ""
    collect = d.get("to_collect")
    if lc == "el":
        body = f"{d['bookings']} κρατήσεις · {d['revenue']}{trend} · {d['occupancy']}% πληρότητα."
        if collect:
            body += f" {collect} μένουν να εισπραχθούν."
        return f"Η εβδομάδα σου στο {d['venue']}", body
    body = f"{d['bookings']} bookings · {d['revenue']}{trend} · {d['occupancy']}% full."
    if collect:
        body += f" {collect} still to collect."
    return f"Your week at {d['venue']}", body


def _deal_nearby(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    off = f"{d['percent']}%" if d.get("percent") else d.get("amount", "")
    when_text = d.get("when_el" if lc == "el" else "when_en") or ""
    if lc == "el":
        title = f"Προσφορά στο {d['venue']}: -{off}"
        return title, f"{d['name']}" + (f" · {when_text}" if when_text else "") + ". Πάτα για να κλείσεις."
    return f"Deal at {d['venue']}: {off} off", f"{d['name']}" + (
        f" · {when_text}" if when_text else ""
    ) + ". Tap to book."


def _league_fixtures(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    if d.get("updated"):
        if lc == "el":
            return f"{d['league']}: το πρόγραμμα άλλαξε", "Δες τις νέες ημερομηνίες των αγώνων."
        return f"{d['league']}: fixtures updated", "See the new match dates."
    if lc == "el":
        return f"{d['league']}: νέο πρόγραμμα αγώνων", "Δες πότε και πού παίζει η ομάδα σου."
    return f"{d['league']}: new fixtures", "See when and where your team plays."


def _match_changed(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    items: list[dict[str, Any]] = d["items"]
    if len(items) > 1:
        if lc == "el":
            return f"{d['league']}: αλλαγές σε {len(items)} αγώνες", "Πάτα για να δεις το νέο πρόγραμμα."
        return f"{d['league']}: {len(items)} matches changed", "Tap to see the updated fixtures."
    item = items[0]
    teams = f"{item['home']} – {item['away']}"
    status = item.get("status")
    if status == "postponed":
        return (f"Αναβολή: {teams}", d["league"]) if lc == "el" else (f"Postponed: {teams}", d["league"])
    if status == "cancelled":
        return (f"Ακύρωση: {teams}", d["league"]) if lc == "el" else (f"Cancelled: {teams}", d["league"])
    at = when(item.get("kickoff"), d.get("tz"), lc, now)
    where = f" · {item['location']}" if item.get("location") else ""
    if lc == "el":
        return f"Νέα ώρα: {teams}", f"{at}{where} · {d['league']}"
    return f"New time: {teams}", f"{at}{where} · {d['league']}"


def _match_reminder(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    clock = _clock(d["kickoff"], d.get("tz"))
    where = f" · {d['location']}" if d.get("location") else ""
    if lc == "el":
        return f"Ημέρα αγώνα: {d['home']} – {d['away']}", f"Σέντρα στις {clock}{where} · {d['league']}"
    return f"Match day: {d['home']} vs {d['away']}", f"Kick-off {clock}{where} · {d['league']}"


def _match_results(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    items: list[dict[str, Any]] = d["items"]
    if len(items) == 1:
        item = items[0]
        if item.get("corrected"):
            if lc == "el":
                return f"Διόρθωση αποτελέσματος: {_score(item)}", d["league"]
            return f"Result corrected: {_score(item)}", d["league"]
        return (f"Τελικό: {_score(item)}", d["league"]) if lc == "el" else (f"Full time: {_score(item)}", d["league"])
    lines = ", ".join(_score(i) for i in items[:3]) + ("…" if len(items) > 3 else "")
    if lc == "el":
        return f"{d['league']}: {len(items)} νέα αποτελέσματα", lines
    return f"{d['league']}: {len(items)} new results", lines


_ROLE_INVITES: dict[str, dict[Locale, tuple[str, str]]] = {
    "member": {
        "en": ("You're invited to {league}", "{by} invited you to the league. Tap to answer."),
        "el": ("Πρόσκληση στο {league}", "{by} σε προσκαλεί στο πρωτάθλημα. Πάτα για να απαντήσεις."),
    },
    "coordinator": {
        "en": ("Coordinate {league}?", "{by} asks you to help run the league: teams, fixtures and results."),
        "el": ("Συντονιστής στο {league};", "{by} σου ζητά να βοηθήσεις: ομάδες, πρόγραμμα και αποτελέσματα."),
    },
    "main": {
        "en": ("Become main coordinator of {league}?", "{by} asks you to run the league with full rights."),
        "el": ("Κύριος συντονιστής στο {league};", "{by} σου ζητά να αναλάβεις το πρωτάθλημα με όλα τα δικαιώματα."),
    },
}


def _league_invite(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    role = d.get("role") or "member"
    title, body = _ROLE_INVITES.get(role, _ROLE_INVITES["member"])[lc]
    if not d.get("by"):  # the league lost its last main coordinator
        body = (
            "Το πρωτάθλημα έμεινε χωρίς κύριο συντονιστή. Πάτα για να το αναλάβεις."
            if lc == "el"
            else "The league has no main coordinator any more. Tap to take over."
        )
    return title.format(league=d["league"]), body.format(by=d.get("by") or "")


def _league_coordinator_left(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    if lc == "el":
        return f"{d['league']}: αποχώρηση κύριου συντονιστή", f"Ο λογαριασμός του/της {d['name']} διαγράφηκε."
    return f"{d['league']}: a main coordinator left", f"{d['name']} deleted their account."


def _league_removed(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    if lc == "el":
        body = (
            "Μπορείς ακόμη να το βρεις και να το παρακολουθείς από την Ανακάλυψη."
            if d.get("public")
            else "Δεν θα το βλέπεις πλέον, εκτός αν σε προσκαλέσουν ξανά."
        )
        return f"Αφαιρέθηκες από το {d['league']}", body
    body = (
        "You can still find it and follow it in Discover."
        if d.get("public")
        else "You won't see it any more unless you're invited again."
    )
    return f"You were removed from {d['league']}", body


def _league_role_removed(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    if lc == "el":
        return (
            f"Δεν είσαι πλέον συντονιστής στο {d['league']}",
            f"{d['by']} σε έκανε απλό μέλος. Βλέπεις ακόμη το πρωτάθλημα.",
        )
    return (
        f"You're no longer a coordinator of {d['league']}",
        f"{d['by']} made you a member. You can still see the league.",
    )


_COORDINATOR_CHANGES: dict[str, dict[Locale, str]] = {
    "joined:coordinator": {"en": "{name} is now a coordinator", "el": "{name}: νέος/νέα συντονιστής"},
    "joined:main": {"en": "{name} is now a main coordinator", "el": "{name}: νέος/νέα κύριος συντονιστής"},
    "stepped_down:coordinator": {
        "en": "{name} stepped down to coordinator",
        "el": "{name}: παραιτήθηκε σε απλό συντονιστή",
    },
    "stepped_down:member": {"en": "{name} stepped down as coordinator", "el": "{name}: παραιτήθηκε από συντονιστής"},
    "left:main": {"en": "{name} left the league", "el": "{name}: αποχώρησε από το πρωτάθλημα"},
    "left:coordinator": {"en": "{name} left the league", "el": "{name}: αποχώρησε από το πρωτάθλημα"},
}


def _coordinator_line(item: dict[str, Any], lc: Locale) -> str:
    key = f"{item.get('change')}:{item.get('role')}"
    template = _COORDINATOR_CHANGES.get(key, _COORDINATOR_CHANGES["left:coordinator"])[lc]
    return template.format(name=item.get("name", ""))


def _league_coordinators(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    items: list[dict[str, Any]] = d.get("items") or []
    lines = [_coordinator_line(i, lc) for i in items[:3]]
    body = " · ".join(lines) + ("…" if len(items) > 3 else "")
    if len(items) > 1:
        title = f"{d['league']}: αλλαγές συντονιστών" if lc == "el" else f"{d['league']}: coordinator changes"
        return title, body
    return d["league"], body


def _league_join_request(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    items: list[dict[str, Any]] = d["items"]
    if len(items) > 1:
        teams = ", ".join(i["team"] for i in items[:3]) + ("…" if len(items) > 3 else "")
        if lc == "el":
            return f"{d['league']}: {len(items)} αιτήματα συμμετοχής", teams
        return f"{d['league']}: {len(items)} join requests", teams
    item = items[0]
    if lc == "el":
        return f"Η ομάδα {item['team']} θέλει να μπει", f"{item['by']} ζητά συμμετοχή στο {d['league']}."
    return f"{item['team']} asks to join", f"{item['by']} wants to enter {d['league']}."


def _league_join_answered(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    if d.get("approved"):
        if lc == "el":
            return f"Η ομάδα {d['team']} μπήκε στο {d['league']}", "Πρόσθεσε τους παίκτες σου και δες το πρόγραμμα."
        return f"{d['team']} is in {d['league']}", "Add your players and check the fixtures."
    reason = d.get("reason")
    if lc == "el":
        return f"Το αίτημα για το {d['league']} δεν έγινε δεκτό", reason or "Ο διοργανωτής δεν έδωσε λόγο."
    return f"Your request to join {d['league']} was declined", reason or "The organizer didn't give a reason."


def _new_sign_in(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    device = d.get("device") or ("άγνωστη συσκευή" if lc == "el" else "an unknown device")
    if lc == "el":
        return (
            "Νέα σύνδεση στον λογαριασμό σου",
            f"Συνδέθηκες από {device}. Δεν ήσουν εσύ; Πάτα για να την τερματίσεις.",
        )
    return "New sign-in to your account", f"Signed in on {device}. Wasn't you? Tap to sign it out."


_SECURITY: dict[str, dict[Locale, str]] = {
    "password_changed": {"en": "Your password was changed", "el": "Ο κωδικός σου άλλαξε"},
    "password_set": {"en": "A password was added to your account", "el": "Προστέθηκε κωδικός στον λογαριασμό σου"},
    "email_changed": {"en": "Your account email was changed", "el": "Το email του λογαριασμού σου άλλαξε"},
    "provider_linked": {"en": "{detail} sign-in was connected", "el": "Συνδέθηκε η σύνδεση με {detail}"},
    "provider_unlinked": {"en": "{detail} sign-in was disconnected", "el": "Αποσυνδέθηκε η σύνδεση με {detail}"},
}


def _security(d: dict[str, Any], lc: Locale, now: datetime) -> tuple[str, str]:
    detail = _PROVIDERS.get(d.get("detail", ""), d.get("detail", ""))
    title = _SECURITY[d["event"]][lc].format(detail=detail)
    if lc == "el":
        return title, "Αν δεν ήσουν εσύ, άλλαξε αμέσως τον κωδικό σου και αποσύνδεσε τις άλλες συσκευές."
    return title, "If this wasn't you, reset your password now and sign out your other devices."


_RENDERERS: dict[T, Callable[[dict[str, Any], Locale, datetime], tuple[str, str]]] = {
    T.BOOKING_CONFIRMED: _booking_confirmed,
    T.BOOKING_CANCELLED: _booking_cancelled,
    T.BOOKING_REMINDER_DAY: _reminder_day,
    T.BOOKING_REMINDER_SOON: _reminder_soon,
    T.REVIEW_PROMPT: _review_prompt,
    T.REVIEW_REPLY: _review_reply,
    T.VENUE_NEW_BOOKING: _venue_new_booking,
    T.VENUE_BOOKING_CANCELLED: _venue_booking_cancelled,
    T.VENUE_PAYOUTS_READY: _venue_payouts_ready,
    T.VENUE_NEW_REVIEW: _venue_new_review,
    T.VENUE_WEEKLY_SUMMARY: _venue_weekly_summary,
    T.LEAGUE_FIXTURES: _league_fixtures,
    T.MATCH_CHANGED: _match_changed,
    T.MATCH_REMINDER: _match_reminder,
    T.MATCH_RESULTS: _match_results,
    T.LEAGUE_INVITE: _league_invite,
    T.LEAGUE_JOIN_REQUEST: _league_join_request,
    T.LEAGUE_JOIN_ANSWERED: _league_join_answered,
    T.LEAGUE_COORDINATOR_LEFT: _league_coordinator_left,
    T.LEAGUE_REMOVED: _league_removed,
    T.LEAGUE_ROLE_REMOVED: _league_role_removed,
    T.LEAGUE_COORDINATORS: _league_coordinators,
    T.NEW_SIGN_IN: _new_sign_in,
    T.SECURITY: _security,
    T.DEAL_NEARBY: _deal_nearby,
}


def link_for(kind: T, d: dict[str, Any]) -> str:
    """In-app destination. The app maps these to screens; they are never exported as intents."""
    match kind:
        case T.BOOKING_CONFIRMED | T.BOOKING_CANCELLED | T.BOOKING_REMINDER_DAY | T.BOOKING_REMINDER_SOON:
            return f"sportspot://bookings/{d['booking_id']}"
        case T.REVIEW_PROMPT:
            return f"sportspot://venues/{d['company_id']}/reviews?write=1"
        case T.REVIEW_REPLY:
            return f"sportspot://venues/{d['company_id']}/reviews"
        case T.VENUE_NEW_BOOKING | T.VENUE_BOOKING_CANCELLED:
            items = _items(d)
            if len(items) == 1:
                return f"sportspot://owner/bookings/{items[0]['booking_id']}"
            return "sportspot://owner/bookings"
        case T.VENUE_PAYOUTS_READY:
            return f"sportspot://owner/venues/{d['company_id']}/edit"
        case T.VENUE_NEW_REVIEW:
            return f"sportspot://owner/venues/{d['company_id']}/reviews"
        case T.DEAL_NEARBY:
            return f"sportspot://venues/{d['company_id']}"
        case T.VENUE_WEEKLY_SUMMARY:
            return f"sportspot://owner/insights?company={d['company_id']}&period=week&date={d['week_start']}"
        case T.MATCH_REMINDER:
            return f"sportspot://matches/{d['match_id']}"
        case T.MATCH_CHANGED | T.MATCH_RESULTS:
            items = d.get("items") or []
            if len(items) == 1:
                return f"sportspot://matches/{items[0]['match_id']}"
            return f"sportspot://leagues/{d['league_id']}"
        case T.LEAGUE_FIXTURES | T.LEAGUE_JOIN_ANSWERED | T.LEAGUE_COORDINATOR_LEFT | T.LEAGUE_ROLE_REMOVED:
            return f"sportspot://leagues/{d['league_id']}"
        case T.LEAGUE_COORDINATORS:
            return f"sportspot://leagues/{d['league_id']}/members"
        case T.LEAGUE_REMOVED:
            # A private league can't be opened any more: go to the list instead.
            return f"sportspot://leagues/{d['league_id']}" if d.get("public") else "sportspot://leagues"
        case T.LEAGUE_INVITE:
            return "sportspot://leagues/invitations"
        case T.LEAGUE_JOIN_REQUEST:
            return f"sportspot://leagues/{d['league_id']}/requests"
        case T.NEW_SIGN_IN | T.SECURITY:
            return "sportspot://account/security"
    return "sportspot://notifications"


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def render(kind: T, data: dict[str, Any], locale: str, now: datetime) -> Rendered:
    lc: Locale = "el" if locale == "el" else "en"
    title, body = _RENDERERS[kind](data, lc, now)
    return Rendered(title=_clip(title, 200), body=_clip(body, 600), link=link_for(kind, data))
