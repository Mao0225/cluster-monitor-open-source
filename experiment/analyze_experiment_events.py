from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


EVENT_COLUMNS = [
    "timestamp",
    "timestamp_epoch_ms",
    "monotonic_time",
    "site_id",
    "device_id",
    "event",
    "leader_device_id",
    "previous_leader_device_id",
    "peer_device_id",
    "camera_uuid",
    "changed_camera_uuids",
    "assigned_camera_count",
    "online_device_count",
    "cpu_usage",
    "cpu_temp",
    "memory_used",
    "memory_total",
    "memory_used_percent",
    "disk_used",
    "disk_total",
    "disk_used_percent",
    "agent_rss_mib",
    "hls_process_count",
    "hls_rss_mib_total",
    "error",
]

SUMMARY_COLUMNS = [
    "site_id",
    "event_window_start",
    "event_window_end",
    "leader_change_count",
    "assignment_change_count",
    "peer_timeout_count",
    "snapshot_success_count",
    "snapshot_failure_count",
    "heartbeat_count",
    "avg_cpu_usage",
    "max_cpu_usage",
    "avg_memory_used_percent",
    "max_memory_used_percent",
    "avg_agent_rss_mib",
    "max_agent_rss_mib",
    "avg_hls_rss_mib_total",
    "max_hls_rss_mib_total",
]

FAILOVER_COLUMNS = [
    "site_id",
    "failure_injected_timestamp",
    "failure_label",
    "peer_detection_latency_seconds",
    "peer_timeout_timestamp",
    "peer_device_id",
    "leader_changed_timestamp",
    "leader_switch_latency_from_failure_seconds",
    "leader_switch_latency_seconds",
    "assignment_changed_timestamp",
    "camera_takeover_latency_from_failure_seconds",
    "camera_takeover_latency_seconds",
    "forwarding_updated_timestamp",
    "forwarding_update_latency_from_failure_seconds",
    "forwarding_update_latency_seconds",
    "hls_stream_started_timestamp",
    "hls_recovery_latency_from_failure_seconds",
    "hls_recovery_latency_seconds",
]


def main() -> int:
    args = parse_args()
    events = load_events(args.inputs)
    events.sort(key=lambda item: (safe_float(item.get("timestamp_epoch_ms")), safe_float(item.get("monotonic_time"))))

    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    write_csv(output_dir / "experiment_events_flat.csv", EVENT_COLUMNS, [flatten_event(event) for event in events])
    write_csv(output_dir / "experiment_summary.csv", SUMMARY_COLUMNS, build_summary_rows(events))
    write_csv(output_dir / "experiment_failover_windows.csv", FAILOVER_COLUMNS, build_failover_rows(events))

    print(f"loaded_events={len(events)}")
    print(f"output_dir={output_dir}")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Analyze raspi_agent experiment JSONL logs")
    parser.add_argument("inputs", nargs="+", type=Path, help="JSONL files copied from Raspberry Pi nodes")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("experiment_results"),
        help="Directory for generated CSV files",
    )
    return parser.parse_args()


