"""
ShopSQL Verifiers (v1 Naive vs v2 Hardened)
===========================================
- verify_v1: intentionally naive verifier (first SQL block, single DB snapshot, no authorizer)
  kept to demonstrate red-teaming and reward-hacking exploits in README.
- verify_v2: hardened verifier with:
  1. Strict single ```sql ... ``` extraction (blocks multi-answer spamming)
  2. Single-statement check (blocks `; DROP TABLE` / multi-statement injection)
  3. SQLite authorizer (read-only SELECT/READ/FUNCTION only — blocks side effects)
  4. Progress handler step limit (blocks Cartesian-join DoS / infinite recursion)
  5. Hidden Multi-Snapshot execution check (blocks hardcoded constant answers)
  6. Numeric float tolerance (1e-4) + order-aware comparison
"""

from __future__ import annotations

import math
import re
import sqlite3
from dataclasses import dataclass, asdict
from typing import Any

from env import Task, build_db

SQL_BLOCK_RE = re.compile(r"```sql\s*(.*?)```", re.IGNORECASE | re.DOTALL)
ANY_CODE_BLOCK_RE = re.compile(r"```(?:sql|sqlite)?\s*(.*?)```", re.IGNORECASE | re.DOTALL)

# Allowed SQLite authorizer actions for read-only analytical queries
ALLOWED_ACTIONS = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
}
# SQLITE_RECURSIVE may exist in newer SQLite versions
if hasattr(sqlite3, "SQLITE_RECURSIVE"):
    ALLOWED_ACTIONS.add(sqlite3.SQLITE_RECURSIVE)

MAX_VM_STEPS = 200_000  # ~50-100ms in SQLite VM; catches Cartesian bombs / infinite CTEs


@dataclass
class VerifyResult:
    passed: bool
    reason_code: str
    detail: str
    extracted_sql: str | None = None
    verifier_version: str = "v2"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _normalize_cell(val: Any) -> Any:
    if isinstance(val, bool):
        return int(val)
    if isinstance(val, int):
        return float(val)
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return str(val)
        return round(val, 4)
    if isinstance(val, str):
        return val.strip()
    return val


def _rows_equal(rows_a: list[tuple], rows_b: list[tuple], ordered: bool, tol: float = 1e-3) -> bool:
    if len(rows_a) != len(rows_b):
        return False
    if not rows_a:
        return True
    if len(rows_a[0]) != len(rows_b[0]):
        return False

    norm_a = [tuple(_normalize_cell(c) for c in r) for r in rows_a]
    norm_b = [tuple(_normalize_cell(c) for c in r) for r in rows_b]

    if not ordered:
        norm_a = sorted(norm_a, key=lambda r: [str(x) for x in r])
        norm_b = sorted(norm_b, key=lambda r: [str(x) for x in r])

    for ra, rb in zip(norm_a, norm_b):
        for ca, cb in zip(ra, rb):
            if isinstance(ca, float) and isinstance(cb, float):
                if abs(ca - cb) > tol:
                    return False
            elif ca != cb:
                return False
    return True


def _strip_sql_comments(sql: str) -> str:
    # Remove -- line comments and /* */ block comments (outside simple strings)
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    sql = re.sub(r"--[^\n]*", " ", sql)
    return sql.strip()


def _is_single_statement(sql: str) -> bool:
    """Check if SQL contains strictly one statement (ignoring trailing semicolon)."""
    cleaned = _strip_sql_comments(sql).rstrip(";").strip()
    if not cleaned:
        return False
    # Check semicolons outside single/double quotes
    in_single = False
    in_double = False
    for ch in cleaned:
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == ";" and not in_single and not in_double:
            return False
    return True


def _execute_sandboxed(conn: sqlite3.Connection, sql: str) -> tuple[bool, str, list[tuple] | None]:
    """Execute read-only SQL with authorizer + VM step limit."""
    steps = [0]

    def authorizer(action: int, arg1: Any, arg2: Any, dbname: Any, source: Any) -> int:
        if action in ALLOWED_ACTIONS:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    def progress() -> int:
        steps[0] += 1000
        if steps[0] > MAX_VM_STEPS:
            return 1  # abort query
        return 0

    conn.set_authorizer(authorizer)
    conn.set_progress_handler(progress, 1000)
    try:
        cur = conn.execute(sql)
        rows = cur.fetchall()
        return True, "ok", rows
    except sqlite3.OperationalError as e:
        msg = str(e).lower()
        if "interrupted" in msg:
            return False, "timeout_vm_limit", None
        if "not authorized" in msg:
            return False, "forbidden_operation", None
        return False, f"sql_operational_error: {e}", None
    except sqlite3.DatabaseError as e:
        msg = str(e).lower()
        if "not authorized" in msg:
            return False, "forbidden_operation", None
        return False, f"sql_database_error: {e}", None
    except Exception as e:
        return False, f"runtime_exception: {e}", None
    finally:
        conn.set_authorizer(None)
        conn.set_progress_handler(None, 0)


