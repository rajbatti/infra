#!/usr/bin/env bash
# Create a Kafka topic in the running "kafka" container.
#
# Usage:   ./create-topic.sh <topic> [partitions] [retention-hours]
# Example: ./create-topic.sh ws-events 10
#          ./create-topic.sh ws-events 10 24
set -euo pipefail

TOPIC="${1:?Usage: $0 <topic> [partitions] [retention-hours]}"
PARTITIONS="${2:-10}"
RETENTION_HOURS="${3:-168}"
RETENTION_MS=$(( RETENTION_HOURS * 60 * 60 * 1000 ))

BIN=/opt/kafka/bin
BOOTSTRAP=localhost:9092

docker exec kafka "$BIN/kafka-topics.sh" \
  --bootstrap-server "$BOOTSTRAP" \
  --create --if-not-exists \
  --topic "$TOPIC" \
  --partitions "$PARTITIONS" \
  --replication-factor 1 \
  --config "retention.ms=$RETENTION_MS"

echo
docker exec kafka "$BIN/kafka-topics.sh" \
  --bootstrap-server "$BOOTSTRAP" \
  --describe --topic "$TOPIC"
