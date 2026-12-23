"""Rules of identity. No framework and no database."""

import re
import unicodedata
from datetime import timedelta

ACCESS_TTL = timedelta(minutes=10)
SERVICE_TTL = timedelta(minutes=5)
REFRESH_IDLE = timedelta(days=7)
SESSION_LIFE = timedelta(days=30)
REUSE_GRACE = timedelta(seconds=10)
ACTION_TTL = {"VERIFY_EMAIL": timedelta(hours=24), "RESET_PASSWORD": timedelta(minutes=30)}
ACTION_STATUSES = {"VERIFY_EMAIL": {"UNVERIFIED"}, "RESET_PASSWORD": {"UNVERIFIED", "ACTIVE"}}

# Which service may call which operation (C4 section 5.1)
SERVICE_SCOPES: dict[str, list[str]] = {
    "account-service": ["identity:session", "ledger:close-account"],
    "ledger-service": ["identity:session"],
    "transaction-service": ["identity:session", "account:validate", "risk:assess", "ledger:hold", "ledger:post"],
    "risk-service": ["identity:session"],
    "reconciliation-service": ["identity:session"],
    "notification-service": ["identity:session", "identity:contact", "identity:action-token"],
    "reporting-service": ["identity:session", "ledger:read-statement"],
}
AUDIENCES = {
    "identity": "identity-service",
    "account": "account-service",
    "ledger": "ledger-service",
    "risk": "risk-service",
}

_COMMON_WORDS = frozenset(
    """
    password passwort passphrase passcode letmein welcome admin administrator qwerty qwertyuiop
    qwertyui asdfghjkl asdfgh zxcvbnm iloveyou monkey dragon football baseball basketball sunshine
    princess superman batman trustno changeme secret login master shadow michael jordan hello
    starwars whatever computer internet samsung google abc abcd abcdef abcdefgh abcdefghijkl user
    guest root test testing default money bank banking
    """.split()  # noqa: SIM905
)
_LEET = str.maketrans("013457@$!", "oieastasi")
_SEQUENCES = (
    "01234567890123456789",
    "98765432109876543210",
    "abcdefghijklmnopqrstuvwxyz",
    "qwertyuiopasdfghjklzxcvbnm",
)


def normalise_email(email: str) -> str:
    return unicodedata.normalize("NFC", email.strip()).lower()


def password_problem(password: str, email: str) -> str | None:
    """Why a password is too easy to guess, or None."""
    text = password.casefold()
    if len(set(text)) < 5:
        return "The password repeats too few characters"
    if any(text in sequence for sequence in _SEQUENCES):
        return "The password is a simple sequence"
    if (name := email.split("@")[0].casefold()) and len(name) >= 4 and name in text:
        return "The password contains your email name"
    # What is left of "P@ssw0rd2024!!" is the common word "password"
    for candidate in (text, text.translate(_LEET)):
        letters = re.sub(r"[^a-z]", "", re.sub(r"^[\W\d_]+|[\W\d_]+$", "", candidate))
        halves = {letters, letters[: len(letters) // 2]} if letters == letters[: len(letters) // 2] * 2 else {letters}
        if halves & _COMMON_WORDS:
            return "The password is a common password"
    if re.sub(r"[\W\d_]+", "", text.rstrip("0123456789!?.@#$%&* ").translate(_LEET)) in _COMMON_WORDS:
        return "The password is a common password"
    return None


def masked_name(full_name: str) -> str:
    """`Ahmed Khan` becomes `A*** K***`. The length of the name is not visible."""
    words = full_name.split()
    chosen = words if len(words) < 2 else [words[0], words[-1]]
    return " ".join(f"{word[0]}***" for word in chosen)


def clean_name(name: str) -> str:
    text = " ".join(unicodedata.normalize("NFC", name).split())
    if not text or any(unicodedata.category(c) in {"Cc", "Cf", "Co", "Cs"} for c in text):
        raise ValueError("the name contains characters that are not allowed")
    return text
