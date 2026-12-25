import sys

import pytest


def pytest_sessionfinish(session: pytest.Session) -> None:
    support = sys.modules.get("support")
    if support is None or not support.succeeded:
        return
    recorded = sum(support.succeeded.values())
    print(f"\n{len(support.succeeded)} changing routes succeeded in these tests, {recorded} wrote an audit record")
    if unused := sorted(support.offered - set(support.succeeded)):
        print("not used here, or never with success: " + ", ".join(unused))
    if missing := support.without_a_record():
        print("WITHOUT AN AUDIT RECORD: " + ", ".join(missing))
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
