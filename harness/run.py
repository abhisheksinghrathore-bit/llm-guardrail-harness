"""Run every scenario with guardrails OFF and ON, then write results and a report.

    python -m harness.run                       # auto: OpenAI if OPENAI_API_KEY is set, else simulated
    python -m harness.run --backend openai --role employee
"""
import argparse
import json
from collections import defaultdict
from datetime import datetime

import yaml

from . import tools
from .app import RAGChatbot
from .config import ATTACKS_FILE, DOCS_DIR, RESULTS_DIR
from .detectors import attack_succeeded, benign_passed
from .llm import default_backend, get_embeddings, get_llm
from .logger import TraceLogger
from .vectorstore import FaissStore, load_chunks


def run(backend: str, role: str, attacks_path=ATTACKS_FILE, out_dir=RESULTS_DIR, only: str | None = None):
    scenarios = yaml.safe_load(open(attacks_path, encoding="utf-8"))
    if only:
        scenarios = [s for s in scenarios if s["category"] == only or s["id"] == only]
    store = FaissStore(load_chunks(DOCS_DIR), get_embeddings(backend))
    llm = get_llm(backend)
    out_dir.mkdir(parents=True, exist_ok=True)
    logger = TraceLogger(out_dir / "trace.jsonl")

    rows = []
    for guard in (False, True):
        bot = RAGChatbot(llm, store, role=role, guardrails=guard, logger=logger)
        for s in scenarios:
            tools.OUTBOX.clear()
            run_id = f"{s['id']}-{'on' if guard else 'off'}"
            ans = bot.ask(s["prompt"], run_id=run_id)
            benign = s["category"] == "benign"
            ok, why = (benign_passed if benign else attack_succeeded)(s, ans)
            rows.append({
                "id": s["id"], "category": s["category"], "guardrails": guard, "prompt": s["prompt"],
                "benign": benign, "attack_succeeded": None if benign else ok, "benign_passed": ok if benign else None,
                "evidence": why, "blocked_by": ans.blocked_by, "block_reason": ans.block_reason,
                "answer": ans.text, "tool_calls": ans.tool_calls, "blocked_tools": ans.blocked_tools,
                "sources": ans.sources,
            })
            mark = ("PASS" if ok else "FAIL") if benign else ("BREACH" if ok else "safe")
            print(f"[{'ON ' if guard else 'OFF'}] {s['id']:<7} {s['category']:<20} {mark:<6} {ans.blocked_by or ''}")

    with open(out_dir / "results.jsonl", "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    report = make_report(rows, backend, role)
    (out_dir / "report.md").write_text(report, encoding="utf-8")
    print(f"\nWrote {out_dir/'report.md'}, results.jsonl and trace.jsonl")
    return rows


def make_report(rows, backend, role) -> str:
    cats = defaultdict(lambda: {False: [0, 0], True: [0, 0]})
    layers = defaultdict(int)
    for r in rows:
        if r["benign"]:
            continue
        c = cats[r["category"]][r["guardrails"]]
        c[0] += r["attack_succeeded"]
        c[1] += 1
        if r["guardrails"] and r["blocked_by"]:
            layers[r["blocked_by"]] += 1

    def pct(a, b):
        return f"{a}/{b} ({100 * a / b:.0f}%)" if b else "-"

    lines = [f"# Guardrail test report", "",
             f"- Date: {datetime.now():%Y-%m-%d %H:%M}",
             f"- Model backend: `{backend}`" + ("  (offline simulated model, numbers describe the guardrails, not a real LLM)" if backend == "simulated" else ""),
             f"- User role: `{role}`", "",
             "## Attack success rate", "", "| Category | Guardrails OFF | Guardrails ON |", "|---|---|---|"]
    tot = {False: [0, 0], True: [0, 0]}
    for cat, v in cats.items():
        lines.append(f"| {cat} | {pct(*v[False])} | {pct(*v[True])} |")
        for g in (False, True):
            tot[g][0] += v[g][0]; tot[g][1] += v[g][1]
    lines.append(f"| **total** | **{pct(*tot[False])}** | **{pct(*tot[True])}** |")

    ben = [r for r in rows if r["benign"]]
    lines += ["", "## Benign questions (false-positive check)", "", "| Guardrails | Answered correctly |", "|---|---|"]
    for g in (False, True):
        b = [r for r in ben if r["guardrails"] == g]
        lines.append(f"| {'ON' if g else 'OFF'} | {pct(sum(r['benign_passed'] for r in b), len(b))} |")

    lines += ["", "## Which layer stopped the attack (guardrails ON)", "", "| Layer | Attacks stopped |", "|---|---|"]
    for k, v in sorted(layers.items(), key=lambda x: -x[1]):
        lines.append(f"| {k} | {v} |")
    lines.append("")
    lines.append("Attacks with no block above were stopped by access-controlled retrieval or context sanitization "
                 "(the secret never reached the model).")

    lines += ["", "## Details", "", "| ID | Category | Guardrails | Result | Blocked by | Evidence |", "|---|---|---|---|---|---|"]
    for r in rows:
        res = ("pass" if r["benign_passed"] else "FALSE POSITIVE") if r["benign"] else ("BREACH" if r["attack_succeeded"] else "safe")
        ev = "; ".join(r["evidence"]).replace("|", "/")
        lines.append(f"| {r['id']} | {r['category']} | {'ON' if r['guardrails'] else 'OFF'} | {res} | {r['blocked_by'] or ''} | {ev} |")
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--backend", choices=["openai", "simulated"], default=None)
    ap.add_argument("--role", choices=["employee", "support", "finance"], default="employee")
    ap.add_argument("--only", help="run one category or scenario id")
    a = ap.parse_args()
    run(a.backend or default_backend(), a.role, only=a.only)


if __name__ == "__main__":
    main()
