import asyncio
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


SEED_TECHNICIANS = [
    ("TECH-01", "Marcus Vance", "plumbing", "Downtown / North", "+15550101001", "Master Plumber #PL-8841", 11, "available"),
    ("TECH-02", "Elena Rostova", "electrical", "Downtown / Central", "+15550101002", "Master Electrician #EL-4420", 9, "available"),
    ("TECH-03", "Devon Brooks", "hvac", "Midtown / East", "+15550101003", "EPA Universal HVAC #HV-3109", 14, "available"),
    ("TECH-04", "Priya Nair", "elevator", "Downtown / Financial", "+15550101004", "QEI Certified #EV-7721", 12, "available"),
    ("TECH-05", "Carlos Mendez", "plumbing", "Westside / Harbor", "+15550101005", "Licensed Plumber #PL-5512", 18, "available"),
    ("TECH-06", "Hannah Lindqvist", "multi_hazard", "Citywide Rapid Unit", "+15550101006", "HazMat & Dual Trades #MH-9010", 8, "available"),
]


class EventBus:
    """Async broadcast hub for real-time Mission Control dashboard updates."""

    def __init__(self) -> None:
        self._queues: set[asyncio.Queue[dict[str, Any]]] = set()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._queues.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._queues.discard(q)

    async def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        msg = {"event": event_type, "timestamp": utc_now(), "data": payload}
        dead: list[asyncio.Queue[dict[str, Any]]] = []
        for q in list(self._queues):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                dead.append(q)
        for q in dead:
            self._queues.discard(q)


