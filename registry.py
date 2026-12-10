"""Local persistent registry for master and auto-created parent groups."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager, closing
from datetime import date, datetime
from pathlib import Path
from typing import Iterable, Iterator


DEFAULT_REGISTRY_PATH = Path(__file__).resolve().parent / "data" / "master_registry.sqlite3"


class MasterRegistry:
    def __init__(self, path: Path = DEFAULT_REGISTRY_PATH) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as conn:
            conn.executescript(
                """
                PRAGMA foreign_keys = ON;
                CREATE TABLE IF NOT EXISTS groups (
                    group_name TEXT PRIMARY KEY,
                    source TEXT NOT NULL CHECK (source IN ('Master', 'Auto-created')),
                    created_date TEXT NOT NULL,
                    last_used_date TEXT NOT NULL,
                    times_used INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS members (
                    group_name TEXT NOT NULL REFERENCES groups(group_name) ON DELETE CASCADE,
                    member_name TEXT NOT NULL,
                    PRIMARY KEY (group_name, member_name)
                );
                """
            )

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _backup_before_save(self) -> None:
        if not self.path.exists() or self.path.stat().st_size == 0:
            return
        backup_dir = self.path.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup_path = backup_dir / f"master_registry-{stamp}.sqlite3"
        with closing(sqlite3.connect(self.path, timeout=30)) as source, closing(sqlite3.connect(backup_path)) as target:
            source.backup(target)

    def get_groups(self) -> list[dict[str, object]]:
        with self._connection() as conn:
            rows = conn.execute(
                """
                SELECT g.group_name, g.source, g.created_date, g.last_used_date,
                       g.times_used, m.member_name
                FROM groups AS g
                LEFT JOIN members AS m ON m.group_name = g.group_name
                ORDER BY g.group_name COLLATE NOCASE, m.member_name COLLATE NOCASE
                """
            ).fetchall()
        groups: dict[str, dict[str, object]] = {}
        for group_name, source, created, last_used, times_used, member_name in rows:
            item = groups.setdefault(
                group_name,
                {
                    "group_name": group_name,
                    "source": source,
                    "created_date": created,
                    "last_used_date": last_used,
                    "times_used": int(times_used),
                    "members": [],
                },
            )
            if member_name is not None:
                item["members"].append(member_name)
        return list(groups.values())

    def get_master_items(self) -> list[tuple[str, str]]:
        items: list[tuple[str, str]] = []
        for group in self.get_groups():
            group_name = str(group["group_name"])
            items.append((group_name, group_name))
            items.extend((str(member), group_name) for member in group["members"])
        return items

    def status(self) -> dict[str, int]:
        with self._connection() as conn:
            total, master, auto = conn.execute(
                """
                SELECT COUNT(*),
                       SUM(CASE WHEN source = 'Master' THEN 1 ELSE 0 END),
                       SUM(CASE WHEN source = 'Auto-created' THEN 1 ELSE 0 END)
                FROM groups
                """
            ).fetchone()
        return {
            "groups": int(total or 0),
            "master": int(master or 0),
            "auto_created": int(auto or 0),
        }

    def merge_master(self, items: Iterable[str | tuple[str, str]]) -> None:
        records: list[tuple[str, str | None]] = []
        for item in items:
            if isinstance(item, tuple) and len(item) == 2:
                member_name, group_name = str(item[0]).strip(), str(item[1]).strip()
                if group_name:
                    records.append((group_name, None))
                    if member_name and member_name != group_name:
                        records.append((group_name, member_name))
            else:
                group_name = str(item).strip()
                if group_name:
                    records.append((group_name, None))
        if not records:
            return

        self._backup_before_save()
        today = date.today().isoformat()
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for group_name, member_name in records:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO groups
                        (group_name, source, created_date, last_used_date, times_used)
                    VALUES (?, 'Master', ?, ?, 0)
                    """,
                    (group_name, today, today),
                )
                if member_name is not None:
                    conn.execute(
                        "INSERT OR IGNORE INTO members (group_name, member_name) VALUES (?, ?)",
                        (group_name, member_name),
                    )

    def save_run(
        self,
        group_updates: Iterable[tuple[str, str, str]],
    ) -> None:
        updates = list(group_updates)
        if not updates:
            return
        self._backup_before_save()
        today = date.today().isoformat()
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for group_name, source, member_name in updates:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO groups
                        (group_name, source, created_date, last_used_date, times_used)
                    VALUES (?, ?, ?, ?, 0)
                    """,
                    (group_name, source, today, today),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO members (group_name, member_name) VALUES (?, ?)",
                    (group_name, member_name),
                )
                conn.execute(
                    "UPDATE groups SET last_used_date = ?, times_used = times_used + 1 WHERE group_name = ?",
                    (today, group_name),
                )

    def rename_group(self, old_name: str, new_name: str) -> None:
        old_name = old_name.strip()
        new_name = new_name.strip()
        if not old_name or not new_name:
            raise ValueError("Both the current and new group names are required.")
        if old_name == new_name:
            return

        with self._connection() as conn:
            row = conn.execute(
                "SELECT source, created_date, last_used_date, times_used FROM groups WHERE group_name = ?",
                (old_name,),
            ).fetchone()
            if row is None:
                raise ValueError(f"Group '{old_name}' was not found.")
            conflict = conn.execute(
                "SELECT group_name FROM groups WHERE group_name = ? COLLATE NOCASE",
                (new_name,),
            ).fetchone()
            if conflict is not None and conflict[0] != old_name:
                raise ValueError(f"Group '{new_name}' already exists; merge the groups instead.")

        self._backup_before_save()
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT source, created_date, last_used_date, times_used FROM groups WHERE group_name = ?",
                (old_name,),
            ).fetchone()
            if row is None:
                raise ValueError(f"Group '{old_name}' was not found.")
            source, created_date, last_used_date, times_used = row
            conn.execute(
                """
                INSERT INTO groups (group_name, source, created_date, last_used_date, times_used)
                VALUES (?, ?, ?, ?, ?)
                """,
                (new_name, source, created_date, last_used_date, times_used),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO members (group_name, member_name)
                SELECT ?, member_name FROM members WHERE group_name = ?
                """,
                (new_name, old_name),
            )
            conn.execute("DELETE FROM groups WHERE group_name = ?", (old_name,))

    def merge_groups(self, source_name: str, survivor_name: str) -> None:
        source_name = source_name.strip()
        survivor_name = survivor_name.strip()
        if not source_name or not survivor_name or source_name == survivor_name:
            raise ValueError("Choose two different groups to merge.")
        with self._connection() as conn:
            source = conn.execute(
                "SELECT source, created_date, last_used_date, times_used FROM groups WHERE group_name = ?",
                (source_name,),
            ).fetchone()
            survivor = conn.execute(
                "SELECT source, created_date, last_used_date, times_used FROM groups WHERE group_name = ?",
                (survivor_name,),
            ).fetchone()
        if source is None or survivor is None:
            raise ValueError("Both groups must exist before they can be merged.")

        self._backup_before_save()
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            source = conn.execute(
                "SELECT source, created_date, last_used_date, times_used FROM groups WHERE group_name = ?",
                (source_name,),
            ).fetchone()
            survivor = conn.execute(
                "SELECT source, created_date, last_used_date, times_used FROM groups WHERE group_name = ?",
                (survivor_name,),
            ).fetchone()
            if source is None or survivor is None:
                raise ValueError("Both groups must exist before they can be merged.")
            source_type, source_created, source_used, source_times = source
            survivor_type, survivor_created, survivor_used, survivor_times = survivor
            merged_source = (
                "Master" if "Master" in {source_type, survivor_type} else "Auto-created"
            )
            created = min(source_created, survivor_created)
            last_used = max(source_used, survivor_used)
            conn.execute(
                """
                UPDATE groups
                SET source = ?, created_date = ?, last_used_date = ?, times_used = ?
                WHERE group_name = ?
                """,
                (
                    merged_source,
                    created,
                    last_used,
                    source_times + survivor_times,
                    survivor_name,
                ),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO members (group_name, member_name)
                SELECT ?, member_name FROM members WHERE group_name = ?
                """,
                (survivor_name, source_name),
            )
            conn.execute("DELETE FROM groups WHERE group_name = ?", (source_name,))

    def remove_group(self, group_name: str) -> None:
        group_name = group_name.strip()
        with self._connection() as conn:
            row = conn.execute(
                "SELECT source FROM groups WHERE group_name = ?",
                (group_name,),
            ).fetchone()
        if row is None:
            raise ValueError(f"Group '{group_name}' was not found.")
        if row[0] == "Master":
            raise ValueError("Master groups cannot be deleted; merge the group instead.")

        self._backup_before_save()
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT source FROM groups WHERE group_name = ?",
                (group_name,),
            ).fetchone()
            if row is None:
                raise ValueError(f"Group '{group_name}' was not found.")
            if row[0] == "Master":
                raise ValueError("Master groups cannot be deleted; merge the group instead.")
            conn.execute("DELETE FROM groups WHERE group_name = ?", (group_name,))