def load_events(paths: list[Path]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for path in paths:
        with path.open("r", encoding="utf-8") as file:
            for line_number, line in enumerate(file, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"invalid JSON in {path}:{line_number}: {exc}") from exc
                if not isinstance(event, dict):
                    continue
                events.append(event)
    return events


def flatten_event(event: dict[str, Any]) -> dict[str, Any]:
    details = event.get("details")
    if not isinstance(details, dict):
        details = {}

    agent_process = details.get("agent_process")
    if not isinstance(agent_process, dict):
        agent_process = {}

    hls_processes = details.get("hls_processes")
    has_hls_sample = isinstance(hls_processes, list)
    if not has_hls_sample:
        hls_processes = []
    hls_rss_values = [safe_float(item.get("rss_mib"), default=None) for item in hls_processes if isinstance(item, dict)]
    hls_rss_values = [value for value in hls_rss_values if value is not None]

    memory_used = details.get("memory_used")
    memory_total = details.get("memory_total")
    disk_used = details.get("disk_used")
    disk_total = details.get("disk_total")

    return {
        "timestamp": event.get("timestamp"),
        "timestamp_epoch_ms": event.get("timestamp_epoch_ms"),
        "monotonic_time": event.get("monotonic_time"),
        "site_id": event.get("site_id"),
        "device_id": event.get("device_id"),
        "event": event.get("event"),
        "leader_device_id": details.get("leader_device_id"),
        "previous_leader_device_id": details.get("previous_leader_device_id"),
        "peer_device_id": details.get("peer_device_id"),
        "camera_uuid": details.get("camera_uuid"),
        "changed_camera_uuids": json.dumps(details.get("changed_camera_uuids") or [], ensure_ascii=False),
        "assigned_camera_count": details.get("assigned_camera_count"),
        "online_device_count": details.get("online_device_count"),
        "cpu_usage": details.get("cpu_usage"),
        "cpu_temp": details.get("cpu_temp"),
        "memory_used": memory_used,
        "memory_total": memory_total,
        "memory_used_percent": calculate_percent(memory_used, memory_total),
        "disk_used": disk_used,
        "disk_total": disk_total,
        "disk_used_percent": calculate_percent(disk_used, disk_total),
        "agent_rss_mib": agent_process.get("rss_mib"),
        "hls_process_count": len(hls_processes) if has_hls_sample else None,
        "hls_rss_mib_total": round(sum(hls_rss_values), 3) if hls_rss_values else None,
        "error": details.get("error"),
    }


def build_summary_rows(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        grouped[str(event.get("site_id") or "unknown")].append(event)

    for site_id, site_events in sorted(grouped.items()):
        flat_rows = [flatten_event(event) for event in site_events]
        counts = Counter(str(event.get("event")) for event in site_events)
        rows.append(
            {
                "site_id": site_id,
                "event_window_start": min((row.get("timestamp") for row in flat_rows if row.get("timestamp")), default=""),
                "event_window_end": max((row.get("timestamp") for row in flat_rows if row.get("timestamp")), default=""),
                "leader_change_count": counts["leader_changed"],
                "assignment_change_count": counts["assignment_changed"],
                "peer_timeout_count": counts["peer_timeout"],
                "snapshot_success_count": counts["snapshot_capture_uploaded"],
                "snapshot_failure_count": counts["snapshot_capture_failed"],
                "heartbeat_count": counts["heartbeat_uploaded"],
                "avg_cpu_usage": average(row.get("cpu_usage") for row in flat_rows),
                "max_cpu_usage": maximum(row.get("cpu_usage") for row in flat_rows),
                "avg_memory_used_percent": average(row.get("memory_used_percent") for row in flat_rows),
                "max_memory_used_percent": maximum(row.get("memory_used_percent") for row in flat_rows),
                "avg_agent_rss_mib": average(row.get("agent_rss_mib") for row in flat_rows),
                "max_agent_rss_mib": maximum(row.get("agent_rss_mib") for row in flat_rows),
                "avg_hls_rss_mib_total": average(row.get("hls_rss_mib_total") for row in flat_rows),
                "max_hls_rss_mib_total": maximum(row.get("hls_rss_mib_total") for row in flat_rows),
            }
        )
    return rows


def build_failover_rows(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        grouped[str(event.get("site_id") or "unknown")].append(event)

    for site_id, site_events in sorted(grouped.items()):
        ordered = sorted(site_events, key=event_sort_key)
        last_failure_injected: dict[str, Any] | None = None
        for index, event in enumerate(ordered):
            if event.get("event") == "failure_injected":
                last_failure_injected = event
                continue
            if event.get("event") != "peer_timeout":
                continue

            timeout_time = event_time(event)
            following = [item for item in ordered[index + 1 :] if event_time(item) >= timeout_time]
            leader_changed = first_event(following, "leader_changed")
            assignment_changed = first_event(following, "assignment_changed")
            forwarding_updated = first_event(following, "forwarding_updated")
            hls_started = first_event(following, "hls_stream_started")
            details = event.get("details") if isinstance(event.get("details"), dict) else {}
            failure_details = (
                last_failure_injected.get("details")
                if last_failure_injected and isinstance(last_failure_injected.get("details"), dict)
                else {}
            )

            rows.append(
                {
                    "site_id": site_id,
                    "failure_injected_timestamp": (last_failure_injected or {}).get("timestamp"),
                    "failure_label": failure_details.get("label"),
                    "peer_detection_latency_seconds": latency_seconds(last_failure_injected, event),
                    "peer_timeout_timestamp": event.get("timestamp"),
                    "peer_device_id": details.get("peer_device_id"),
                    "leader_changed_timestamp": (leader_changed or {}).get("timestamp"),
                    "leader_switch_latency_from_failure_seconds": latency_seconds(last_failure_injected, leader_changed),
                    "leader_switch_latency_seconds": latency_seconds(event, leader_changed),
                    "assignment_changed_timestamp": (assignment_changed or {}).get("timestamp"),
                    "camera_takeover_latency_from_failure_seconds": latency_seconds(
                        last_failure_injected,
                        assignment_changed,
                    ),
                    "camera_takeover_latency_seconds": latency_seconds(event, assignment_changed),
                    "forwarding_updated_timestamp": (forwarding_updated or {}).get("timestamp"),
                    "forwarding_update_latency_from_failure_seconds": latency_seconds(
                        last_failure_injected,
                        forwarding_updated,
                    ),
                    "forwarding_update_latency_seconds": latency_seconds(event, forwarding_updated),
                    "hls_stream_started_timestamp": (hls_started or {}).get("timestamp"),
                    "hls_recovery_latency_from_failure_seconds": latency_seconds(last_failure_injected, hls_started),
                    "hls_recovery_latency_seconds": latency_seconds(event, hls_started),
                }
            )
    return rows


def first_event(events: list[dict[str, Any]], event_name: str) -> dict[str, Any] | None:
    return next((event for event in events if event.get("event") == event_name), None)


def event_sort_key(event: dict[str, Any]) -> tuple[float, float]:
    return safe_float(event.get("timestamp_epoch_ms")), safe_float(event.get("monotonic_time"))


def event_time(event: dict[str, Any]) -> float:
    epoch_ms = safe_float(event.get("timestamp_epoch_ms"), default=-1.0)
    if epoch_ms >= 0.0:
        return epoch_ms / 1000.0
    return safe_float(event.get("monotonic_time"))


def latency_seconds(start_event: dict[str, Any] | None, end_event: dict[str, Any] | None) -> float | None:
    if not start_event or not end_event:
        return None
    return round(max(0.0, event_time(end_event) - event_time(start_event)), 3)


def write_csv(path: Path, columns: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def calculate_percent(used: Any, total: Any) -> float | None:
    used_value = safe_float(used, default=-1.0)
    total_value = safe_float(total, default=0.0)
    if used_value < 0.0 or total_value <= 0.0:
        return None
    return round(max(0.0, min(100.0, used_value * 100.0 / total_value)), 2)


def average(values: Any) -> float | None:
    numbers = [safe_float(value, default=None) for value in values]
    numbers = [value for value in numbers if value is not None]
    if not numbers:
        return None
    return round(sum(numbers) / len(numbers), 3)


def maximum(values: Any) -> float | None:
    numbers = [safe_float(value, default=None) for value in values]
    numbers = [value for value in numbers if value is not None]
    if not numbers:
        return None
    return round(max(numbers), 3)


def safe_float(value: Any, default: float | None = 0.0) -> float | None:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


if __name__ == "__main__":
    raise SystemExit(main())
