"""Shows that Kafka and Redis refuse what a service may not do. Runs in the test pod of the cluster."""

import json

from confluent_kafka import KafkaException, Producer
from dtps_kit.settings import kafka_connection
from e2e.client import SECRETS
from redis import Redis
from redis.exceptions import AuthenticationError


def send(user: str, password: str, topic: str) -> str:
    """The name of the error, or an empty text."""
    results: list[str] = []
    producer = Producer(kafka_connection("kafka:9092", user, password) | {"message.timeout.ms": "15000"})
    producer.produce(topic, b"not an event", on_delivery=lambda error, _: results.append(error.name() if error else ""))
    producer.flush(20)
    return results[0] if results else "NO_ANSWER"


def expect(found: str, wanted: str, *, other: bool = False) -> None:
    if (found == wanted) is other:
        raise AssertionError(f"Kafka says {found or 'yes'}")


def main() -> None:
    passwords = json.loads((SECRETS / "topics/passwords.json").read_text("utf-8"))
    ledger, account = passwords["ledger-service"], passwords["account-service"]
    # Its own dead letters, where nonsense does no harm
    expect(send("ledger-service", ledger, "ledger-service.dlq.v1"), "")
    expect(send("ledger-service", ledger, "dtps.transaction.events.v1"), "TOPIC_AUTHORIZATION_FAILED")
    expect(send("account-service", account, "dtps.ledger.events.v1"), "TOPIC_AUTHORIZATION_FAILED")
    expect(send("ledger-service", "wrong", "ledger-service.dlq.v1"), "", other=True)
    try:
        Producer({"bootstrap.servers": "kafka:9092"}).list_topics(timeout=5)
    except KafkaException:
        pass
    else:
        raise AssertionError("Kafka answers without a login")
    try:
        Redis(host="redis").ping()
    except AuthenticationError:
        pass
    else:
        raise AssertionError("Redis answers without a password")
    print("Kafka and Redis refuse what is not allowed")


main()
