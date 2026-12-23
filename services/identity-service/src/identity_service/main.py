"""Commands: serve, relay, migrate, setup."""

from pathlib import Path

from dtps_kit.service import Resources, Service
from dtps_kit.settings import Settings
from pydantic import Field, SecretStr, field_validator

from identity_service.api import is_origin, router
from identity_service.application import Identity
from identity_service.crypto import Passwords, SigningKeys


class IdentitySettings(Settings):
    signing_key: SecretStr
    previous_public_key: str | None = None
    allowed_origins: list[str] = Field(default_factory=list)
    client_hashes: dict[str, str] = Field(default_factory=dict)
    admin_email: str | None = None
    admin_password: SecretStr | None = None

    @field_validator("allowed_origins")
    @classmethod
    def _origins(cls, value: list[str]) -> list[str]:
        if not all(is_origin(v) for v in value):
            raise ValueError("an origin looks like https://app.example.com")
        return value


def configure(resources: Resources) -> None:
    settings = resources.settings
    assert isinstance(settings, IdentitySettings)  # noqa: S101
    keys = SigningKeys(settings.signing_key.get_secret_value(), settings.issuer, settings.previous_public_key)
    identity = Identity(resources.db, resources.redis, Passwords(), keys)
    resources.extra |= {
        "keys": keys,
        "identity": identity,
        "session_check": identity.session_active,
        "origins": frozenset(settings.allowed_origins),
    }


async def setup(resources: Resources) -> None:
    """Runs after the migration: service clients, and the first administrator if configured."""
    settings = resources.settings
    assert isinstance(settings, IdentitySettings)  # noqa: S101
    identity: Identity = resources.extra["identity"]
    await identity.seed_clients(settings.client_hashes)
    if settings.admin_email and settings.admin_password:
        await identity.ensure_admin(settings.admin_email.lower(), settings.admin_password.get_secret_value())


service = Service(
    "identity-service",
    IdentitySettings,
    [router],
    Path(__file__).parent / "migrations",
    configure=configure,
    commands={"setup": setup},
)
