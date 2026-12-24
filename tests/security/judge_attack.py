"""Reads what the attack scan found, and whether it attacked at all."""

import json
import re
import sys
from collections import Counter
from pathlib import Path

import yaml

NAMES = {"3": "HIGH", "2": "MEDIUM", "1": "low", "0": "information"}


def main(folder: Path, accepted_file: Path) -> None:
    accepted = {str(a["id"]): a["reason"] for a in yaml.safe_load(accepted_file.read_text("utf-8")) or []}
    bad = False
    for path in sorted(folder.glob("*.json")):
        for site in json.loads(path.read_text("utf-8"))["site"]:
            for alert in site["alerts"]:
                rule = str(alert["pluginid"])
                serious = alert["riskcode"] in {"2", "3"} and rule not in accepted
                bad |= serious
                note = "NOT ACCEPTED" if serious else accepted.get(rule, "")
                print(
                    f"{path.stem:16} {NAMES[alert['riskcode']]:12} {alert['count']:>5} x {rule}", alert["alert"], note
                )
                for instance in alert["instances"][:3] if serious else []:
                    print(f"      {instance['method']} {instance['uri']} {instance.get('evidence', '')[:120]}")

    line = re.compile(r'http_requests_total\{.*?status="(\d+)".*?\} ([\d.e+]+)')

    # Both files are the metrics of all services, before and after
    def answers(name: str) -> Counter[str]:
        found: Counter[str] = Counter()
        for status, value in line.findall((folder / name).read_text("utf-8")):
            found[status] += int(float(value))
        return found

    given = answers("after.txt") - answers("before.txt")
    total = sum(given.values())
    print("answers during the scan:", dict(sorted(given.items())))
    stopped = given["401"] + given["429"]
    if total < 5000 or stopped * 2 > total:
        sys.exit(f"the scan proves nothing: {total} requests, and {stopped} of them were stopped at the door")
    if given["500"]:
        sys.exit(f"{given['500']} requests ended with 500, so the program did not expect them")
    if bad:
        sys.exit("there are findings that nobody has accepted")
    print("PASSED")


main(Path(sys.argv[1]), Path(sys.argv[2]))
