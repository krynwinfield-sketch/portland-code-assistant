"""SQLite database for Portland Code Audit Tool."""
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Optional, List, Dict

if os.environ.get("RENDER"):
    DB_PATH = Path("/tmp/audit.db")
else:
    DB_PATH = Path(__file__).parent.parent / "data" / "audit.db"


def get_conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    conn = get_conn()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS code_sections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title_number TEXT NOT NULL,
            title_name TEXT NOT NULL,
            chapter_number TEXT,
            chapter_name TEXT,
            section_number TEXT NOT NULL,
            section_name TEXT NOT NULL,
            content TEXT NOT NULL,
            url TEXT NOT NULL,
            word_count INTEGER,
            scraped_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(section_number)
        );

        CREATE TABLE IF NOT EXISTS findings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            audit_run_id INTEGER NOT NULL,
            type TEXT NOT NULL CHECK(type IN ('CONFLICT','REDUNDANCY','AMBIGUITY','INCONSISTENCY','STREAMLINE')),
            severity TEXT NOT NULL CHECK(severity IN ('CRITICAL','HIGH','MEDIUM','LOW')),
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            affected_sections TEXT NOT NULL,
            recommendation TEXT,
            confidence REAL CHECK(confidence >= 0 AND confidence <= 1),
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (audit_run_id) REFERENCES audit_runs(id)
        );

        CREATE TABLE IF NOT EXISTS audit_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            completed_at TIMESTAMP,
            status TEXT DEFAULT 'running' CHECK(status IN ('running','completed','failed','cancelled')),
            total_sections_analyzed INTEGER DEFAULT 0,
            total_clusters_analyzed INTEGER DEFAULT 0,
            total_findings INTEGER DEFAULT 0,
            summary TEXT,
            error_message TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_findings_type ON findings(type);
        CREATE INDEX IF NOT EXISTS idx_findings_severity ON findings(severity);
        CREATE INDEX IF NOT EXISTS idx_findings_audit_run ON findings(audit_run_id);
        CREATE INDEX IF NOT EXISTS idx_sections_title ON code_sections(title_number);
    """)
    conn.commit()
    conn.close()


# --- Code Sections ---

def upsert_section(section: dict):
    conn = get_conn()
    conn.execute("""
        INSERT INTO code_sections (title_number, title_name, chapter_number, chapter_name,
                                   section_number, section_name, content, url, word_count)
        VALUES (:title_number, :title_name, :chapter_number, :chapter_name,
                :section_number, :section_name, :content, :url, :word_count)
        ON CONFLICT(section_number) DO UPDATE SET
            title_name=excluded.title_name,
            chapter_number=excluded.chapter_number,
            chapter_name=excluded.chapter_name,
            section_name=excluded.section_name,
            content=excluded.content,
            url=excluded.url,
            word_count=excluded.word_count,
            scraped_at=CURRENT_TIMESTAMP
    """, section)
    conn.commit()
    conn.close()


def get_all_sections() -> list[dict]:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM code_sections ORDER BY section_number").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_sections_by_title(title_number: str) -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM code_sections WHERE title_number = ? ORDER BY section_number",
        (title_number,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_section_stats() -> list[dict]:
    conn = get_conn()
    rows = conn.execute("""
        SELECT title_number, title_name, COUNT(*) as section_count,
               SUM(word_count) as total_words
        FROM code_sections
        GROUP BY title_number, title_name
        ORDER BY CAST(title_number AS INTEGER)
    """).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_total_section_count() -> int:
    conn = get_conn()
    row = conn.execute("SELECT COUNT(*) as cnt FROM code_sections").fetchone()
    conn.close()
    return row["cnt"]


def clear_sections():
    conn = get_conn()
    conn.execute("DELETE FROM code_sections")
    conn.commit()
    conn.close()


# --- Audit Runs ---

def create_audit_run() -> int:
    conn = get_conn()
    cursor = conn.execute("INSERT INTO audit_runs DEFAULT VALUES")
    run_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return run_id


def update_audit_run(run_id: int, **kwargs):
    if not kwargs:
        return
    set_clause = ", ".join(f"{k} = ?" for k in kwargs)
    values = list(kwargs.values()) + [run_id]
    conn = get_conn()
    conn.execute(f"UPDATE audit_runs SET {set_clause} WHERE id = ?", values)
    conn.commit()
    conn.close()


def get_latest_audit_run() -> Optional[dict]:
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM audit_runs ORDER BY started_at DESC LIMIT 1"
    ).fetchone()
    conn.close()
    if row:
        result = dict(row)
        if result.get("summary"):
            result["summary"] = json.loads(result["summary"])
        return result
    return None


def get_audit_runs() -> list[dict]:
    conn = get_conn()
    rows = conn.execute("SELECT * FROM audit_runs ORDER BY started_at DESC").fetchall()
    conn.close()
    results = []
    for r in rows:
        d = dict(r)
        if d.get("summary"):
            d["summary"] = json.loads(d["summary"])
        results.append(d)
    return results


# --- Findings ---

def insert_finding(finding: dict):
    conn = get_conn()
    if isinstance(finding.get("affected_sections"), (list, dict)):
        finding = {**finding, "affected_sections": json.dumps(finding["affected_sections"])}
    conn.execute("""
        INSERT INTO findings (audit_run_id, type, severity, title, description,
                              affected_sections, recommendation, confidence)
        VALUES (:audit_run_id, :type, :severity, :title, :description,
                :affected_sections, :recommendation, :confidence)
    """, finding)
    conn.commit()
    conn.close()


def get_findings(
    finding_type: Optional[str] = None,
    severity: Optional[str] = None,
    title_number: Optional[str] = None,
    search: Optional[str] = None,
    limit: Optional[int] = 50,
    offset: int = 0,
) -> List[dict]:
    conditions = []
    params = []

    if finding_type:
        conditions.append("f.type = ?")
        params.append(finding_type)
    if severity:
        conditions.append("f.severity = ?")
        params.append(severity)
    if title_number:
        conditions.append("f.affected_sections LIKE ?")
        params.append(f"%{title_number}.%")
    if search:
        conditions.append("(f.title LIKE ? OR f.description LIKE ?)")
        params.extend([f"%{search}%", f"%{search}%"])

    where = "WHERE " + " AND ".join(conditions) if conditions else ""

    sql = f"""
        SELECT f.* FROM findings f
        {where}
        ORDER BY
            CASE f.severity
                WHEN 'CRITICAL' THEN 0
                WHEN 'HIGH' THEN 1
                WHEN 'MEDIUM' THEN 2
                WHEN 'LOW' THEN 3
            END,
            f.created_at DESC
    """
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        params += [limit, offset]

    conn = get_conn()
    rows = conn.execute(sql, params).fetchall()
    conn.close()

    results = []
    for r in rows:
        d = dict(r)
        if d.get("affected_sections"):
            d["affected_sections"] = json.loads(d["affected_sections"])
        results.append(d)
    return results


def get_finding_by_id(finding_id: int) -> Optional[dict]:
    conn = get_conn()
    row = conn.execute("SELECT * FROM findings WHERE id = ?", (finding_id,)).fetchone()
    conn.close()
    if row:
        d = dict(row)
        if d.get("affected_sections"):
            d["affected_sections"] = json.loads(d["affected_sections"])
        return d
    return None


def get_findings_summary() -> dict:
    conn = get_conn()

    total = conn.execute("SELECT COUNT(*) as cnt FROM findings").fetchone()["cnt"]

    by_type = {}
    for row in conn.execute("SELECT type, COUNT(*) as cnt FROM findings GROUP BY type").fetchall():
        by_type[row["type"]] = row["cnt"]

    by_severity = {}
    for row in conn.execute("SELECT severity, COUNT(*) as cnt FROM findings GROUP BY severity").fetchall():
        by_severity[row["severity"]] = row["cnt"]

    # Count findings per title by parsing affected_sections JSON
    by_title_raw = conn.execute("SELECT affected_sections FROM findings").fetchall()
    conn.close()

    by_title = {}
    for row in by_title_raw:
        try:
            sections = json.loads(row["affected_sections"])
            titles_seen = set()
            for s in sections:
                t = s.get("section_number", "").split(".")[0]
                if t and t not in titles_seen:
                    titles_seen.add(t)
                    by_title[t] = by_title.get(t, 0) + 1
        except (json.JSONDecodeError, AttributeError):
            pass

    return {
        "total_findings": total,
        "by_type": by_type,
        "by_severity": by_severity,
        "by_title": by_title,
        "total_sections": get_total_section_count(),
        "latest_run": get_latest_audit_run(),
    }


def delete_findings_for_run(run_id: int):
    conn = get_conn()
    conn.execute("DELETE FROM findings WHERE audit_run_id = ?", (run_id,))
    conn.commit()
    conn.close()
