"""Account emails (English and Greek), queued in the transactional outbox.

Codes are never put in links or subjects (subjects show up in notification previews and logs).
"""

from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.email import queue_email
from app.core.email.layout import EmailContent, render_html, render_text
from app.modules.users.models import User

Locale = Literal["en", "el"]

_PROVIDER_NAMES = {"google": "Google", "facebook": "Facebook"}


def _send(session: AsyncSession, to: str, content: EmailContent) -> None:
    queue_email(session, to, content.subject, render_text(content), render_html(content))


def _locale(user: User) -> Locale:
    return "el" if user.locale == "el" else "en"


def _first_name(user: User) -> str:
    return user.full_name.split(" ")[0] if user.full_name else ""


def _not_you(locale: Locale) -> str:
    if locale == "el":
        return "Αν δεν το ζήτησες εσύ, αγνόησε αυτό το email. Ο λογαριασμός σου είναι ασφαλής."
    return "If you didn't ask for this, you can ignore this email. Your account is safe."


def _security_footer(locale: Locale) -> str:
    if locale == "el":
        return (
            "Αν δεν ήσουν εσύ, άλλαξε αμέσως τον κωδικό σου από την εφαρμογή (Ξέχασα τον κωδικό) "
            "και αποσύνδεσε όλες τις συσκευές από τις Ρυθμίσεις ασφαλείας."
        )
    return (
        "If this wasn't you, reset your password right away from the app (Forgot password) "
        "and sign out all devices from Security settings."
    )


