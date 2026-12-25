"""Typed settings from `DTPS_` environment variables. A service refuses to start with wrong settings."""

import os
from typing import Literal, Self

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def kafka_connection(servers: str, user: str = "", password: str = "") -> dict[str, str]:
    if not password:
        return {"bootstrap.servers": servers}
    return {
        "bootstrap.servers": servers,
        "security.protocol": "SASL_PLAINTEXT",
        "sasl.mechanism": "SCRAM-SHA-512",
        "sasl.username": user,
        "sasl.password": password,
    }


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DTPS_",
        extra="ignore",
        # Otherwise the error message of a wrong setting prints all of them, passwords too
        hide_input_in_errors=True,
        # One file for each secret, for example `dtps_database_url`. Variables take priority
        secrets_dir=os.environ.get("DTPS_SECRETS_DIR"),
    )

    environment: Literal["local", "ci", "staging", "production-like"]
    database_url: SecretStr
    migration_url: SecretStr | None = None
    pool_size: int = 5
    # General limit for one user in one service
    requests_per_minute: int = 300
    kafka_servers: str = "kafka:9092"
    # Without a password there is no login, as in the Compose stack
    kafka_password: SecretStr = SecretStr("")
    redis_url: SecretStr = SecretStr("redis://redis:6379/0")
    issuer: str = "https://dtps.local"
    identity_url: str = "http://identity:8000"
    client_id: str = ""
    client_secret: SecretStr = SecretStr("")
    log_level: str = "INFO"
    otlp_endpoint: str | None = None
    failpoint: str | None = None

    @model_validator(mode="after")
    def _safe(self) -> Self:
        if self.failpoint and self.environment == "production-like":
            raise ValueError("failpoints are not allowed in this environment")
        return self

    def kafka(self) -> dict[str, str]:
        return kafka_connection(self.kafka_servers, self.client_id, self.kafka_password.get_secret_value())
