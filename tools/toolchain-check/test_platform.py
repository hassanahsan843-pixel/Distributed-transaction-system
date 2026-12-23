"""Exercises each planned library against the real, pinned infrastructure."""

import asyncio
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from smtplib import SMTP
from typing import Any

import boto3
import httpx
import jwt
import pytest
import redis.asyncio as redis
from argon2 import PasswordHasher
from botocore.config import Config
from confluent_kafka import Consumer, KafkaError, KafkaException, Producer
from confluent_kafka.admin import AdminClient, NewTopic  # type: ignore[attr-defined]
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

pytestmark = pytest.mark.docker
DATABASE = "postgresql+psycopg://postgres:local-check-only@postgres:5432/postgres"


def eventually[T](action: Callable[[], T], seconds: float = 40) -> T:
    """Repeat until the service accepts the call: containers start at different speeds."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            return action()
        except Exception:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)


async def test_postgres_reports_deferred_errors_at_commit() -> None:
    """The ledger depends on commit-time constraint errors reaching the application."""
    engine = create_async_engine(DATABASE)
    async with engine.begin() as db:
        assert (await db.execute(text("SHOW server_version"))).scalar_one().startswith("18.")
        await db.execute(text("CREATE TABLE parent (id int PRIMARY KEY)"))
        await db.execute(text("CREATE TABLE child (id int REFERENCES parent DEFERRABLE INITIALLY DEFERRED)"))
    connection = await engine.connect()
    await connection.execute(text("INSERT INTO child VALUES (1)"))
    with pytest.raises(IntegrityError):
        await connection.commit()
    await connection.close()
    async with engine.begin() as db:
        assert (await db.execute(text("SELECT count(*) FROM child"))).scalar_one() == 0
        await db.execute(text("DROP TABLE child, parent"))
    await engine.dispose()


def test_kafka_idempotent_producer_and_ordered_consumer() -> None:
    servers: dict[str, str | int | float | bool] = {"bootstrap.servers": "kafka:9092"}
    topic = f"check-{uuid.uuid4()}"
    admin = AdminClient(servers)

    def create_topic() -> None:
        try:
            admin.create_topics([NewTopic(topic, 3, 1)])[topic].result(timeout=5)
        except KafkaException as error:
            # An earlier attempt timed out here but succeeded on the broker
            if error.args[0].code() != KafkaError.TOPIC_ALREADY_EXISTS:
                raise

    eventually(create_topic)
    producer = Producer({**servers, "acks": "all", "enable.idempotence": True})
    failures: list[object] = []
    for number in range(100):
        producer.produce(
            topic,
            key="one-aggregate",
            value=str(number),
            on_delivery=lambda error, _: failures.append(error) if error else None,
        )
    assert producer.flush(30) == 0
    assert not failures
    consumer = Consumer({**servers, "group.id": topic, "auto.offset.reset": "earliest", "enable.auto.commit": False})
    consumer.subscribe([topic])
    received: list[int] = []
    deadline = time.monotonic() + 40
    while len(received) < 100 and time.monotonic() < deadline:
        message = consumer.poll(1)
        if message is not None and message.error() is None:
            value = message.value()
            assert isinstance(value, bytes)
            received.append(int(value))
    consumer.commit(asynchronous=False)
    consumer.close()
    assert received == list(range(100))


async def test_redis_runs_atomic_scripts() -> None:
    client = redis.Redis(host="redis")
    script = client.register_script("return redis.call('INCRBY', KEYS[1], ARGV[1])")
    key = str(uuid.uuid4())
    await asyncio.gather(*(script(keys=[key], args=[1]) for _ in range(50)))
    assert await client.get(key) == b"50"
    await client.aclose()


def test_object_storage_speaks_s3() -> None:
    client = boto3.client(
        "s3",
        endpoint_url="http://objects:8333",
        aws_access_key_id="check",
        aws_secret_access_key="local-check-only",  # noqa: S106
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 1}),
    )
    bucket = f"check-{uuid.uuid4()}"
    eventually(lambda: client.create_bucket(Bucket=bucket))
    eventually(lambda: client.put_object(Bucket=bucket, Key="statement.csv", Body=b"100.00"))
    assert client.get_object(Bucket=bucket, Key="statement.csv")["Body"].read() == b"100.00"


def test_mail_is_captured() -> None:
    message = EmailMessage()
    message["From"], message["To"] = "dtps@example.test", "customer@example.test"
    message["Subject"] = str(uuid.uuid4())
    message.set_content("Transfer completed")

    def send() -> None:
        with SMTP("mail", 1025, timeout=5) as server:
            server.send_message(message)

    eventually(send)
    inbox = httpx.get("http://mail:8025/api/v1/messages", timeout=5).json()["messages"]
    assert message["Subject"] in {item["Subject"] for item in inbox}


def test_toxiproxy_can_create_a_proxy() -> None:
    body = {"name": "redis", "listen": "0.0.0.0:6379", "upstream": "redis:6379"}
    response = eventually(lambda: httpx.post("http://toxiproxy:8474/proxies", json=body, timeout=5))
    assert response.status_code in {201, 409}


async def test_api_stack_and_tracing() -> None:
    class Transfer(BaseModel, extra="forbid"):
        amount: str

    app = FastAPI()

    @app.post("/transfers")
    async def create(transfer: Transfer) -> Transfer:
        return transfer

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://check") as client:
        assert (await client.post("/transfers", json={"amount": "1.00"})).status_code == 200
        refused = await client.post("/transfers", json={"amount": "1.00", "balance": "9"})
        assert refused.status_code == 422
    assert app.openapi()["openapi"].startswith("3.1")
    assert exporter.get_finished_spans()


def test_tokens_and_password_hashing() -> None:
    key = Ed25519PrivateKey.generate()
    claims: dict[str, Any] = {"aud": "ledger", "exp": datetime.now(UTC) + timedelta(minutes=1)}
    token = jwt.encode(claims, key, algorithm="EdDSA")
    assert jwt.decode(token, key.public_key(), algorithms=["EdDSA"], audience="ledger")
    with pytest.raises(jwt.InvalidAudienceError):
        jwt.decode(token, key.public_key(), algorithms=["EdDSA"], audience="risk")
    hasher = PasswordHasher(memory_cost=65536, time_cost=3, parallelism=1)
    assert hasher.verify(hasher.hash("correct horse battery"), "correct horse battery")
