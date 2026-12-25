"""Creates Kafka topics from `infrastructure/kafka/topics.yaml` and updates their retention. Safe to repeat."""

import json
import os
import sys
import time
from collections.abc import Mapping
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

import yaml
from confluent_kafka import KafkaError, KafkaException
from confluent_kafka.admin import (  # type: ignore[attr-defined]
    AclBinding,
    AclBindingFilter,
    AclOperation,
    AclPermissionType,
    AdminClient,
    AlterConfigOpType,
    ConfigEntry,
    ConfigResource,
    NewTopic,
    ResourcePatternType,
    ResourceType,
    ScramCredentialInfo,
    ScramMechanism,
    UserScramCredentialAlteration,
    UserScramCredentialUpsertion,
)

from dtps_kit.settings import kafka_connection


def permissions(wanted: Mapping[str, Any]) -> set[tuple[str, str, str, str]]:
    """Who may do what: user, operation, kind of thing, name. A name that ends with `-` stands for all that begin so."""
    allowed = set()
    for user, given in wanted["access"].items():
        own = [f"{user}.retry.v1", f"{user}.dlq.v1"]
        lists = {
            "WRITE": ["dtps.audit.events.v1", *own, *given.get("writes", [])],
            "READ": [*own, *given["reads"]] if "reads" in given else [],
        }
        for operation, patterns in lists.items():
            names = {t for t in wanted["topics"] for pattern in patterns if fnmatchcase(t, pattern)}
            allowed |= {(user, operation, "TOPIC", name) for name in names}
        if "reads" in given:
            allowed.add((user, "READ", "GROUP", given.get("groups", user)))
    return allowed


def grant(admin: AdminClient, wanted: Mapping[str, Any], passwords: Mapping[str, str]) -> None:
    """Sets the logins, and leaves exactly the permissions of the file."""
    logins: list[UserScramCredentialAlteration] = [
        UserScramCredentialUpsertion(user, ScramCredentialInfo(ScramMechanism.SCRAM_SHA_512, 8192), password.encode())
        for user, password in passwords.items()
    ]
    for login in admin.alter_user_scram_credentials(logins).values():
        login.result(40)

    def binding(user: str, operation: str, kind: str, name: str) -> AclBinding:
        pattern = ResourcePatternType.PREFIXED if name.endswith("-") else ResourcePatternType.LITERAL
        return AclBinding(
            ResourceType[kind], name, pattern, f"User:{user}", "*", AclOperation[operation], AclPermissionType.ALLOW
        )

    rules = {binding(*rule) for rule in permissions(wanted)}
    anything = AclBindingFilter(
        ResourceType.ANY,
        None,  # type: ignore[arg-type]  # any name
        ResourcePatternType.ANY,
        None,  # type: ignore[arg-type]  # any user
        None,  # type: ignore[arg-type]  # any address
        AclOperation.ANY,
        AclPermissionType.ANY,
    )
    existing = set(admin.describe_acls(anything).result(40))
    for done in admin.create_acls(list(rules - existing)).values() if rules - existing else []:
        done.result(40)
    for old in existing - rules:
        exactly = AclBindingFilter(
            old.restype,
            old.name,
            old.resource_pattern_type,
            old.principal,
            old.host,
            old.operation,
            old.permission_type,
        )
        admin.delete_acls([exactly])[exactly].result(40)


def apply(connection: dict[str, str], path: Path, replication: int, passwords: Mapping[str, str] | None = None) -> None:
    wanted = yaml.safe_load(path.read_text("utf-8"))
    admin = AdminClient(dict(connection))
    for attempt in range(30):
        try:
            existing = admin.list_topics(timeout=5).topics
            break
        except KafkaException:
            if attempt == 29:
                raise
            time.sleep(1)
    new, resources = [], []
    for name, given in wanted["topics"].items():
        days = given.get("retention_days", wanted["defaults"]["retention_days"])
        retention = str(days * 86_400_000)
        if name in existing:
            if (now := len(existing[name].partitions)) != given["partitions"]:
                # More partitions would send a key to another partition and break its order
                sys.exit(f"{name} has {now} partitions instead of {given['partitions']}. Change it by hand")
            entry = ConfigEntry("retention.ms", retention, incremental_operation=AlterConfigOpType.SET)
            resources.append(ConfigResource(ResourceType.TOPIC, name, incremental_configs=[entry]))
            continue
        config = {"retention.ms": retention, "min.insync.replicas": str(min(2, replication))}
        new.append(NewTopic(name, given["partitions"], replication, config=config))
    futures = admin.create_topics(new, request_timeout=30) if new else {}
    for future in [*futures.values(), *(admin.incremental_alter_configs(resources) if resources else {}).values()]:
        try:
            future.result(40)
        except KafkaException as error:
            if error.args[0].code() != KafkaError.TOPIC_ALREADY_EXISTS:
                raise
    if passwords:
        grant(admin, wanted, passwords)


if __name__ == "__main__":
    folder = Path(os.environ.get("DTPS_SECRETS_DIR", "/nowhere"))
    given = folder / "passwords.json"  # only where Kafka has logins
    logins = json.loads(given.read_text("utf-8")) if given.exists() else {}
    servers = kafka_connection(os.environ["DTPS_KAFKA_SERVERS"], "admin", logins.pop("admin", ""))
    if logins:
        servers["sasl.mechanism"] = "PLAIN"  # the administrator uses the way of the servers among each other
    apply(servers, Path(sys.argv[1]), int(os.environ.get("DTPS_KAFKA_REPLICATION", "1")), logins)
