"""Emails sent because of admin actions.

To admins (English): invitations, sign-in resets and sign-in notices.
To app users (their language): account and venue suspensions, removed reviews and leagues.
Every email goes through the transactional outbox, so a rolled-back action sends nothing.
"""

from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.email import queue_email
from app.core.email.layout import EmailContent, render_html, render_text
from app.modules.admin.models import AdminAccount
from app.modules.users.models import User

Locale = Literal["en", "el"]


def _send(session: AsyncSession, to: str | None, content: EmailContent) -> None:
    if to:
        queue_email(session, to, content.subject, render_text(content), render_html(content))


def _locale(user: User) -> Locale:
    return "el" if user.locale == "el" else "en"


def _first_name(name: str) -> str:
    return name.split(" ")[0] if name else ""


def _greeting(user: User) -> str:
    name = _first_name(user.full_name)
    return f"Γεια σου {name}," if _locale(user) == "el" else f"Hi {name},"


def setup_link(token: str) -> str:
    # The token travels in the fragment (#), which browsers never send to servers or proxies, so it
    # can't end up in access logs.
    return f"{get_settings().admin_origin.rstrip('/')}/setup#token={token}"


# --- Admins -----------------------------------------------------------------------------------------


def admin_invitation(session: AsyncSession, admin: AdminAccount, token: str, invited_by: AdminAccount) -> None:
    hours = get_settings().admin_setup_link_hours
    _send(
        session,
        admin.email,
        EmailContent(
            subject="SportSpot admin: you're invited",
            heading="Set up your admin account",
            paragraphs=[
                f"Hi {_first_name(admin.full_name)},",
                f"{invited_by.full_name} invited you to the SportSpot admin console. Open this link to choose a "
                f"password and add the account to an authenticator app (Google Authenticator, 1Password, Authy...):",
                setup_link(token),
                f"The link works once and expires in {hours} hours. Don't forward it.",
            ],
        ),
    )


def admin_sign_in_reset(session: AsyncSession, admin: AdminAccount, token: str) -> None:
    hours = get_settings().admin_setup_link_hours
    _send(
        session,
        admin.email,
        EmailContent(
            subject="SportSpot admin: set up your sign-in again",
            heading="Your sign-in was reset",
            paragraphs=[
                f"Hi {_first_name(admin.full_name)},",
                "A super admin reset your password and authenticator. Every session was signed out. "
                "Open this link to set them up again:",
                setup_link(token),
                f"The link works once and expires in {hours} hours.",
            ],
        ),
    )


def admin_signed_in(session: AsyncSession, admin: AdminAccount, ip: str, user_agent: str | None) -> None:
    _send(
        session,
        admin.email,
        EmailContent(
            subject="SportSpot admin: new sign-in",
            heading="New sign-in to the admin console",
            paragraphs=[
                f"Hi {_first_name(admin.full_name)},",
                f"Your admin account just signed in from {ip} ({(user_agent or 'unknown browser')[:120]}).",
                "If this wasn't you, tell another super admin right away so they can reset your sign-in.",
            ],
        ),
    )


# --- App users --------------------------------------------------------------------------------------

_SUSPENDED = {
    "en": (
        "Your SportSpot account was suspended",
        "Your account was suspended by the SportSpot team and you can't sign in for now.",
        "Reason: {reason}",
        "If you think this is a mistake, reply to this email.",
    ),
    "el": (
        "Ο λογαριασμός σου στο SportSpot ανεστάλη",
        "Ο λογαριασμός σου ανεστάλη από την ομάδα του SportSpot και δεν μπορείς να συνδεθείς προς το παρόν.",
        "Λόγος: {reason}",
        "Αν πιστεύεις ότι έγινε λάθος, απάντησε σε αυτό το email.",
    ),
}

_REINSTATED = {
    "en": ("Your SportSpot account is active again", "You can sign in to SportSpot again. Welcome back!"),
    "el": (
        "Ο λογαριασμός σου στο SportSpot είναι ξανά ενεργός",
        "Μπορείς ξανά να συνδεθείς στο SportSpot. Καλώς ήρθες πίσω!",
    ),
}


def user_suspended(session: AsyncSession, user: User, reason: str) -> None:
    heading, body, reason_line, appeal = _SUSPENDED[_locale(user)]
    _send(
        session,
        user.email,
        EmailContent(
            subject=heading,
            heading=heading,
            paragraphs=[_greeting(user), body, reason_line.format(reason=reason), appeal],
        ),
    )


