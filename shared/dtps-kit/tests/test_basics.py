import json
import logging
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dtps_kit import events, logs
from dtps_kit.context import NetworkCallInTransaction, forbid_open_transaction, in_transaction
from dtps_kit.db import Database, count_error
from dtps_kit.events import Event, InvalidEvent, topic_for, validate
from dtps_kit.ids import decode, encode, new_id
from dtps_kit.logs import JsonFormatter
from dtps_kit.settings import Settings
from prometheus_client import REGISTRY
from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError


def opened(**changes: object) -> Event:
    account = new_id()
    data = {"account_id": encode("acc", account), "currency": "USD"} | changes
    return Event("ledger.account_opened", "ledger-service", "ledger_account", account, 1, data, "acc")


def test_identifiers_round_trip_and_are_ordered() -> None:
    first, second = new_id(), new_id()
    assert decode("acc", encode("acc", first)) == first
    assert first < second


@pytest.mark.parametrize("text", ["usr_" + "a" * 32, "acc_" + "A" * 32, "acc_1", "acc_" + "a" * 32 + "\n", ""])
def test_wrong_identifiers_are_refused(text: str) -> None:
    with pytest.raises(ValueError, match="expected an identifier"):
        decode("acc", text)


def test_event_matches_its_contract() -> None:
    validate(opened().envelope())


def test_invalid_event_is_refused_without_repeating_its_data() -> None:
    with pytest.raises(InvalidEvent) as caught:
        validate(opened(currency="private-value").envelope())
    assert "data/currency" in str(caught.value)
    assert "private-value" not in str(caught.value)


def test_topics() -> None:
    assert topic_for("user.registered") == topic_for("session.revoked") == "dtps.identity.events.v1"
    assert topic_for("transaction.posted") == "dtps.transaction.events.v1"


def test_logs_drop_unknown_fields_and_exception_text() -> None:
    try:
        raise ValueError("secret-in-message")
    except ValueError as error:
        info = (type(error), error, error.__traceback__)
    record = logging.LogRecord("x", logging.ERROR, "", 1, "failed", None, info)
    record.password = "secret-in-field"
    account = str(uuid.uuid4())
    record.__dict__["account_id"] = account
    line = JsonFormatter("test").format(record)
    assert "secret" not in line
    assert json.loads(line)["account_id"] == account
    assert json.loads(line)["error_type"] == "ValueError"


def test_network_calls_are_refused_inside_a_transaction() -> None:
    forbid_open_transaction()
    token = in_transaction.set(True)
    try:
        with pytest.raises(NetworkCallInTransaction):
            forbid_open_transaction()
    finally:
        in_transaction.reset(token)


def test_missing_schemas_stop_the_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DTPS_EVENT_SCHEMAS", str(tmp_path))
    with pytest.raises(RuntimeError, match="missing"):
        events._validators.__wrapped__()
    (tmp_path / "user.registered").mkdir()
    with pytest.raises(RuntimeError, match="missing"):
        events._validators.__wrapped__()


def test_collected_logs_are_the_allowed_lines_and_never_their_own_errors() -> None:
    handler = logs.Collected("test", "http://nowhere:4318")
    handler.setFormatter(logs.JsonFormatter("test"))
    sent: list[dict[str, Any]] = []
    handler._logger = SimpleNamespace(emit=lambda **values: sent.append(values))  # type: ignore[assignment]
    record = logging.makeLogRecord(
        {
            "name": "x",
            "levelno": logging.WARNING,
            "levelname": "WARNING",
            "msg": "seen",
            "step": "RISK",
            "password": "p",
        }
    )
    handler.handle(record)
    handler.handle(logging.makeLogRecord({"name": "opentelemetry.exporter", "msg": "cannot export"}))
    (line,) = sent
    assert line["severity_text"] == "WARNING"
    assert json.loads(line["body"])["step"] == "RISK"
    assert "password" not in line["body"]


async def test_a_lost_database_is_counted_and_refused_data_is_not() -> None:
    def count(kind: str) -> float:
        return REGISTRY.get_sample_value("db_errors_total", {"kind": kind}) or 0

    before = count("connection")
    away = Database("postgresql+psycopg://nobody@127.0.0.1:1/nothing")
    with pytest.raises(DBAPIError):
        async with away.transaction():
            pytest.fail("there is no database")
    await away.close()
    assert count("connection") == before + 1

    kinds = ("connection", "timeout", "lost_race", "no_free_connection")
    for state, kind in {"57P01": "connection", "57014": "timeout", "40P01": "lost_race", "23505": None}.items():
        earlier = {k: count(k) for k in kinds}
        original = Exception()
        original.sqlstate = state  # type: ignore[attr-defined]
        count_error(DBAPIError("", None, original))
        assert {k: count(k) - earlier[k] for k in kinds} == {k: float(k == kind) for k in kinds}, state


@pytest.mark.parametrize("wrong", [{"environment": "production-like", "failpoint": "any"}, {"pool_size": "many"}])
def test_an_error_about_settings_shows_no_secrets(wrong: dict[str, str]) -> None:
    values = {"environment": "ci", "database_url": "s3cret-a", "client_secret": "s3cret-b"} | wrong
    with pytest.raises(ValidationError) as caught:
        Settings.model_validate(values)
    assert "s3cret" not in str(caught.value)
    assert "input_value" not in str(caught.value)
