"""Creates Kafka topics from `infrastructure/kafka/topics.yaml` and updates their retention. Safe to repeat."""

import os
import sys
import time
from pathlib import Path

import yaml
from confluent_kafka import KafkaError, KafkaException
from confluent_kafka.admin import (  # type: ignore[attr-defined]
    AdminClient,
    AlterConfigOpType,
    ConfigEntry,
    ConfigResource,
    NewTopic,
    ResourceType,
)


def apply(servers: str, path: Path, replication: int) -> None:
    wanted = yaml.safe_load(path.read_text("utf-8"))
    admin = AdminClient({"bootstrap.servers": servers})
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


if __name__ == "__main__":
    apply(os.environ["DTPS_KAFKA_SERVERS"], Path(sys.argv[1]), int(os.environ.get("DTPS_KAFKA_REPLICATION", "1")))
