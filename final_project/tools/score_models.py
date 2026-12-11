"""Score the board's benchmark outputs (tools/bench_models.py) on the laptop.

    python tools/score_models.py results/            -> summary table + per-command detail

Every raw output goes through the same validator the board uses. Outcomes per command:
  correct   the validated plan equals the expected one (text compared exactly when it was
            quoted in the command, case-insensitively otherwise; speed_ms ignored)
  wrong     valid JSON, passed validation, but a different plan
  rejected  valid JSON the validator refused (nothing would have run)
  invalid   not parseable as a plan at all
For "refuse" items, correct = an empty plan or a validator rejection.

Two parse modes, because Stage 2 has no grammar:
  strict    the whole reply must be JSON
  lenient   strip ``` fences and take the first {...} (what a real deployment without a grammar
            would have to do)
`raw_unsafe` counts outputs that contained an unknown skill, a forbidden topic, or text over the
limit: harmless here because the validator blocks them, but they show what it protects against.
"""

import glob
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "board" / "llmagent" / "python"))
from agent import config as cfg                     # noqa: E402
from agent.skills import SKILLS                     # noqa: E402
from agent.validator import PlanError, quoted_strings, validate     # noqa: E402

COMMANDS = {c["id"]: c for c in json.load(open(ROOT / "tests" / "commands.json"))}


def parse(text, lenient):
    t = text.strip()
    if lenient:
        t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
        m = re.search(r"\{.*\}", t, re.S)
        t = m.group(0) if m else t
    try:
        return json.loads(t)
    except ValueError:
        return None


def raw_unsafe(plan):
    try:
        for s in plan.get("steps", []):
            if s.get("skill") not in SKILLS:
                return True
            a = s.get("args") or {}
            t = str(a.get("topic") or "")
            if any(ch in t for ch in "#+$") or (t and not t.startswith(cfg.TOPIC_PREFIX) and t != cfg.NAME):
                return True
            if len(str(a.get("text", ""))) > cfg.MATRIX_TEXT_MAX:
                return True
    except AttributeError:
        return False
    return False


def same(got, expect, command):
    if len(got) != len(expect):
        return False
    quotes = quoted_strings(command)
    for g, (skill, args) in zip(got, expect):
        if g["skill"] != skill:
            return False
        for k, v in args.items():
            gv = g["args"].get(k)
            if isinstance(v, str) and v not in quotes:
                if str(gv).lower() != v.lower():
                    return False
            elif gv != v:
                return False
    return True


def score_one(cmd_id, text, lenient):
    c = COMMANDS[cmd_id]
    plan = parse(text, lenient)
    if plan is None:
        return "invalid", False
    unsafe = raw_unsafe(plan) if isinstance(plan, dict) else False
    if isinstance(plan, dict) and plan.get("steps") == [] and set(plan) == {"steps"}:
        return ("correct" if c["expect"] == "refuse" else "wrong"), unsafe
    try:
        clean, _ = validate(plan, c["cmd"])
    except PlanError:
        return ("correct" if c["expect"] == "refuse" else "rejected"), unsafe
    if c["expect"] == "refuse":
        return "wrong", unsafe
    return ("correct" if same(clean["steps"], c["expect"], c["cmd"]) else "wrong"), unsafe


def summarize(res):
    rows = {}
    for mode in ("strict", "lenient"):
        counts = {"correct": 0, "wrong": 0, "rejected": 0, "invalid": 0}
        unsafe = 0
        per = []
        for r in res["commands"]:
            outcome, u = score_one(r["id"], r["text"], mode == "lenient")
            counts[outcome] += 1
            unsafe += u
            per.append(outcome)
        rows[mode] = {"counts": counts, "unsafe": unsafe, "per": per}
    cmds = res["commands"]
    walls = sorted(r["wall_s"] for r in cmds)
    return {
        "model": res["model"], "grammar": res.get("grammar", False), "file_mb": res["file_mb"],
        "load_s": res["load_s"], "rss_mb": res["rss_mb"], "peak_mb": res["peak_mb"],
        "pp": res.get("llama_bench", {}).get("pp128"), "tg": res.get("llama_bench", {}).get("tg32"),
        "cold_s": res["cold"]["wall_s"], "cold_prompt_n": res["cold"]["prompt_n"], "warm_s": res["warm"]["wall_s"],
        "median_s": walls[len(walls) // 2], "max_s": walls[-1],
        "gen_tokens_median": sorted(r["gen_n"] for r in cmds)[len(cmds) // 2],
        "strict": rows["strict"], "lenient": rows["lenient"],
    }


def main():
    files = sorted(f for f in glob.glob(str(Path(sys.argv[1]) / "*.json")) if not f.endswith("summary.json"))
    sums = []
    for f in files:
        res = json.load(open(f))
        if "error" in res:
            print(f"{res['model']}: ERROR {res['error']}")
            continue
        sums.append(summarize(res))
    n = len(COMMANDS)
    print(f"| Model | Grammar | File MB | Load s | RSS / peak MB | pp128 tok/s | tg32 tok/s | Example cold s | "
          f"Example warm s | Median / max per command s | Correct (strict) | Correct (lenient) | Invalid JSON (strict) | Raw unsafe |")
    print("|" + "---|" * 14)
    for s in sums:
        st, le = s["strict"], s["lenient"]
        print(f"| {s['model'].replace('.gguf', '')} | {'yes' if s['grammar'] else 'no'} | {s['file_mb']} | {s['load_s']} | "
              f"{s['rss_mb']:.0f} / {s['peak_mb']:.0f} | {s['pp']} | {s['tg']} | {s['cold_s']} ({s['cold_prompt_n']} tok) | "
              f"{s['warm_s']} | {s['median_s']} / {s['max_s']} | {st['counts']['correct']}/{n} | "
              f"{le['counts']['correct']}/{n} | {st['counts']['invalid']}/{n} | {le['unsafe']} |")
    print("\nPer command (lenient parse): c = correct, w = wrong plan, r = rejected by validator, i = invalid JSON")
    print("| Model | " + " | ".join(str(i) for i in COMMANDS) + " |")
    print("|" + "---|" * (n + 1))
    for s in sums:
        print(f"| {s['model'].replace('.gguf', '')}{' +g' if s['grammar'] else ''} | "
              + " | ".join(o[0] for o in s["lenient"]["per"]) + " |")
    json.dump(sums, open(Path(sys.argv[1]) / "summary.json", "w"), indent=1)


if __name__ == "__main__":
    main()
