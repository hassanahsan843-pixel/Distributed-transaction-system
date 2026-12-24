"""Shows which packages use the processor time of a transfer. All services run in one process, without Kafka.

scripts/check.sh cannot run it, because it is not a test. See .github/workflows/measure.yml.
"""

import asyncio
import cProfile
import pstats
import re
import time
from collections import Counter

from bank import Bank, opened

ROUNDS, PAIRS = 20, 10
PACKAGE = re.compile(r"site-packages/([^/]+)|(dtps_kit/\w+|\w+_service)|python3\.14/(?!site-packages)([^/]+)")


async def send(bank: Bank, accounts: list[str], rounds: int) -> None:
    for _ in range(rounds):
        await asyncio.gather(*(bank.transfer(accounts[i], accounts[i + PAIRS], "1.00") for i in range(PAIRS)))


async def main() -> None:
    async with opened(risk=True, check=False) as bank:
        accounts = [await bank.account("5000.00") for _ in range(2 * PAIRS)]
        await send(bank, accounts, 2)
        await bank.settle()
        count = ROUNDS * PAIRS
        for profile in (None, cProfile.Profile()):
            wall, used = time.perf_counter(), time.process_time()
            if profile:
                profile.enable()
            await send(bank, accounts, ROUNDS)
            accepted = time.process_time() - used
            await bank.settle()
            if profile:
                profile.disable()
            used = time.process_time() - used
            print(
                f"{'profiled' if profile else 'plain'}: {used / count * 1000:.1f} ms of processor time for each transfer,"
                f" {accepted / count * 1000:.1f} of them to accept it; {time.perf_counter() - wall:.1f} s in all"
            )
            if profile:
                report(profile, count)


def report(profile: cProfile.Profile, count: int) -> None:
    packages: Counter[str] = Counter()
    stats = pstats.Stats(profile)
    for (file, _, name), row in stats.stats.items():  # type: ignore[attr-defined]
        found = PACKAGE.search(file)
        packages[next(filter(None, found.groups())) if found else name[:60]] += row[2]
    for package, seconds in packages.most_common(35):
        print(f"{seconds / count * 1000:8.2f} ms  {package}")
    stats.sort_stats("cumtime").print_stats("dtps_kit|_service", 45)


if __name__ == "__main__":
    asyncio.run(main())
