"""
ShopSQL Synthetic Dataset Generator & Analyzer
==============================================
Supports free API tiers (Groq, Gemini, OpenRouter) and local Ollama via
OpenAI-compatible HTTP API using Python stdlib only (no pip install needed).

Usage:
  1. Copy .env.example -> .env and fill in PROVIDER + API_KEY
  2. Pilot test (10 tasks x 3 rollouts = 30 calls):
       python generate.py --num-tasks 10 --rollouts 3
  3. Main run (e.g. 30 tasks x 4 rollouts = 120 calls):
       python generate.py --num-tasks 30 --rollouts 4
  4. Re-score existing raw rollouts without calling API:
       python generate.py --rescore
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from env import ShopSQLEnv, Task
from verifier import verify_v1, verify_v2

BASE_DIR = Path(__file__).resolve().parent
OUT_DIR = BASE_DIR / "outputs"

PROVIDER_PRESETS = {
    "groq": {
        "base_url": "https://api.groq.com/openai/v1/chat/completions",
        "default_model": "llama-3.1-8b-instant",
    },
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "default_model": "gemini-3.5-flash-lite",
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1/chat/completions",
        "default_model": "meta-llama/llama-3.1-8b-instruct:free",
    },
    "ollama": {
        "base_url": "http://localhost:11434/v1/chat/completions",
        "default_model": "qwen2.5:3b",
    },
}


def load_dotenv(path: Path) -> dict[str, str]:
    cfg: dict[str, str] = {}
    if not path.exists():
        return cfg
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        cfg[k.strip()] = v.strip().strip('"').strip("'")
    return cfg


def get_config() -> dict[str, str]:
    file_cfg = load_dotenv(BASE_DIR / ".env")
    provider = (os.getenv("PROVIDER") or file_cfg.get("PROVIDER") or "groq").lower()
    if provider not in PROVIDER_PRESETS:
        raise ValueError(f"Unsupported PROVIDER='{provider}'. Choose from: {list(PROVIDER_PRESETS)}")
    preset = PROVIDER_PRESETS[provider]
    api_key = os.getenv("API_KEY") or file_cfg.get("API_KEY") or ""
    model = os.getenv("MODEL") or file_cfg.get("MODEL") or preset["default_model"]
    base_url = os.getenv("BASE_URL") or file_cfg.get("BASE_URL") or preset["base_url"]
    return {
        "provider": provider,
        "api_key": api_key,
        "model": model,
        "base_url": base_url,
    }


def call_llm(
    cfg: dict[str, str],
    messages: list[dict[str, str]],
    temperature: float,
    max_tokens: int = 512,
    retries: int = 4,
) -> str:
    payload = json.dumps({
        "model": cfg["model"],
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }).encode("utf-8")

    headers = {
        "Content-Type": "application/json",
        "User-Agent": "Lab19-ShopSQL/1.0",
    }
    if cfg["api_key"]:
        headers["Authorization"] = f"Bearer {cfg['api_key']}"

    for attempt in range(retries):
        req = urllib.request.Request(cfg["base_url"], data=payload, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data["choices"][0]["message"]["content"] or ""
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            if e.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                wait = min(30, 2 ** (attempt + 1))
                print(f"  [HTTP {e.code}] retrying in {wait}s...")
                time.sleep(wait)
                continue
            raise RuntimeError(f"API error HTTP {e.code}: {body[:300]}") from e
        except Exception as e:
            if attempt < retries - 1:
                wait = 2 ** (attempt + 1)
                print(f"  [Network error: {e}] retrying in {wait}s...")
                time.sleep(wait)
                continue
            raise
    raise RuntimeError("Exhausted retries")


def normalize_sql_for_dedupe(sql: str | None) -> str:
    if not sql:
        return ""
    s = re.sub(r"\s+", " ", sql.strip().rstrip(";")).lower()
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:16]


def build_datasets_and_stats(raw_records: list[dict[str, Any]], meta: dict[str, Any]) -> dict[str, Any]:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    env = ShopSQLEnv()

    pass_records: list[dict[str, Any]] = []
    fail_records: list[dict[str, Any]] = []
    seen_task_sql: set[tuple[str, str]] = set()

    by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_template: dict[str, list[bool]] = defaultdict(list)
    fail_reasons: Counter[str] = Counter()
    v1_pass_count = 0
    v2_pass_count = 0

    for rec in raw_records:
        task = env.reset(rec["seed_index"])
        r1 = verify_v1(task, rec["raw_output"])
        r2 = verify_v2(task, rec["raw_output"])
        rec["v1_passed"] = r1.passed
        rec["v1_reason"] = r1.reason_code
        rec["v2_passed"] = r2.passed
        rec["v2_reason"] = r2.reason_code
        rec["v2_detail"] = r2.detail
        rec["extracted_sql"] = r2.extracted_sql

        if r1.passed:
            v1_pass_count += 1
        if r2.passed:
            v2_pass_count += 1
        else:
            fail_reasons[r2.reason_code] += 1

        by_task[task.task_id].append(rec)
        by_template[task.template_id].append(r2.passed)

        if r2.passed:
            sig = (task.task_id, normalize_sql_for_dedupe(r2.extracted_sql))
            if sig not in seen_task_sql:
                seen_task_sql.add(sig)
                pass_records.append({
                    "task_id": task.task_id,
                    "seed_index": rec["seed_index"],
                    "template_id": task.template_id,
                    "difficulty": task.difficulty,
                    "messages": env.build_prompt_messages(task),
                    "completion": rec["raw_output"],
                    "extracted_sql": r2.extracted_sql,
                    "verifier": "v2",
                })
        else:
            fail_records.append({
                "task_id": task.task_id,
                "seed_index": rec["seed_index"],
                "template_id": task.template_id,
                "difficulty": task.difficulty,
                "rollout_idx": rec["rollout_idx"],
                "reason_code": r2.reason_code,
                "detail": r2.detail,
                "extracted_sql": r2.extracted_sql,
                "raw_output": rec["raw_output"],
            })

    # Build DPO preference pairs from tasks with BOTH pass and fail
    dpo_pairs: list[dict[str, Any]] = []
    tasks_ge1_pass = 0
    tasks_mixed = 0
    tasks_all_pass = 0
    tasks_all_fail = 0

    for tid, recs in by_task.items():
        passes = [r for r in recs if r["v2_passed"]]
        fails = [r for r in recs if not r["v2_passed"]]
        if passes:
            tasks_ge1_pass += 1
        if passes and fails:
            tasks_mixed += 1
            t = env.reset(recs[0]["seed_index"])
            dpo_pairs.append({
                "task_id": tid,
                "template_id": t.template_id,
                "prompt": t.prompt,
                "chosen": passes[0]["raw_output"],
                "rejected": fails[0]["raw_output"],
                "rejected_reason": fails[0]["v2_reason"],
            })
        elif passes and not fails:
            tasks_all_pass += 1
        else:
            tasks_all_fail += 1

    # Save outputs
    with (OUT_DIR / "dataset_pass.jsonl").open("w", encoding="utf-8") as f:
        for r in pass_records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    with (OUT_DIR / "dataset_dpo_pairs.jsonl").open("w", encoding="utf-8") as f:
        for r in dpo_pairs:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    # Save up to 25 diverse fail samples (covering all reason codes)
    fail_sample: list[dict[str, Any]] = []
    per_reason_cap: Counter[str] = Counter()
    for r in fail_records:
        rc = r["reason_code"]
        if per_reason_cap[rc] < 5 and len(fail_sample) < 25:
            fail_sample.append(r)
            per_reason_cap[rc] += 1
    with (OUT_DIR / "dataset_fail_samples.jsonl").open("w", encoding="utf-8") as f:
        for r in fail_sample:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    total = len(raw_records)
    num_tasks = len(by_task)
    stats = {
        "meta": meta,
        "funnel": {
            "num_tasks": num_tasks,
            "total_rollouts": total,
            "v1_pass_rollouts": v1_pass_count,
            "v2_pass_rollouts": v2_pass_count,
            "v2_pass_rate": round(v2_pass_count / total, 4) if total else 0.0,
            "v2_pass_after_dedupe": len(pass_records),
            "v2_fail_rollouts": total - v2_pass_count,
            "dpo_pairs": len(dpo_pairs),
        },
        "task_signal_breakdown": {
            "tasks_with_at_least_1_pass_SFT": tasks_ge1_pass,
            "tasks_with_both_pass_and_fail_DPO_RL": tasks_mixed,
            "tasks_all_pass": tasks_all_pass,
            "tasks_all_fail": tasks_all_fail,
        },
        "fail_reason_counts": dict(fail_reasons.most_common()),
        "per_template_pass_rate": {
            tpl: {
                "pass": sum(vals),
                "total": len(vals),
                "rate": round(sum(vals) / len(vals), 4),
            }
            for tpl, vals in sorted(by_template.items())
        },
    }

    (OUT_DIR / "stats.json").write_text(json.dumps(stats, indent=2, ensure_ascii=False), encoding="utf-8")
    return stats


def print_summary(stats: dict[str, Any]) -> None:
    f = stats["funnel"]
    t = stats["task_signal_breakdown"]
    print("\n" + "=" * 68)
    print("SHOPSQL DATASET FUNNEL SUMMARY (copy thẳng vào README.md)")
    print("=" * 68)
    print(f"Model / Provider : {stats['meta'].get('model')} ({stats['meta'].get('provider')})")
    print(f"Config           : {f['num_tasks']} tasks, {f['total_rollouts']} rollouts, temp={stats['meta'].get('temperature')}")
    print(f"PASS (v1 naive)  : {f['v1_pass_rollouts']} / {f['total_rollouts']}")
    print(f"PASS (v2 strict) : {f['v2_pass_rollouts']} / {f['total_rollouts']} (pass rate = {f['v2_pass_rate']*100:.1f}%)")
    print(f"PASS sau dedupe  : {f['v2_pass_after_dedupe']} mẫu (outputs/dataset_pass.jsonl)")
    print(f"DPO pairs        : {f['dpo_pairs']} cặp (outputs/dataset_dpo_pairs.jsonl)")
    print(f"FAIL samples     : {f['v2_fail_rollouts']} lượt (mẫu đại diện ở outputs/dataset_fail_samples.jsonl)")
    print("-" * 68)
    print(f"Task >= 1 PASS (SFT)      : {t['tasks_with_at_least_1_pass_SFT']} / {f['num_tasks']}")
    print(f"Task cả PASS & FAIL (RL)  : {t['tasks_with_both_pass_and_fail_DPO_RL']} / {f['num_tasks']}")
    print(f"Task toàn PASS            : {t['tasks_all_pass']} / {f['num_tasks']}")
    print(f"Task toàn FAIL            : {t['tasks_all_fail']} / {f['num_tasks']}")
    print("-" * 68)
    print("Lý do FAIL (v2):", stats["fail_reason_counts"])
    print("=" * 68)


def list_available_models(cfg: dict[str, str]) -> None:
    """Query the provider's /models endpoint to show active model IDs."""
    models_url = cfg["base_url"].rsplit("/chat/completions", 1)[0] + "/models"
    headers = {"User-Agent": "Lab19-ShopSQL/1.0"}
    if cfg["api_key"]:
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    req = urllib.request.Request(models_url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    items = data.get("data", [])
    print(f"Available models for provider='{cfg['provider']}' ({len(items)} total):")
    for m in items:
        mid = m.get("id", "")
        if any(k in mid.lower() for k in ("flash", "gemma", "lite", "gemini", "llama", "qwen")):
            print("  -", mid)


def main() -> None:
    ap = argparse.ArgumentParser(description="Generate & verify ShopSQL synthetic dataset")
    ap.add_argument("--num-tasks", type=int, default=10, help="Number of tasks (seeds 0..N-1)")
    ap.add_argument("--start-seed", type=int, default=0, help="Starting seed index")
    ap.add_argument("--rollouts", type=int, default=3, help="Rollouts (k) per task")
    ap.add_argument("--temperature", type=float, default=0.8, help="Sampling temperature")
    ap.add_argument("--sleep", type=float, default=0.5, help="Delay (seconds) between API calls")
    ap.add_argument("--rescore", action="store_true", help="Re-verify existing outputs/raw_rollouts.jsonl without API calls")
    ap.add_argument("--list-models", action="store_true", help="List available model IDs from your configured API provider")
    args = ap.parse_args()

    if args.list_models:
        cfg = get_config()
        list_available_models(cfg)
        return

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    raw_path = OUT_DIR / "raw_rollouts.jsonl"

    if args.rescore:
        if not raw_path.exists():
            raise FileNotFoundError(f"{raw_path} not found. Run generation first.")
        raw_records = [json.loads(line) for line in raw_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        meta = raw_records[0].get("meta", {"rescore": True}) if raw_records else {}
        stats = build_datasets_and_stats(raw_records, meta)
        print_summary(stats)
        return

    cfg = get_config()
    if cfg["provider"] != "ollama" and (not cfg["api_key"] or cfg["api_key"].startswith("YOUR_")):
        raise SystemExit(
            "\n[!] Chưa điền API_KEY trong file .env!\n"
            "    Hãy mở file lab19-shopsql/.env (copy từ .env.example) và dán API key của bạn vào.\n"
        )

    env = ShopSQLEnv()
    meta = {
        "provider": cfg["provider"],
        "model": cfg["model"],
        "temperature": args.temperature,
        "start_seed": args.start_seed,
        "num_tasks": args.num_tasks,
        "rollouts_per_task": args.rollouts,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
    }

    raw_records: list[dict[str, Any]] = []
    # Overwrite raw_rollouts.jsonl for a clean reproducible run
    with raw_path.open("w", encoding="utf-8") as raw_f:
        total_calls = args.num_tasks * args.rollouts
        done = 0
        for seed_idx in range(args.start_seed, args.start_seed + args.num_tasks):
            task = env.reset(seed_idx)
            messages = env.build_prompt_messages(task)
            task_pass = 0
            for k in range(args.rollouts):
                done += 1
                t0 = time.time()
                try:
                    output = call_llm(cfg, messages, temperature=args.temperature)
                except Exception as e:
                    output = ""
                    print(f"[{done}/{total_calls}] {task.task_id} k={k} -> API ERROR: {e}")
                dt = round(time.time() - t0, 2)
                r2 = verify_v2(task, output)
                if r2.passed:
                    task_pass += 1
                rec = {
                    "seed_index": seed_idx,
                    "task_id": task.task_id,
                    "template_id": task.template_id,
                    "rollout_idx": k,
                    "latency_sec": dt,
                    "raw_output": output,
                    "meta": meta,
                }
                raw_records.append(rec)
                raw_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                raw_f.flush()
                status = "PASS" if r2.passed else f"FAIL({r2.reason_code})"
                print(f"[{done:3d}/{total_calls}] {task.task_id:<36} k={k} -> {status:<28} ({dt}s)")
                if args.sleep > 0 and done < total_calls:
                    time.sleep(args.sleep)
            print(f"    ↳ Task summary: {task_pass}/{args.rollouts} PASS")

    stats = build_datasets_and_stats(raw_records, meta)
    print_summary(stats)


if __name__ == "__main__":
    main()
