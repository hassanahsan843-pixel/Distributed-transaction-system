import sys

import pytest


def pytest_sessionfinish(session: pytest.Session) -> None:
    support = sys.modules.get("support")
    if support is None or not support.succeeded:
        return
    recorded = sum(support.succeeded.values())
    print(f"\n{len(support.succeeded)} changing routes succeeded in these tests, {recorded} wrote an audit record")
    # scripts/check.sh reads these lines, because each group of tests sees only its own part
    for route in sorted(support.offered):
        print(f"{'used' if route in support.succeeded else 'unused'} route: {route}")
    if missing := support.without_a_record():
        print("WITHOUT AN AUDIT RECORD: " + ", ".join(missing))
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