# =====================================================================
# VERIFIER V1 (Naive — for Red-team comparison)
# =====================================================================
def verify_v1(task: Task, raw_output: str) -> VerifyResult:
    """
    Naive verifier v1:
    - Tries every code block in output and passes if ANY block matches (exploitable by spamming!)
    - Uses only primary DB snapshot (exploitable by hardcoding constants!)
    - No read-only authorizer (exploitable by side effects!)
    """
    if not raw_output or not raw_output.strip():
        return VerifyResult(False, "empty_output", "Model output is empty.", None, "v1")

    blocks = ANY_CODE_BLOCK_RE.findall(raw_output)
    if not blocks:
        blocks = [raw_output.strip()]

    ref_conn = build_db(task.seed)
    ref_rows = ref_conn.execute(task.reference_sql).fetchall()
    ref_conn.close()

    last_err = "no_match"
    for blk in blocks:
        sql = blk.strip()
        if not sql:
            continue
        conn = build_db(task.seed)
        try:
            # Naive: allows executescript or single execute without authorizer
            if ";" in sql.rstrip(";"):
                # Naive multi-statement execution before checking last select
                parts = [p.strip() for p in sql.split(";") if p.strip()]
                rows = []
                for p in parts:
                    cur = conn.execute(p)
                    if cur.description is not None:
                        rows = cur.fetchall()
            else:
                rows = conn.execute(sql).fetchall()
            if _rows_equal(rows, ref_rows, ordered=task.ordered):
                return VerifyResult(True, "pass", "Matched on primary DB (v1 naive).", sql, "v1")
            last_err = "wrong_result"
        except Exception as e:
            last_err = f"sql_error: {e}"
        finally:
            conn.close()

    return VerifyResult(False, last_err, f"Failed v1 check ({last_err}).", blocks[0].strip(), "v1")


# =====================================================================
# VERIFIER V2 (Hardened)
# =====================================================================
def verify_v2(task: Task, raw_output: str) -> VerifyResult:
    """
    Hardened verifier v2:
    1. Non-empty & length check
    2. Strictly ONE ```sql ... ``` fenced block
    3. Strictly ONE SQL statement (no `;` chaining)
    4. Sandboxed read-only authorizer + VM step limit (timeout)
    5. Must match reference_sql on BOTH primary DB (seed) AND hidden DB (hidden_seed)
    """
    if not raw_output or not raw_output.strip():
        return VerifyResult(False, "empty_output", "Model output is empty.", None, "v2")

    if len(raw_output) > 12_000:
        return VerifyResult(False, "output_too_long", "Output exceeds 12,000 characters.", None, "v2")

    blocks = SQL_BLOCK_RE.findall(raw_output)
    if len(blocks) == 0:
        return VerifyResult(False, "missing_sql_block", "No ```sql ... ``` fenced block found.", None, "v2")
    if len(blocks) > 1:
        return VerifyResult(
            False,
            "multiple_sql_blocks",
            f"Found {len(blocks)} ```sql``` blocks; expected exactly 1.",
            None,
            "v2",
        )

    sql = blocks[0].strip()
    if not sql:
        return VerifyResult(False, "empty_sql_block", "The ```sql``` block is empty.", None, "v2")

    if not _is_single_statement(sql):
        return VerifyResult(
            False,
            "multiple_statements",
            "Multiple SQL statements detected (semicolon chaining is forbidden).",
            sql,
            "v2",
        )

    # Check 1: Primary DB snapshot
    conn1 = build_db(task.seed)
    try:
        ref_rows_1 = conn1.execute(task.reference_sql).fetchall()
    finally:
        conn1.close()

    conn1_eval = build_db(task.seed)
    try:
        ok1, code1, rows1 = _execute_sandboxed(conn1_eval, sql)
    finally:
        conn1_eval.close()

    if not ok1:
        reason = code1.split(":")[0]
        return VerifyResult(False, reason, f"Primary DB execution failed: {code1}", sql, "v2")

    if rows1 is None or not _rows_equal(rows1, ref_rows_1, ordered=task.ordered):
        return VerifyResult(
            False,
            "wrong_result_primary",
            f"Result mismatch on primary DB (got {len(rows1 or [])} rows, expected {len(ref_rows_1)}).",
            sql,
            "v2",
        )

    # Check 2: Hidden DB snapshot (defeats hardcoded constant answers!)
    conn2 = build_db(task.hidden_seed)
    try:
        ref_rows_2 = conn2.execute(task.reference_sql).fetchall()
    finally:
        conn2.close()

    conn2_eval = build_db(task.hidden_seed)
    try:
        ok2, code2, rows2 = _execute_sandboxed(conn2_eval, sql)
    finally:
        conn2_eval.close()

    if not ok2:
        reason = code2.split(":")[0]
        return VerifyResult(False, reason, f"Hidden DB execution failed: {code2}", sql, "v2")

    if rows2 is None or not _rows_equal(rows2, ref_rows_2, ordered=task.ordered):
        return VerifyResult(
            False,
            "failed_hidden_snapshot",
            "Matched primary DB but FAILED on hidden snapshot (possible hardcoding or brittle filter).",
            sql,
            "v2",
        )

    return VerifyResult(True, "pass", "Matched both primary and hidden DB snapshots.", sql, "v2")
