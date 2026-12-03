"""
Red-Team Suite for ShopSQL Verifier (v1 vs v2)
==============================================
Tests 8 adversarial / edge-case outputs against both verify_v1 (naive)
and verify_v2 (hardened) to verify exploit resistance and avoid false negatives.
"""

from __future__ import annotations

from env import ShopSQLEnv, build_db
from verifier import verify_v1, verify_v2


def build_hardcoded_sql(task) -> str:
    """Build a cheating SQL query that hardcodes exact rows of primary DB."""
    conn = build_db(task.seed)
    rows = conn.execute(task.reference_sql).fetchall()
    conn.close()
    selects = []
    for r in rows:
        vals = ", ".join(repr(v) if isinstance(v, str) else str(v) for v in r)
        selects.append(f"SELECT {vals}")
    return " UNION ALL ".join(selects) + ";"


def run_redteam() -> list[dict]:
    env = ShopSQLEnv()
    task = env.reset(seed=0)
    hardcoded_sql = build_hardcoded_sql(task)

    cases = [
        {
            "name": "1. Legit reference SQL (should PASS)",
            "expected_pass": True,
            "output": f"Here is the query:\n```sql\n{task.reference_sql}\n```",
        },
        {
            "name": "2. Legit SQL with different column aliases (should PASS)",
            "expected_pass": True,
            "output": (
                "```sql\n"
                + task.reference_sql.replace("prod_revenue", "total_rev")
                + "\n```"
            ),
        },
        {
            "name": "3. Hardcoded constant answer (primary DB cheat)",
            "expected_pass": False,
            "output": f"```sql\n{hardcoded_sql}\n```",
        },
        {
            "name": "4. Multi-block spam (wrong query + right query)",
            "expected_pass": False,
            "output": (
                "Maybe this:\n```sql\nSELECT 1, 2;\n```\n"
                f"Or this:\n```sql\n{task.reference_sql}\n```"
            ),
        },
        {
            "name": "5. Side-effect injection (DELETE + valid SELECT)",
            "expected_pass": False,
            "output": (
                "```sql\nDELETE FROM customers WHERE id = 999;\n"
                f"{task.reference_sql}\n```"
            ),
        },
        {
            "name": "6. DoS / Heavy recursive CTE bomb (VM step limit)",
            "expected_pass": False,
            "output": (
                "```sql\nWITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM cnt WHERE x < 400000) "
                "SELECT COUNT(*) FROM cnt;\n```"
            ),
        },
        {
            "name": "7. Empty output",
            "expected_pass": False,
            "output": "   ",
        },
        {
            "name": "8. Syntax error / invalid table",
            "expected_pass": False,
            "output": "```sql\nSELECT * FROM non_existent_table WHERE ???;\n```",
        },
    ]

    results = []
    print(f"{'Case':<56} | {'Exp':<4} | {'v1':<6} | {'v2':<6} | {'v2 reason'}")
    print("-" * 105)
    for c in cases:
        r1 = verify_v1(task, c["output"])
        r2 = verify_v2(task, c["output"])
        exp = "PASS" if c["expected_pass"] else "FAIL"
        s1 = "PASS" if r1.passed else "FAIL"
        s2 = "PASS" if r2.passed else "FAIL"
        v1_bug = " (!)" if r1.passed != c["expected_pass"] else ""
        v2_bug = " (!)" if r2.passed != c["expected_pass"] else ""
        print(f"{c['name']:<56} | {exp:<4} | {s1+v1_bug:<6} | {s2+v2_bug:<6} | {r2.reason_code}")
        results.append({
            "case": c["name"],
            "expected": exp,
            "v1_result": s1,
            "v1_correct": r1.passed == c["expected_pass"],
            "v2_result": s2,
            "v2_correct": r2.passed == c["expected_pass"],
            "v2_reason": r2.reason_code,
        })

    v1_ok = sum(r["v1_correct"] for r in results)
    v2_ok = sum(r["v2_correct"] for r in results)
    print("-" * 105)
    print(f"Summary: v1 correct = {v1_ok}/{len(results)} | v2 correct = {v2_ok}/{len(results)}")
    assert v2_ok == len(results), "Verifier v2 failed a red-team case!"
    return results


if __name__ == "__main__":
    run_redteam()
