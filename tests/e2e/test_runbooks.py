"""Every question to a database or to Prometheus in a runbook can be asked. In an incident is too late to find out."""

import re
from pathlib import Path

import httpx
import psycopg
import pytest
from e2e.client import database

pytestmark = pytest.mark.e2e
BOOKS = sorted((Path(__file__).resolve().parents[2] / "docs/runbooks").glob("RB-*.md"))


def blocks(language: str) -> list[tuple[str, str]]:
    return [
        (book.stem, text)
        for book in BOOKS
        for text in re.findall(rf"^```{language}\n(.*?)^```", book.read_text("utf-8"), re.M | re.S)
    ]


@pytest.mark.parametrize(("book", "question"), blocks("sql"))
def test_database_questions(book: str, question: str) -> None:
    service = question.splitlines()[0].removeprefix("-- ")
    with psycopg.connect(database(service), options="-cdefault_transaction_read_only=on") as connection:
        assert connection.execute(question.encode()).description, book


@pytest.mark.parametrize(("book", "question"), blocks("promql"))
async def test_prometheus_questions(book: str, question: str) -> None:
    async with httpx.AsyncClient(base_url="http://prometheus:9090") as prometheus:
        answer = (await prometheus.get("/api/v1/query", params={"query": question})).json()
    assert answer["status"] == "success", f"{book}: {answer}"
