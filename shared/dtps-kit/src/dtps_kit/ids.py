"""UUIDv7 identifiers with a type prefix at the API boundary, for example `acc_<32 hex>`."""

import re
import uuid
from typing import Annotated, Any
from uuid import UUID

from pydantic import BeforeValidator, PlainSerializer, WithJsonSchema


def new_id() -> UUID:
    return uuid.uuid7()


def encode(prefix: str, value: UUID) -> str:
    return f"{prefix}_{value.hex}"


def decode(prefix: str, text: str) -> UUID:
    if not isinstance(text, str) or not re.fullmatch(rf"{prefix}_[0-9a-f]{{32}}", text):
        raise ValueError(f"expected an identifier like {prefix}_<32 hexadecimal digits>")
    return UUID(hex=text.removeprefix(f"{prefix}_"))


def _field(prefix: str) -> Any:
    def parse(value: object) -> UUID:
        return value if isinstance(value, UUID) else decode(prefix, value)  # type: ignore[arg-type]

    return Annotated[
        UUID,
        BeforeValidator(parse),
        PlainSerializer(lambda value: encode(prefix, value), return_type=str, when_used="json"),
        WithJsonSchema({"type": "string", "pattern": f"^{prefix}_[0-9a-f]{{32}}$"}),
    ]


UserId = _field("usr")
AccountId = _field("acc")
TransactionId = _field("txn")
JournalId = _field("jrn")
ApprovalId = _field("apr")
