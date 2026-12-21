import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


class LectureDB:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS subjects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT (datetime('now'))
                );

                CREATE TABLE IF NOT EXISTS lectures (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    subject_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    channel_id TEXT,
                    message_id INTEGER,
                    channel_username TEXT,
                    resource_type TEXT NOT NULL DEFAULT 'post',
                    external_url TEXT,
                    notes TEXT,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    FOREIGN KEY (subject_id) REFERENCES subjects(id) ON DELETE CASCADE
                );

                CREATE UNIQUE INDEX IF NOT EXISTS idx_lectures_channel_msg
                ON lectures(channel_id, message_id)
                WHERE channel_id IS NOT NULL AND message_id IS NOT NULL;

                CREATE INDEX IF NOT EXISTS idx_lectures_subject
                ON lectures(subject_id, id);

                CREATE TABLE IF NOT EXISTS lecture_files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    lecture_id INTEGER NOT NULL,
                    channel_id TEXT NOT NULL,
                    message_id INTEGER NOT NULL,
                    channel_username TEXT,
                    resource_type TEXT NOT NULL DEFAULT 'pdf',
                    label TEXT,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    FOREIGN KEY (lecture_id) REFERENCES lectures(id) ON DELETE CASCADE
                );

                CREATE UNIQUE INDEX IF NOT EXISTS idx_lecture_files_unique
                ON lecture_files(lecture_id, channel_id, message_id);
                """
            )

    # ---------- Subjects ----------

    def add_subject(self, name: str) -> tuple[dict[str, Any], bool]:
        clean = " ".join(name.split()).strip()
        if not clean:
            raise ValueError("Subject name cannot be empty.")
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM subjects WHERE LOWER(name) = LOWER(?)", (clean,)
            ).fetchone()
            if existing:
                return dict(existing), False
            cursor = conn.execute(
                "INSERT INTO subjects (name) VALUES (?)", (clean,)
            )
            row = conn.execute(
                "SELECT * FROM subjects WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
            return dict(row), True

    def get_or_create_subject(self, name: str) -> tuple[dict[str, Any], bool]:
        return self.add_subject(name)

    def get_subject(self, subject_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM subjects WHERE id = ?", (subject_id,)
            ).fetchone()
            return dict(row) if row else None

    def find_subject_by_name(self, name: str) -> dict[str, Any] | None:
        clean = " ".join(name.split()).strip()
        if not clean:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM subjects WHERE LOWER(name) = LOWER(?)", (clean,)
            ).fetchone()
            return dict(row) if row else None

    def list_subjects_with_counts(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT s.id, s.name, s.sort_order, s.created_at,
                       COUNT(l.id) AS lecture_count
                FROM subjects s
                LEFT JOIN lectures l ON l.subject_id = s.id
                GROUP BY s.id
                ORDER BY s.sort_order ASC, LOWER(s.name) ASC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def rename_subject(self, subject_id: int, new_name: str) -> dict[str, Any]:
        clean = " ".join(new_name.split()).strip()
        if not clean:
            raise ValueError("New subject name cannot be empty.")
        with self._connect() as conn:
            conflict = conn.execute(
                "SELECT id FROM subjects WHERE LOWER(name) = LOWER(?) AND id != ?",
                (clean, subject_id),
            ).fetchone()
            if conflict:
                raise ValueError(f"Subject '{clean}' already exists.")
            conn.execute(
                "UPDATE subjects SET name = ? WHERE id = ?", (clean, subject_id)
            )
            row = conn.execute(
                "SELECT * FROM subjects WHERE id = ?", (subject_id,)
            ).fetchone()
            if not row:
                raise ValueError("Subject not found.")
            return dict(row)

    def delete_subject(self, subject_id: int) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM subjects WHERE id = ?", (subject_id,)
            )
            return cursor.rowcount > 0

    # ---------- Lectures ----------

    def find_lecture_by_source(
        self, channel_id: str | int, message_id: int
    ) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT l.*, s.name AS subject_name
                FROM lectures l
                JOIN subjects s ON s.id = l.subject_id
                WHERE l.channel_id = ? AND l.message_id = ?
                """,
                (str(channel_id), int(message_id)),
            ).fetchone()
            return dict(row) if row else None

    def add_lecture(
        self,
        subject_id: int,
        title: str,
        channel_id: str | int | None = None,
        message_id: int | None = None,
        channel_username: str | None = None,
        resource_type: str = "post",
        external_url: str | None = None,
        notes: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        clean_title = " ".join(title.split()).strip()
        if not clean_title:
            raise ValueError("Lecture title cannot be empty.")

        norm_channel_id = str(channel_id) if channel_id is not None else None
        norm_username = channel_username.lstrip("@") if channel_username else None

        with self._connect() as conn:
            if norm_channel_id is not None and message_id is not None:
                existing = conn.execute(
                    """
                    SELECT l.*, s.name AS subject_name
                    FROM lectures l
                    JOIN subjects s ON s.id = l.subject_id
                    WHERE l.channel_id = ? AND l.message_id = ?
                    """,
                    (norm_channel_id, int(message_id)),
                ).fetchone()
                if existing:
                    return dict(existing), False

            cursor = conn.execute(
                """
                INSERT INTO lectures (
                    subject_id, title, channel_id, message_id,
                    channel_username, resource_type, external_url, notes
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    subject_id,
                    clean_title,
                    norm_channel_id,
                    int(message_id) if message_id is not None else None,
                    norm_username,
                    resource_type,
                    external_url,
                    notes,
                ),
            )
            row = conn.execute(
                """
                SELECT l.*, s.name AS subject_name
                FROM lectures l
                JOIN subjects s ON s.id = l.subject_id
                WHERE l.id = ?
                """,
                (cursor.lastrowid,),
            ).fetchone()
            return dict(row), True

    def update_lecture_from_source(
        self,
        lecture_id: int,
        subject_id: int,
        title: str,
        channel_username: str | None,
        resource_type: str,
    ) -> dict[str, Any] | None:
        clean_title = " ".join(title.split()).strip()
        norm_username = channel_username.lstrip("@") if channel_username else None
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE lectures
                SET subject_id = ?, title = ?, channel_username = ?, resource_type = ?
                WHERE id = ?
                """,
                (subject_id, clean_title, norm_username, resource_type, lecture_id),
            )
            row = conn.execute(
                """
                SELECT l.*, s.name AS subject_name
                FROM lectures l
                JOIN subjects s ON s.id = l.subject_id
                WHERE l.id = ?
                """,
                (lecture_id,),
            ).fetchone()
            return dict(row) if row else None

    def get_lecture(self, lecture_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT l.*, s.name AS subject_name
                FROM lectures l
                JOIN subjects s ON s.id = l.subject_id
                WHERE l.id = ?
                """,
                (lecture_id,),
            ).fetchone()
            return dict(row) if row else None

    def count_lectures_by_subject(self, subject_id: int) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM lectures WHERE subject_id = ?",
                (subject_id,),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def list_lectures_by_subject(
        self, subject_id: int, limit: int = 10, offset: int = 0
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT l.*, s.name AS subject_name
                FROM lectures l
                JOIN subjects s ON s.id = l.subject_id
                WHERE l.subject_id = ?
                ORDER BY CAST(l.title AS INTEGER) ASC, l.id ASC
                LIMIT ? OFFSET ?
                """,
                (subject_id, limit, offset),
            ).fetchall()
            return [dict(r) for r in rows]

    def search_lectures(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        term = f"%{query.strip()}%"
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT l.*, s.name AS subject_name
                FROM lectures l
                JOIN subjects s ON s.id = l.subject_id
                WHERE LOWER(l.title) LIKE LOWER(?)
                   OR LOWER(s.name) LIKE LOWER(?)
                   OR LOWER(COALESCE(l.notes, '')) LIKE LOWER(?)
                ORDER BY s.name ASC, l.id ASC
                LIMIT ?
                """,
                (term, term, term, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def rename_lecture(self, lecture_id: int, new_title: str) -> dict[str, Any] | None:
        clean = " ".join(new_title.split()).strip()
        if not clean:
            raise ValueError("Lecture title cannot be empty.")
        with self._connect() as conn:
            conn.execute(
                "UPDATE lectures SET title = ? WHERE id = ?", (clean, lecture_id)
            )
            row = conn.execute(
                """
                SELECT l.*, s.name AS subject_name
                FROM lectures l
                JOIN subjects s ON s.id = l.subject_id
                WHERE l.id = ?
                """,
                (lecture_id,),
            ).fetchone()
            return dict(row) if row else None

    def move_lecture(self, lecture_id: int, new_subject_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE lectures SET subject_id = ? WHERE id = ?",
                (new_subject_id, lecture_id),
            )
            row = conn.execute(
                """
                SELECT l.*, s.name AS subject_name
                FROM lectures l
                JOIN subjects s ON s.id = l.subject_id
                WHERE l.id = ?
                """,
                (lecture_id,),
            ).fetchone()
            return dict(row) if row else None

    def delete_lecture(self, lecture_id: int) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM lectures WHERE id = ?", (lecture_id,)
            )
            return cursor.rowcount > 0

    # ---------- Attached Lecture Files (PDFs / Extras) ----------

    def add_lecture_file(
        self,
        lecture_id: int,
        channel_id: str | int,
        message_id: int,
        channel_username: str | None = None,
        resource_type: str = "pdf",
        label: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        norm_channel_id = str(channel_id)
        norm_username = channel_username.lstrip("@") if channel_username else None
        with self._connect() as conn:
            existing = conn.execute(
                """
                SELECT * FROM lecture_files
                WHERE lecture_id = ? AND channel_id = ? AND message_id = ?
                """,
                (lecture_id, norm_channel_id, int(message_id)),
            ).fetchone()
            if existing:
                return dict(existing), False
            next_order = conn.execute(
                "SELECT COALESCE(MAX(sort_order), -1) + 1 FROM lecture_files WHERE lecture_id = ?",
                (lecture_id,),
            ).fetchone()[0]
            cursor = conn.execute(
                """
                INSERT INTO lecture_files (
                    lecture_id, channel_id, message_id,
                    channel_username, resource_type, label, sort_order
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lecture_id,
                    norm_channel_id,
                    int(message_id),
                    norm_username,
                    resource_type,
                    label,
                    int(next_order),
                ),
            )
            row = conn.execute(
                "SELECT * FROM lecture_files WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
            return dict(row), True

    def list_lecture_files(self, lecture_id: int) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM lecture_files
                WHERE lecture_id = ?
                ORDER BY sort_order ASC, id ASC
                """,
                (lecture_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_all_lectures(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT l.*, s.name AS subject_name
                FROM lectures l
                JOIN subjects s ON s.id = l.subject_id
                ORDER BY LOWER(s.name) ASC, l.id ASC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def get_stats(self) -> dict[str, int]:
        with self._connect() as conn:
            subjects = conn.execute("SELECT COUNT(*) FROM subjects").fetchone()[0]
            lectures = conn.execute("SELECT COUNT(*) FROM lectures").fetchone()[0]
            return {"subjects": int(subjects), "lectures": int(lectures)}

    def export_json(self) -> str:
        payload = {
            "subjects": self.list_subjects_with_counts(),
            "lectures": self.list_all_lectures(),
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)
