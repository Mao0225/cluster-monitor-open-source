from __future__ import annotations

from sqlalchemy import Engine, inspect, text


def ensure_schema_compatibility(engine: Engine) -> None:
    """Apply small SQLite compatibility fixes for existing local databases."""
    if engine.dialect.name != "sqlite":
        return

    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())

    with engine.begin() as connection:
        if "snapshots" in table_names:
            snapshot_columns = {column["name"] for column in inspector.get_columns("snapshots")}
            if "smoke" in snapshot_columns:
                connection.execute(text("ALTER TABLE snapshots DROP COLUMN smoke"))

        if "raspi_status" in table_names:
            status_columns = {column["name"] for column in inspector.get_columns("raspi_status")}
            add_sql = {
                "cluster_enabled": "ALTER TABLE raspi_status ADD COLUMN cluster_enabled BOOLEAN NOT NULL DEFAULT 0",
                "cluster_site_id": "ALTER TABLE raspi_status ADD COLUMN cluster_site_id VARCHAR(100)",
                "cluster_leader_device_id": "ALTER TABLE raspi_status ADD COLUMN cluster_leader_device_id INTEGER",
                "cluster_role": "ALTER TABLE raspi_status ADD COLUMN cluster_role VARCHAR(20)",
                "cluster_score": "ALTER TABLE raspi_status ADD COLUMN cluster_score FLOAT",
                "cluster_assigned_camera_uuids": "ALTER TABLE raspi_status ADD COLUMN cluster_assigned_camera_uuids TEXT",
                "cluster_online_device_ids": "ALTER TABLE raspi_status ADD COLUMN cluster_online_device_ids TEXT",
            }
            for column_name, statement in add_sql.items():
                if column_name not in status_columns:
                    connection.execute(text(statement))