def verification_code(session: AsyncSession, user: User, code: str, ttl_minutes: int) -> None:
    locale = _locale(user)
    hours = max(1, ttl_minutes // 60)
    if locale == "el":
        content = EmailContent(
            subject="Επιβεβαίωσε το email σου στο SportSpot",
            heading="Επιβεβαίωσε το email σου",
            paragraphs=[f"Γεια σου {_first_name(user)}, βάλε αυτόν τον κωδικό στην εφαρμογή:"],
            code=code,
            code_hint=f"Ισχύει για {hours} ώρες.",
            footer=[_not_you(locale)],
        )
    else:
        content = EmailContent(
            subject="Confirm your SportSpot email",
            heading="Confirm your email",
            paragraphs=[f"Hi {_first_name(user)}, enter this code in the app:"],
            code=code,
            code_hint=f"It expires in {hours} hour{'s' if hours != 1 else ''}.",
            footer=[_not_you(locale)],
        )
    _send(session, user.email, content)


def password_reset_code(session: AsyncSession, user: User, code: str, ttl_minutes: int) -> None:
    locale = _locale(user)
    if locale == "el":
        content = EmailContent(
            subject="Επαναφορά κωδικού SportSpot",
            heading="Επαναφορά κωδικού",
            paragraphs=[f"Γεια σου {_first_name(user)}, ο κωδικός επαναφοράς είναι:"],
            code=code,
            code_hint=f"Ισχύει για {ttl_minutes} λεπτά.",
            footer=[_not_you(locale)],
        )
    else:
        content = EmailContent(
            subject="Reset your SportSpot password",
            heading="Reset your password",
            paragraphs=[f"Hi {_first_name(user)}, your password reset code is:"],
            code=code,
            code_hint=f"It expires in {ttl_minutes} minutes.",
            footer=[_not_you(locale)],
        )
    _send(session, user.email, content)


def email_change_code(session: AsyncSession, user: User, new_email: str, code: str, ttl_minutes: int) -> None:
    locale = _locale(user)
    if locale == "el":
        content = EmailContent(
            subject="Επιβεβαίωσε το νέο σου email στο SportSpot",
            heading="Επιβεβαίωσε το νέο σου email",
            paragraphs=[
                f"Γεια σου {_first_name(user)}, για να γίνει αυτό το email του λογαριασμού σου, βάλε τον κωδικό:"
            ],
            code=code,
            code_hint=f"Ισχύει για {ttl_minutes} λεπτά.",
            footer=[_not_you(locale)],
        )
    else:
        content = EmailContent(
            subject="Confirm your new SportSpot email",
            heading="Confirm your new email",
            paragraphs=[f"Hi {_first_name(user)}, to make this your account email, enter this code:"],
            code=code,
            code_hint=f"It expires in {ttl_minutes} minutes.",
            footer=[_not_you(locale)],
        )
    _send(session, new_email, content)


def account_deletion_code(session: AsyncSession, user: User, code: str, ttl_minutes: int) -> None:
    locale = _locale(user)
    if locale == "el":
        content = EmailContent(
            subject="Διαγραφή λογαριασμού SportSpot",
            heading="Επιβεβαίωσε τη διαγραφή",
            paragraphs=[
                f"Γεια σου {_first_name(user)}, για να διαγράψεις οριστικά τον λογαριασμό σου, βάλε τον κωδικό:"
            ],
            code=code,
            code_hint=f"Ισχύει για {ttl_minutes} λεπτά.",
            footer=[_not_you(locale)],
        )
    else:
        content = EmailContent(
            subject="Delete your SportSpot account",
            heading="Confirm account deletion",
            paragraphs=[f"Hi {_first_name(user)}, to permanently delete your account, enter this code:"],
            code=code,
            code_hint=f"It expires in {ttl_minutes} minutes.",
            footer=[_not_you(locale)],
        )
    _send(session, user.email, content)


SecurityEvent = Literal[
    "password_changed", "password_set", "email_changed", "provider_linked", "provider_unlinked", "account_deleted"
]

_EVENTS: dict[SecurityEvent, dict[Locale, tuple[str, str]]] = {
    "password_changed": {
        "en": ("Your password was changed", "The password of your SportSpot account was just changed."),
        "el": ("Ο κωδικός σου άλλαξε", "Ο κωδικός του λογαριασμού σου στο SportSpot μόλις άλλαξε."),
    },
    "password_set": {
        "en": ("A password was added", "You can now also sign in to SportSpot with your email and password."),
        "el": ("Προστέθηκε κωδικός", "Μπορείς πλέον να συνδέεσαι στο SportSpot και με email και κωδικό."),
    },
    "email_changed": {
        "en": ("Your email was changed", "Your SportSpot account now uses {detail}. We won't send mail here anymore."),
        "el": ("Το email σου άλλαξε", "Ο λογαριασμός σου στο SportSpot χρησιμοποιεί πλέον το {detail}."),
    },
    "provider_linked": {
        "en": ("{detail} connected", "You can now sign in to SportSpot with {detail}."),
        "el": ("Συνδέθηκε το {detail}", "Μπορείς πλέον να συνδέεσαι στο SportSpot με {detail}."),
    },
    "provider_unlinked": {
        "en": ("{detail} disconnected", "{detail} can no longer be used to sign in to your SportSpot account."),
        "el": ("Αποσυνδέθηκε το {detail}", "Το {detail} δεν μπορεί πλέον να χρησιμοποιηθεί για σύνδεση στο SportSpot."),
    },
    "account_deleted": {
        "en": (
            "Your account was deleted",
            "Your SportSpot account and personal data have been deleted. Sorry to see you go!",
        ),
        "el": (
            "Ο λογαριασμός σου διαγράφηκε",
            "Ο λογαριασμός σου στο SportSpot και τα προσωπικά σου στοιχεία διαγράφηκαν.",
        ),
    },
}


def security_notice(
    session: AsyncSession, user: User, event: SecurityEvent, *, to: str | None = None, detail: str = ""
) -> None:
    locale = _locale(user)
    detail = _PROVIDER_NAMES.get(detail, detail)
    heading, body = (part.format(detail=detail) for part in _EVENTS[event][locale])
    greeting = f"Γεια σου {_first_name(user)}," if locale == "el" else f"Hi {_first_name(user)},"
    footer = [] if event == "account_deleted" else [_security_footer(locale)]
    content = EmailContent(subject=f"SportSpot: {heading}", heading=heading, paragraphs=[greeting, body], footer=footer)
    _send(session, to or user.email, content)
