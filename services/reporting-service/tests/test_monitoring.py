"""What operators see comes from Prometheus, and a missing answer never looks like a good one."""

from collections.abc import Callable

import httpx
import pytest
from dtps_kit.errors import ApiError
from reporting_service.monitoring import QUESTIONS, Monitoring


def prometheus(answer: Callable[[str], httpx.Response]) -> Monitoring:
    transport = httpx.MockTransport(lambda request: answer(request.url.params["query"]))
    return Monitoring(httpx.AsyncClient(transport=transport), "http://prometheus:9090/")


def result(*items: tuple[dict[str, str], str]) -> httpx.Response:
    return httpx.Response(200, json={"data": {"result": [{"metric": m, "value": [0, v]} for m, v in items]}})


async def test_values_and_missing_values() -> None:
    def answer(question: str) -> httpx.Response:
        if question == QUESTIONS["consumer_lag"]:
            return result(({}, "7"))
        return result(({}, "NaN")) if question == QUESTIONS["error_ratio"] else result()

    values = await prometheus(answer).values()
    assert values.pop("consumer_lag") == 7
    assert set(values.values()) == {None}


async def test_processes() -> None:
    found = await prometheus(
        lambda _: result(({"instance": "risk:8000"}, "0"), ({"instance": "ledger:8000"}, "1"))
    ).processes()
    assert found == [("ledger", True), ("risk", False)]


@pytest.mark.parametrize("answer", [httpx.Response(500), httpx.Response(200, text="no JSON")])
async def test_no_answer_is_an_error(answer: httpx.Response) -> None:
    with pytest.raises(ApiError) as error:
        await prometheus(lambda _: answer).values()
    assert error.value.status == 503