def user_reinstated(session: AsyncSession, user: User) -> None:
    heading, body = _REINSTATED[_locale(user)]
    _send(session, user.email, EmailContent(subject=heading, heading=heading, paragraphs=[_greeting(user), body]))


def venue_suspended(session: AsyncSession, owner: User, venue: str, reason: str, cancelled: int) -> None:
    if _locale(owner) == "el":
        heading = f"Το {venue} ανεστάλη"
        paragraphs = [
            _greeting(owner),
            f"Η ομάδα του SportSpot ανέστειλε το {venue}. Δεν εμφανίζεται πια στους παίκτες και δεν δέχεται κρατήσεις.",
            f"Λόγος: {reason}",
        ]
        if cancelled:
            paragraphs.append(f"Ακυρώθηκαν {cancelled} επερχόμενες κρατήσεις και οι παίκτες ενημερώθηκαν.")
        paragraphs.append("Για ερωτήσεις, απάντησε σε αυτό το email.")
    else:
        heading = f"{venue} was suspended"
        paragraphs = [
            _greeting(owner),
            f"The SportSpot team suspended {venue}. Players no longer see it and it can't take bookings.",
            f"Reason: {reason}",
        ]
        if cancelled:
            paragraphs.append(f"{cancelled} upcoming bookings were cancelled and the players were told.")
        paragraphs.append("If you have questions, reply to this email.")
    _send(session, owner.email, EmailContent(subject=heading, heading=heading, paragraphs=paragraphs))


def venue_reinstated(session: AsyncSession, owner: User, venue: str, visible: bool) -> None:
    if _locale(owner) == "el":
        heading = f"Το {venue} δεν είναι πια σε αναστολή"
        body = (
            "Εμφανίζεται ξανά στους παίκτες."
            if visible
            else "Μπορείς να το εμφανίσεις ξανά από την εφαρμογή, όταν θέλεις."
        )
    else:
        heading = f"{venue} is no longer suspended"
        body = (
            "Players can see it again."
            if visible
            else "You can show it to players again from the app when you're ready."
        )
    _send(session, owner.email, EmailContent(subject=heading, heading=heading, paragraphs=[_greeting(owner), body]))


def review_removed(session: AsyncSession, author: User, venue: str, reason: str) -> None:
    if _locale(author) == "el":
        heading = "Η κριτική σου αφαιρέθηκε"
        paragraphs = [
            _greeting(author),
            f"Η κριτική σου για το {venue} αφαιρέθηκε γιατί δεν τηρεί τους κανόνες του SportSpot.",
            f"Λόγος: {reason}",
        ]
    else:
        heading = "Your review was removed"
        paragraphs = [
            _greeting(author),
            f"Your review of {venue} was removed because it breaks SportSpot's rules.",
            f"Reason: {reason}",
        ]
    _send(session, author.email, EmailContent(subject=heading, heading=heading, paragraphs=paragraphs))


def reply_removed(session: AsyncSession, owner: User, venue: str, reason: str) -> None:
    if _locale(owner) == "el":
        heading = "Η απάντησή σου σε κριτική αφαιρέθηκε"
        paragraphs = [
            _greeting(owner),
            f"Μια απάντηση του {venue} σε κριτική αφαιρέθηκε γιατί δεν τηρεί τους κανόνες του SportSpot.",
            f"Λόγος: {reason}",
        ]
    else:
        heading = "Your reply to a review was removed"
        paragraphs = [
            _greeting(owner),
            f"A reply from {venue} to a review was removed because it breaks SportSpot's rules.",
            f"Reason: {reason}",
        ]
    _send(session, owner.email, EmailContent(subject=heading, heading=heading, paragraphs=paragraphs))


def league_removed(session: AsyncSession, coordinator: User, league: str, reason: str) -> None:
    if _locale(coordinator) == "el":
        heading = f"Η διοργάνωση {league} αφαιρέθηκε"
        paragraphs = [
            _greeting(coordinator),
            f"Η ομάδα του SportSpot αφαίρεσε τη διοργάνωση {league}, που συντονίζεις.",
            f"Λόγος: {reason}",
        ]
    else:
        heading = f"The league {league} was removed"
        paragraphs = [
            _greeting(coordinator),
            f"The SportSpot team removed {league}, a league you coordinate.",
            f"Reason: {reason}",
        ]
    _send(session, coordinator.email, EmailContent(subject=heading, heading=heading, paragraphs=paragraphs))