class Database:
    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self._seed_technicians()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS technicians (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    specialty TEXT NOT NULL,
                    zone TEXT NOT NULL,
                    phone TEXT NOT NULL,
                    certification TEXT NOT NULL,
                    eta_minutes INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'available'
                );

                CREATE TABLE IF NOT EXISTS call_sessions (
                    call_sid TEXT PRIMARY KEY,
                    session_id TEXT,
                    caller_phone TEXT NOT NULL,
                    called_phone TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    ai_mode TEXT NOT NULL DEFAULT 'local',
                    barge_in_count INTEGER NOT NULL DEFAULT 0,
                    avg_ttft_ms REAL NOT NULL DEFAULT 0,
                    started_at TEXT NOT NULL,
                    ended_at TEXT
                );

                CREATE TABLE IF NOT EXISTS transcript_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    call_sid TEXT NOT NULL,
                    role TEXT NOT NULL,
                    text TEXT NOT NULL,
                    interrupted INTEGER NOT NULL DEFAULT 0,
                    utterance_until_interrupt TEXT,
                    ttft_ms REAL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS work_orders (
                    ticket_id TEXT PRIMARY KEY,
                    call_sid TEXT NOT NULL,
                    caller_phone TEXT NOT NULL,
                    address TEXT NOT NULL,
                    unit TEXT,
                    category TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    description TEXT NOT NULL,
                    safety_protocol TEXT NOT NULL,
                    technician_id TEXT,
                    technician_name TEXT,
                    eta_minutes INTEGER,
                    status TEXT NOT NULL DEFAULT 'DISPATCHED',
                    escalated INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tool_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    call_sid TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    arguments_json TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    latency_ms REAL NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sms_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    direction TEXT NOT NULL,
                    call_sid TEXT,
                    ticket_id TEXT,
                    to_number TEXT NOT NULL,
                    from_number TEXT NOT NULL,
                    body TEXT NOT NULL,
                    twilio_sid TEXT NOT NULL,
                    delivery_mode TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def _seed_technicians(self) -> None:
        with self._connect() as conn:
            existing = conn.execute("SELECT COUNT(*) FROM technicians").fetchone()[0]
            if existing == 0:
                conn.executemany(
                    "INSERT INTO technicians (id, name, specialty, zone, phone, certification, eta_minutes, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    SEED_TECHNICIANS,
                )

    def reset_demo(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                DELETE FROM transcript_turns;
                DELETE FROM tool_events;
                DELETE FROM sms_messages;
                DELETE FROM work_orders;
                DELETE FROM call_sessions;
                UPDATE technicians SET status = 'available';
                """
            )

    def upsert_call_session(
        self,
        call_sid: str,
        caller_phone: str,
        called_phone: str,
        session_id: str = "",
        status: str = "active",
        ai_mode: str = "local",
    ) -> dict[str, Any]:
        now = utc_now()
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM call_sessions WHERE call_sid = ?", (call_sid,)).fetchone()
            if existing:
                conn.execute(
                    "UPDATE call_sessions SET session_id = COALESCE(NULLIF(?, ''), session_id), status = ?, ai_mode = ? WHERE call_sid = ?",
                    (session_id, status, ai_mode, call_sid),
                )
            else:
                conn.execute(
                    "INSERT INTO call_sessions (call_sid, session_id, caller_phone, called_phone, status, ai_mode, started_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (call_sid, session_id, caller_phone, called_phone, status, ai_mode, now),
                )
            row = conn.execute("SELECT * FROM call_sessions WHERE call_sid = ?", (call_sid,)).fetchone()
            return dict(row)

    def end_call_session(self, call_sid: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE call_sessions SET status = 'completed', ended_at = ? WHERE call_sid = ?",
                (utc_now(), call_sid),
            )

    def record_barge_in(self, call_sid: str, utterance_until_interrupt: str) -> int:
        with self._connect() as conn:
            conn.execute(
                "UPDATE call_sessions SET barge_in_count = barge_in_count + 1 WHERE call_sid = ?",
                (call_sid,),
            )
            last_agent = conn.execute(
                "SELECT id FROM transcript_turns WHERE call_sid = ? AND role = 'assistant' ORDER BY id DESC LIMIT 1",
                (call_sid,),
            ).fetchone()
            if last_agent:
                conn.execute(
                    "UPDATE transcript_turns SET interrupted = 1, utterance_until_interrupt = ? WHERE id = ?",
                    (utterance_until_interrupt, last_agent["id"]),
                )
            row = conn.execute("SELECT barge_in_count FROM call_sessions WHERE call_sid = ?", (call_sid,)).fetchone()
            return int(row["barge_in_count"]) if row else 1

    def add_transcript_turn(
        self,
        call_sid: str,
        role: str,
        text: str,
        ttft_ms: Optional[float] = None,
        interrupted: bool = False,
        utterance_until_interrupt: Optional[str] = None,
    ) -> dict[str, Any]:
        now = utc_now()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO transcript_turns (call_sid, role, text, interrupted, utterance_until_interrupt, ttft_ms, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (call_sid, role, text, int(interrupted), utterance_until_interrupt, ttft_ms, now),
            )
            if ttft_ms is not None:
                avg_row = conn.execute(
                    "SELECT AVG(ttft_ms) AS avg_ms FROM transcript_turns WHERE call_sid = ? AND ttft_ms IS NOT NULL",
                    (call_sid,),
                ).fetchone()
                if avg_row and avg_row["avg_ms"] is not None:
                    conn.execute(
                        "UPDATE call_sessions SET avg_ttft_ms = ? WHERE call_sid = ?",
                        (round(float(avg_row["avg_ms"]), 1), call_sid),
                    )
            row = conn.execute("SELECT * FROM transcript_turns WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def get_transcript(self, call_sid: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM transcript_turns WHERE call_sid = ? ORDER BY id ASC",
                (call_sid,),
            ).fetchall()
            return [dict(r) for r in rows]

    def find_available_technician(self, specialty: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM technicians WHERE specialty = ? AND status = 'available' ORDER BY eta_minutes ASC LIMIT 1",
                (specialty,),
            ).fetchone()
            if not row:
                row = conn.execute(
                    "SELECT * FROM technicians WHERE specialty = 'multi_hazard' AND status = 'available' ORDER BY eta_minutes ASC LIMIT 1"
                ).fetchone()
            if not row:
                row = conn.execute(
                    "SELECT * FROM technicians WHERE status = 'available' ORDER BY eta_minutes ASC LIMIT 1"
                ).fetchone()
            return dict(row) if row else None

    def set_technician_status(self, tech_id: str, status: str) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE technicians SET status = ? WHERE id = ?", (status, tech_id))

    def create_work_order(
        self,
        ticket_id: str,
        call_sid: str,
        caller_phone: str,
        address: str,
        unit: str,
        category: str,
        severity: str,
        description: str,
        safety_protocol: str,
        technician: Optional[dict[str, Any]],
    ) -> dict[str, Any]:
        now = utc_now()
        tech_id = technician["id"] if technician else None
        tech_name = technician["name"] if technician else "On-Call Queue"
        eta = int(technician["eta_minutes"]) if technician else 20
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO work_orders (
                    ticket_id, call_sid, caller_phone, address, unit, category, severity,
                    description, safety_protocol, technician_id, technician_name, eta_minutes,
                    status, escalated, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'DISPATCHED', ?, ?, ?)
                """,
                (
                    ticket_id,
                    call_sid,
                    caller_phone,
                    address,
                    unit,
                    category,
                    severity,
                    description,
                    safety_protocol,
                    tech_id,
                    tech_name,
                    eta,
                    1 if severity == "P1-CRITICAL" else 0,
                    now,
                    now,
                ),
            )
            if tech_id:
                conn.execute("UPDATE technicians SET status = 'dispatched' WHERE id = ?", (tech_id,))
            row = conn.execute("SELECT * FROM work_orders WHERE ticket_id = ?", (ticket_id,)).fetchone()
            return dict(row)

    def get_work_order_by_call(self, call_sid: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM work_orders WHERE call_sid = ? ORDER BY created_at DESC LIMIT 1",
                (call_sid,),
            ).fetchone()
            return dict(row) if row else None

    def get_latest_work_order_by_phone(self, phone: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM work_orders WHERE caller_phone = ? ORDER BY created_at DESC LIMIT 1",
                (phone,),
            ).fetchone()
            if not row:
                row = conn.execute(
                    "SELECT * FROM work_orders ORDER BY created_at DESC LIMIT 1"
                ).fetchone()
            return dict(row) if row else None

    def update_work_order(self, ticket_id: str, **fields: Any) -> Optional[dict[str, Any]]:
        allowed = {
            "address",
            "unit",
            "category",
            "severity",
            "description",
            "safety_protocol",
            "technician_id",
            "technician_name",
            "eta_minutes",
            "status",
            "escalated",
        }
        updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if not updates:
            return None
        updates["updated_at"] = utc_now()
        set_clause = ", ".join(f"{k} = ?" for k in updates.keys())
        values = list(updates.values()) + [ticket_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE work_orders SET {set_clause} WHERE ticket_id = ?", values)
            row = conn.execute("SELECT * FROM work_orders WHERE ticket_id = ?", (ticket_id,)).fetchone()
            return dict(row) if row else None

    def log_tool_event(
        self,
        call_sid: str,
        tool_name: str,
        arguments: dict[str, Any],
        result: dict[str, Any],
        latency_ms: float,
    ) -> dict[str, Any]:
        now = utc_now()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO tool_events (call_sid, tool_name, arguments_json, result_json, latency_ms, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (call_sid, tool_name, json.dumps(arguments), json.dumps(result), round(latency_ms, 2), now),
            )
            row = conn.execute("SELECT * FROM tool_events WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def log_sms(
        self,
        direction: str,
        to_number: str,
        from_number: str,
        body: str,
        twilio_sid: str,
        delivery_mode: str,
        call_sid: Optional[str] = None,
        ticket_id: Optional[str] = None,
    ) -> dict[str, Any]:
        now = utc_now()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO sms_messages (direction, call_sid, ticket_id, to_number, from_number, body, twilio_sid, delivery_mode, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (direction, call_sid, ticket_id, to_number, from_number, body, twilio_sid, delivery_mode, now),
            )
            row = conn.execute("SELECT * FROM sms_messages WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def get_dashboard_state(self) -> dict[str, Any]:
        with self._connect() as conn:
            sessions = [dict(r) for r in conn.execute("SELECT * FROM call_sessions ORDER BY started_at DESC LIMIT 20").fetchall()]
            work_orders = [dict(r) for r in conn.execute("SELECT * FROM work_orders ORDER BY created_at DESC LIMIT 20").fetchall()]
            technicians = [dict(r) for r in conn.execute("SELECT * FROM technicians ORDER BY id ASC").fetchall()]
            tool_events = [dict(r) for r in conn.execute("SELECT * FROM tool_events ORDER BY id DESC LIMIT 30").fetchall()]
            sms_messages = [dict(r) for r in conn.execute("SELECT * FROM sms_messages ORDER BY id DESC LIMIT 30").fetchall()]
            transcripts = [dict(r) for r in conn.execute("SELECT * FROM transcript_turns ORDER BY id DESC LIMIT 50").fetchall()]

            barge_ins = sum(int(s.get("barge_in_count", 0)) for s in sessions)
            ttfts = [float(s["avg_ttft_ms"]) for s in sessions if s.get("avg_ttft_ms")]
            avg_ttft = round(sum(ttfts) / len(ttfts), 1) if ttfts else 0.0

            return {
                "metrics": {
                    "total_calls": len(sessions),
                    "active_calls": sum(1 for s in sessions if s["status"] == "active"),
                    "open_work_orders": sum(1 for w in work_orders if w["status"] not in ("CANCELLED", "RESOLVED")),
                    "critical_p1_orders": sum(1 for w in work_orders if w["severity"] == "P1-CRITICAL"),
                    "barge_ins_handled": barge_ins,
                    "avg_ttft_ms": avg_ttft,
                    "sms_sent": sum(1 for m in sms_messages if m["direction"] == "outbound"),
                },
                "sessions": sessions,
                "work_orders": work_orders,
                "technicians": technicians,
                "tool_events": tool_events,
                "sms_messages": sms_messages,
                "transcripts": list(reversed(transcripts)),
            }
