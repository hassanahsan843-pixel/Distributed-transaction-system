"""Who may use which Kafka topic, compared with what the programs really do."""

import importlib
import json
from pathlib import Path

import pytest
import yaml
from dtps_kit import local_secrets
from dtps_kit.settings import kafka_connection
from dtps_kit.topics import permissions

TOPICS = yaml.safe_load((Path(__file__).parents[3] / "infrastructure/kafka/topics.yaml").read_text("utf-8"))
SERVICES = ("identity", "account", "ledger", "transaction", "notification", "reporting", "risk", "reconciliation")


def test_each_service_may_read_what_it_reads_and_nothing_else() -> None:
    allowed = permissions(TOPICS)
    for name in SERVICES:
        service = importlib.import_module(f"{name}_service.main").service
        user, group = f"{name}-service", {n for u, _, kind, n in allowed if u == f"{name}-service" and kind == "GROUP"}
        needed: set[str] = set()
        for subscription in service.all_subscriptions():
            consumer = subscription.name or user
            needed |= {t for t in subscription.topics if t in TOPICS["topics"]}
            needed |= {t for t in (f"{consumer}.retry.v1",) if t in TOPICS["topics"]}
            assert any(consumer == g or (g.endswith("-") and consumer.startswith(g)) for g in group), consumer
            for ending in ("retry", "dlq"):
                topic = f"{consumer}.{ending}.v1"
                assert topic not in TOPICS["topics"] or (user, "WRITE", "TOPIC", topic) in allowed, topic
        readable = {n for u, operation, kind, n in allowed if (u, operation, kind) == (user, "READ", "TOPIC")}
        assert needed <= readable, name
        if name != "reporting":
            assert readable <= needed | {f"{user}.dlq.v1"}, name


def test_only_the_owner_writes_a_business_topic() -> None:
    for topic in TOPICS["topics"]:
        if topic.startswith("dtps.") and topic != "dtps.audit.events.v1":
            writers = {u for u, operation, _, n in permissions(TOPICS) if operation == "WRITE" and n == topic}
            assert writers == {f"{topic.split('.')[1]}-service"}


def test_a_secret_holds_only_what_its_pod_needs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("dtps_kit.local_secrets.os.chown", lambda *_: None)
    local_secrets.create(tmp_path, logins=True)
    items = {i["metadata"]["name"]: i for i in local_secrets.manifests(tmp_path)["items"]}  # type: ignore[attr-defined]
    assert "dtps-vault" not in items
    assert set(items["dtps-ledger"]["stringData"]) == {
        "dtps_client_secret", "dtps_database_url", "dtps_kafka_password", "dtps_redis_url",
    }  # fmt: skip
    assert items["dtps-kafka"]["metadata"]["namespace"] == "dtps-data"
    logins = json.loads(items["dtps-topics"]["stringData"]["passwords.json"])
    assert set(logins) == {"admin", *TOPICS["access"]}
    assert logins["ledger-service"] == items["dtps-ledger"]["stringData"]["dtps_kafka_password"]


def test_a_login_is_used_only_when_there_is_a_password() -> None:
    assert kafka_connection("k:1", "x") == {"bootstrap.servers": "k:1"}
    assert kafka_connection("k:1", "x", "y")["sasl.username"] == "x"
