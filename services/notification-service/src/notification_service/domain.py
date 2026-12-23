"""Which event tells whom what. Pure rules, no input or output."""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

type Category = Literal["TRANSACTIONS", "INCOMING_FUNDS", "SECURITY"]
type Channel = Literal["EMAIL", "IN_APP"]
CHOICES: tuple[tuple[Category, Channel], ...] = (
    ("TRANSACTIONS", "EMAIL"),
    ("TRANSACTIONS", "IN_APP"),
    ("INCOMING_FUNDS", "EMAIL"),
    ("INCOMING_FUNDS", "IN_APP"),
)
BOTH: tuple[Channel, ...] = ("EMAIL", "IN_APP")
MAX_ATTEMPTS = 8


@dataclass(frozen=True)
class Message:
    user_id: str
    template: str
    category: Category
    data: Mapping[str, Any] = field(default_factory=dict)
    channels: tuple[Channel, ...] = BOTH


@dataclass(frozen=True)
class Template:
    title: str
    text: str


# Placeholders come from the data of the message. Nothing here may contain a secret or the name of another person
TEMPLATES: dict[str, Template] = {
    "transfer_completed": Template("Transfer completed", "Your transfer of {amount} {currency} is complete."),
    "transfer_rejected": Template("Transfer not possible", "Your transfer of {amount} {currency} was refused: {why}."),
    "transfer_failed": Template(
        "Transfer failed",
        "Your transfer of {amount} {currency} could not be made: {why}. No money has left your account.",
    ),
    "transfer_cancelled": Template("Transfer cancelled", "Your transfer of {amount} {currency} was cancelled."),
    "transfer_expired": Template(
        "Transfer expired", "Your transfer of {amount} {currency} was not made in time. No money has left your account."
    ),
    "transfer_under_review": Template(
        "Transfer under review", "We are checking your transfer of {amount} {currency}. This can take up to 24 hours."
    ),
    "transaction_reversed": Template("Transaction reversed", "A transaction of {amount} {currency} was reversed."),
    "funds_received": Template("Money received", "You have received {amount} {currency}."),
    "account_adjusted": Template("Account corrected", "We corrected your account by {amount} {currency}."),
    "account_opened": Template("Account ready", "Your new account is ready to use."),
    "account_status_changed": Template("Account status changed", "The status of an account of yours is now {status}."),
    "account_limits_changed": Template("Limits changed", "The transfer limits of an account of yours have changed."),
    "sessions_ended": Template(
        "You were signed out", "We ended a session of yours: {why}. If this surprises you, set a new password."
    ),
    "user_status_changed": Template("Profile status changed", "The status of your profile is now {status}."),
    "roles_changed": Template("Permissions changed", "Your permissions in DTPS have changed."),
    "registration_repeated": Template(
        "You already have a profile",
        "Someone tried to register with this address, but you already have a profile. If it was you, sign in instead.",
    ),
    "verify_email": Template("Confirm your address", "Open this link within 24 hours to confirm your address: {link}"),
    "reset_password": Template(
        "Set a new password",
        "Open this link within 30 minutes to set a new password: {link}\n\n"
        "If you did not ask for this, ignore the message. Your password stays the same.",
    ),
}
# Security mails with a link. The token is made when the mail is sent, and is never stored
LINKS = {"verify_email": ("VERIFY_EMAIL", "verify-email"), "reset_password": ("RESET_PASSWORD", "reset-password")}
REASONS = {
    "INSUFFICIENT_FUNDS": "there is not enough money in the account",
    "ACCOUNT_NOT_ACTIVE": "your account is not active",
    "DESTINATION_UNAVAILABLE": "the recipient's account cannot receive money",
    "LIMIT_EXCEEDED": "it is above your transfer limit",
    "RISK_REJECTED": "it did not pass our security checks",
    "REVIEW_REJECTED": "it did not pass our security checks",
    "DEPENDENCY_UNAVAILABLE": "a part of our system was not available",
    "PASSWORD_RESET": "your password was changed",
    "USER_SUSPENDED": "your profile was suspended",
    "REFRESH_REUSE": "it was used in an unexpected way",
    "ROLES_CHANGED": "your permissions were changed",
}


def render(template: str, data: Mapping[str, Any]) -> Template:
    found = TEMPLATES[template]
    values = {**data, "why": REASONS.get(str(data.get("reason_code")), "please contact us")}
    return Template(found.title, found.text.format_map(values))


def _transaction(event: str, data: Mapping[str, Any]) -> Iterator[Message]:
    facts = {k: data[k] for k in ("transaction_id", "amount", "currency", "reason_code")}
    source, target, kind = data["source_owner_id"], data["destination_owner_id"], data["type"]
    if event == "reversed":
        for owner in dict.fromkeys(o for o in (source, target) if o):
            yield Message(owner, "transaction_reversed", "TRANSACTIONS", facts)
    elif event == "completed" and kind == "ADJUSTMENT" and (source or target):
        yield Message(source or target, "account_adjusted", "TRANSACTIONS", facts)
    elif event == "completed" and kind in {"TRANSFER", "DEPOSIT"}:
        if source:
            yield Message(source, "transfer_completed", "TRANSACTIONS", facts)
        if target and target != source:
            yield Message(target, "funds_received", "INCOMING_FUNDS", facts)
    elif event in {"rejected", "failed", "cancelled", "expired", "under_review"} and kind == "TRANSFER" and source:
        # The recipient never hears of an attempt that did not succeed
        yield Message(source, f"transfer_{event}", "TRANSACTIONS", facts)


def messages(event_type: str, data: Mapping[str, Any]) -> list[Message]:
    """Everything that people should hear about an event."""
    match event_type.split(".", 1):
        case ["transaction", event]:
            return list(_transaction(event, data))
        case ["account", "activated"]:
            return [Message(data["owner_id"], "account_opened", "SECURITY", channels=("IN_APP",))]
        case ["account", "status_changed"]:
            return [Message(data["owner_id"], "account_status_changed", "SECURITY", {"status": data["status"]})]
        case ["account", "limits_changed"]:
            return [Message(data["owner_id"], "account_limits_changed", "SECURITY")]
        case ["session", "revoked"] if data["reason"] not in {"LOGOUT", "LOGOUT_ALL"}:
            return [Message(data["user_id"], "sessions_ended", "SECURITY", {"reason_code": data["reason"]})]
        case ["user", "status_changed"]:
            return [Message(data["user_id"], "user_status_changed", "SECURITY", {"status": data["status"]})]
        case ["user", "role_changed"]:
            return [Message(data["user_id"], "roles_changed", "SECURITY")]
        case ["user", "registration_repeated"]:
            return [Message(data["user_id"], "registration_repeated", "SECURITY", channels=("EMAIL",))]
        case ["user", "action_token_requested"]:
            template = "verify_email" if data["purpose"] == "VERIFY_EMAIL" else "reset_password"
            return [Message(data["user_id"], template, "SECURITY", channels=("EMAIL",))]
    return []


def retry_after(attempts: int) -> int:
    """Seconds until the next attempt: 15 s, 30 s, 1 min and so on, at most 30 minutes."""
    return int(min(1800, 15 * 2 ** (attempts - 1)))
