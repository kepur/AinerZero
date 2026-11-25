#!/usr/bin/env python3
"""A44 独立复核：点估计用有理数做真值，再和 judge_b2.py 的 pass 比。

不 import judge_b2、judge_b、boundary_check，也不 import 任何 r*_read。
判定脚本只通过子进程调用。不调用 setup_episode / generate_episode，不跑 t11e2。
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path

import numpy as np

ROOT = Path("/Users/mac/AinerWorkFlow/AinerZero")
PY = ROOT / ".venv/bin/python"
JUDGE = ROOT / "reports/V9-DIRECTION-CHECK/B-I2R2/judge_b2.py"
DEV = ROOT / "reports/V9-DIRECTION-CHECK/B-I2R2/dev/results.json"
OUT = ROOT / "reports/V9-DIRECTION-CHECK/review/A44/evidence"
BASE = "4b853827"
A43_SHA = "c317622f41129d5f3865faca1140de7d35b8be1f538f26d008aec23d50b6edbc"

MAIN = "full_gc_bc_at30_lk180_w15"
DET = "full_bc_at30_lk180_w15"
SH, PR = MAIN + "_shift", MAIN + "_prior"
ST, STW = "struct90m", "struct90m_lk180_w15"
ARMS = ("oracle", ST, STW, "full", "full_gc", DET, MAIN, SH, PR)
G3 = "G3_detection_same_planner"
G5 = "G5_repairs"
G1 = "G1_ratio_struct"
G2 = "G2_ratio_shift"
G4 = "G4_vel_ratio_same_planner"

TH_DIFF = Fraction(1, 20)          # 0.05
TH_G1 = Fraction(17, 20)           # 0.85
TH_G2 = Fraction(19, 20)           # 0.95


def ulp(x: float) -> float:
    return math.ulp(x)


def gap_ok(n: int) -> dict:
    """d/n 与 1/20 不等时，距离至少 1/n；并穷举浮点比较是否与有理数一致。"""
    mismatches = []
    min_gap = None
    equal_bits = None
    for d in range(0, n + 1):
        exact = Fraction(d, n) >= TH_DIFF
        floated = (d / n) >= 0.05
        if exact != floated:
            mismatches.append(d)
        if Fraction(d, n) == TH_DIFF:
            equal_bits = (d / n) == 0.05
        else:
            gap = abs(Fraction(d, n) - TH_DIFF)
            min_gap = gap if min_gap is None else min(min_gap, gap)
    return {
        "n": n,
        "threshold_ulp": ulp(0.05),
        "min_gap_when_not_equal": str(min_gap),
        "min_gap_vs_one_over_n": str(min_gap) == str(Fraction(1, n)),
        "gap_exceeds_one_ulp": float(min_gap) > ulp(0.05),
        "equal_division_matches_literal_0_05": equal_bits,
        "float_vs_fraction_mismatches": mismatches,
    }


def ratio_scan(thr: Fraction, literal: float, limit: int = 900) -> dict:
    """p、q ∈ 0..limit（q>0）上，一次除法与有理数比较是否一致。"""
    bad = []
    n_exact = 0
    exact_both_fail = 0
    for q in range(1, limit + 1):
        for p in range(0, limit + 1):
            exact = Fraction(p, q) >= thr
            floated = (p / q) >= literal
            if exact != floated:
                bad.append([p, q, str(Fraction(p, q)), p / q])
                if len(bad) > 8:
                    return {"threshold": str(thr), "mismatches_at_least": len(bad), "examples": bad}
            if Fraction(p, q) == thr:
                n_exact += 1
                if p < limit and q < limit and (p / q) == literal:
                    exact_both_fail += 1
    # 上面 exact_both_fail 把「浮点也相等」且两边都没满算进去；再单列浮点不等的恰好相等
    equal_float_fail = []
    for q in range(1, limit + 1):
        for p in range(0, limit + 1):
            if Fraction(p, q) == thr and (p / q) != literal:
                equal_float_fail.append([p, q, p / q])
    return {
        "threshold": str(thr),
        "literal": literal,
        "ulp": ulp(literal),
        "min_rational_gap": str(Fraction(1, thr.denominator * limit)),
        "mismatches": bad,
        "n_exact_in_range": n_exact,
        "exact_float_not_equal_literal": equal_float_fail[:8],
        "n_exact_float_mismatch": len(equal_float_fail),
    }


def old_diff_census(n: int = 900) -> dict:
    """r1 的 mean(a)−mean(b)：差恰好 n/20、ca=cb+d 的全部铺法（前缀 0/1）。"""
    d_thr = n // 20
    assert Fraction(d_thr, n) == TH_DIFF
    below = []
    both_fail_below = []
    numpy_disagree = []
    for cb in range(0, n - d_thr + 1):
        ca = cb + d_thr
        old = (ca / n) - (cb / n)
        new = (ca - cb) / n
        if old < 0.05:
            below.append(cb)
            if ca < n and cb < n:
                both_fail_below.append(cb)
        if new < 0.05 or new != 0.05:
            numpy_disagree.append(("new_not_exact", ca, cb, new))
    # 用真实 ndarray 的 mean 对一下第一个和最后一个「落到下面」的例子，确认不是 Python 除法的假象
    samples = []
    for cb in (below[0], below[len(below) // 2], below[-1]):
        ca = cb + d_thr
        fa = np.zeros(n)
        fb = np.zeros(n)
        fa[:ca] = 1.0
        fb[:cb] = 1.0
        got = float(fa.mean() - fb.mean())
        samples.append({
            "ca": ca, "cb": cb,
            "np_mean_sub": got,
            "python_mean_sub": (ca / n) - (cb / n),
            "count_div": (ca - cb) / n,
            "np_equals_python": got == (ca / n) - (cb / n),
            "np_below_0_05": got < 0.05,
            "count_div_ge_0_05": (ca - cb) / n >= 0.05,
        })
    # G1 旧比值：731/860
    ma = np.zeros(n); mb = np.zeros(n)
    ma[:731] = 1.0; mb[:860] = 1.0
    old_g1 = float(ma.mean() / mb.mean())
    return {
        "n": n,
        "n_exact_diff": n - d_thr + 1,          # cb=0..n-d_thr，含 ca=n
        "old_below_0_05": len(below),
        "old_below_both_have_failures": len(both_fail_below),
        "old_below_includes_ca_eq_n": (n - d_thr) in below,
        "new_not_exact_threshold": numpy_disagree,
        "np_samples": samples,
        "g1_731_860": {
            "old_mean_ratio": old_g1,
            "old_pass": old_g1 >= 0.85,
            "new_count_ratio": 731 / 860,
            "new_pass": (731 / 860) >= 0.85,
            "fraction_eq": str(Fraction(731, 860)),
        },
    }


def outcomes(k: int, seed: int, n_ep: int, n_seeds: int) -> list[str]:
    flat_base = seed * n_ep
    return ["success" if flat_base + ep < k else "collision" for ep in range(n_ep)]


def make_results(counts: dict[str, int], vel: dict[str, float], n_ep: int, expect: str) -> dict:
    n_seeds = 3
    runs = []
    for s in range(n_seeds):
        r = {"seed": s, "repro_t11d2_full_first20": True}
        for a in ARMS:
            o = outcomes(counts[a], s, n_ep, n_seeds)
            r[a] = {
                "outcomes": o,
                "success": o.count("success") / n_ep,
                "collision": o.count("collision") / n_ep,
                "timeout": 0.0,
                "near_vel_err_median": vel.get(a, 0.2),
                "look_frac": 0.0,
                "lag_frac": 0.0,
            }
        runs.append(r)
    return {"args": {"episodes_from": expect}, "runs": runs}


def base_counts(n: int) -> dict[str, int]:
    return {a: n // 2 for a in ARMS}


def run_judge(results: dict, expect: str, judge: Path, dest: Path) -> dict:
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = dest.with_suffix(".results.json")
    src.write_text(json.dumps(results))
    proc = subprocess.run(
        [str(PY), str(judge), "--results", str(src), "--expect", expect, "--out", str(dest)],
        cwd=ROOT, capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"judge 退出 {proc.returncode}\n{proc.stdout}\n{proc.stderr}")
    return json.loads(dest.read_text())


def case_row(name: str, verdict: dict, counts: dict[str, int], n: int, notes: dict) -> dict:
    g = verdict["gates"]
    rows = {}
    # G3 / G5
    for key, arm_b in ((G3, DET), (G5, "full_gc")):
        d = counts[MAIN] - counts[arm_b]
        rational = Fraction(d, n) >= TH_DIFF
        floated = (d / n) >= 0.05
        ci0 = g[key]["ci"][0]
        expect_pass = bool(rational and ci0 > 0)
        rows[key] = {
            "counts": [counts[MAIN], counts[arm_b]],
            "fraction": str(Fraction(d, n)),
            "rational_ge": rational,
            "float_ge": floated,
            "judge_value": g[key]["value"],
            "value_equals_count_div": g[key]["value"] == (d / n),
            "ci0": ci0,
            "ci": g[key]["ci"],
            "paired": g[key]["paired"],
            "judge_pass": g[key]["pass"],
            "expect_pass": expect_pass,
            "match": g[key]["pass"] == expect_pass and rational == floated and g[key]["value"] == (d / n),
        }
    # G1 / G2
    for key, num, den, thr, lit in (
        (G1, MAIN, ST, TH_G1, 0.85),
        (G2, SH, MAIN, TH_G2, 0.95),
    ):
        rational = Fraction(counts[num], counts[den]) >= thr
        floated = (counts[num] / counts[den]) >= lit
        rows[key] = {
            "counts": [counts[num], counts[den]],
            "fraction": str(Fraction(counts[num], counts[den])),
            "rational_ge": rational,
            "float_ge": floated,
            "judge_value": g[key]["value"],
            "value_equals_count_div": g[key]["value"] == (counts[num] / counts[den]),
            "judge_pass": g[key]["pass"],
            "expect_pass": rational,
            "both_have_failures": counts[num] < n and counts[den] < n,
            "match": g[key]["pass"] == rational and rational == floated and g[key]["value"] == (counts[num] / counts[den]),
        }
    vmain, vdet = notes["vel"][MAIN], notes["vel"][DET]
    g4_truth = (vmain / vdet) <= 0.75
    rows[G4] = {
        "vel": [vmain, vdet],
        "judge_value": g[G4]["value"],
        "value_equals": g[G4]["value"] == (vmain / vdet),
        "judge_pass": g[G4]["pass"],
        "expect_pass": g4_truth,
        "match": g[G4]["pass"] == g4_truth and g[G4]["value"] == (vmain / vdet),
    }
    return {"name": name, "notes": notes.get("text", ""), "gates": rows, "ok": all(x["match"] for x in rows.values())}


def build_cases() -> list[tuple[str, dict, dict, int, str, dict]]:
    """返回 (name, results, counts, n, expect, notes)。"""
    cases = []

    def add(name, n_ep, expect, counts, vel, text):
        n = n_ep * 3
        results = make_results(counts, vel, n_ep, expect)
        cases.append((name, results, counts, n, expect, {"text": text, "vel": vel}))

    vel = {MAIN: 0.5, DET: 1.0, "full": 0.4, "full_gc": 0.4}

    def c_final(**over):
        n = 900
        base = base_counts(n)
        base.update({MAIN: 800, DET: 755, "full_gc": 755, ST: 800, SH: 780, "oracle": 890, STW: 800,
                     "full": 700, PR: 700})
        base.update(over)
        return base

    add("g35_at_45_900", 300, "b2-final", c_final(), vel,
        "G3 与 G5 差恰好 45/900，两边都有失败（800 与 755）")
    add("g35_below_44_900", 300, "b2-final", c_final(full_gc_bc_at30_lk180_w15=799), vel,
        "比门槛少一个成功：44/900")
    add("g35_above_46_900", 300, "b2-final", c_final(full_gc_bc_at30_lk180_w15=801), vel,
        "比门槛多一个成功：46/900")
    # 下界恰好 0：三套结局完全相同
    same = {a: 600 for a in ARMS}
    add("ci_lower_exactly_0", 300, "b2-final", same, vel,
        "九个臂成功格局相同，差为 0，重抽样下界应为 0")
    # G1 731/860
    g1 = c_final()
    g1[MAIN] = 731
    g1[ST] = 860
    g1[SH] = 731  # 避免 G2 分母异常；比值 1，不是本例焦点
    add("g1_at_731_860", 300, "b2-final", g1, vel,
        "G1 恰好 731/860 = 0.85，两边都有失败")
    g1b = dict(g1); g1b[MAIN] = 730
    add("g1_below_730_860", 300, "b2-final", g1b, vel, "G1 少一个成功 730/860")
    g1a = dict(g1); g1a[MAIN] = 732
    add("g1_above_732_860", 300, "b2-final", g1a, vel, "G1 多一个成功 732/860")
    # G2 817/860
    g2 = c_final()
    g2[MAIN] = 860
    g2[SH] = 817
    add("g2_at_817_860", 300, "b2-final", g2, vel,
        "G2 恰好 817/860 = 0.95，两边都有失败")
    g2b = dict(g2); g2b[SH] = 816
    add("g2_below_816_860", 300, "b2-final", g2b, vel, "G2 少一个成功 816/860")
    g2a = dict(g2); g2a[SH] = 818
    add("g2_above_818_860", 300, "b2-final", g2a, vel, "G2 多一个成功 818/860")
    # dev 规模：15/300
    def c_dev(**over):
        n = 300
        base = {a: 150 for a in ARMS}
        base.update({MAIN: 200, DET: 185, "full_gc": 185, ST: 200, SH: 190, "oracle": 290})
        base.update(over)
        return base
    add("g35_at_15_300_dev", 100, "b2-dev", c_dev(), vel,
        "dev 规模差恰好 15/300 = 0.05，两边都有失败")
    # G4 边界。速度是连续值，不走成功数。
    for name, vm, text in (
        ("g4_at_0_75", 0.75, "G4 比值恰好 0.75"),
        ("g4_one_ulp_above", float(np.nextafter(0.75, 1.0)), "G4 比 0.75 高 1 ulp"),
        ("g4_one_ulp_below", float(np.nextafter(0.75, 0.0)), "G4 比 0.75 低 1 ulp"),
    ):
        vv = dict(vel)
        vv[MAIN] = vm
        vv[DET] = 1.0
        add(name, 300, "b2-final", c_final(), vv, text)
    return cases


def flatten(obj, prefix=""):
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            out.update(flatten(v, f"{prefix}.{k}" if prefix else k))
        return out
    if isinstance(obj, list):
        return {prefix: obj}
    return {prefix: obj}


def interval_compare() -> dict:
    """dev 结果上，r1 与 r2 的 judge 输出逐键比。区间和配对应相同。"""
    with tempfile.TemporaryDirectory(prefix="a44-r1-") as td:
        r1 = Path(td) / "judge_b2_r1.py"
        blob = subprocess.check_output(["git", "show", f"{BASE}:reports/V9-DIRECTION-CHECK/B-I2R2/judge_b2.py"], cwd=ROOT)
        r1.write_bytes(blob)
        v1 = run_judge(json.loads(DEV.read_text()), "b2-dev", r1, OUT / "r1_dev_verdict.json")
        v2 = run_judge(json.loads(DEV.read_text()), "b2-dev", JUDGE, OUT / "r2_dev_verdict.json")
    f1, f2 = flatten(v1), flatten(v2)
    keys = sorted(set(f1) | set(f2))
    diffs = []
    for k in keys:
        a, b = f1.get(k, "<缺>"), f2.get(k, "<缺>")
        if a != b:
            diffs.append({"key": k, "r1": a, "r2": b})
    def interesting(k: str) -> str:
        if k.endswith(".ci") or ".ci." in k:
            return "ci"
        if k.endswith(".paired") or ".paired." in k:
            return "paired"
        if k.endswith(".pass"):
            return "pass"
        if k.endswith(".value") or k in (
            "report.main_over_oracle", "report.struct_over_oracle", "report.main_over_structw",
        ):
            return "point"
        return "other"
    groups = {}
    for d in diffs:
        groups.setdefault(interesting(d["key"]), []).append(d)
    return {
        "n_keys": len(keys),
        "n_diff": len(diffs),
        "by_kind": {k: v for k, v in groups.items()},
        "ci_identical": not groups.get("ci"),
        "paired_identical": not groups.get("paired"),
        "pass_identical": not groups.get("pass"),
        "r2_gates": {k: {"value": x["value"], "ci": x.get("ci"), "pass": x["pass"], "paired": x.get("paired")}
                     for k, x in v2["gates"].items()},
    }


def boundary_float_census() -> dict:
    """作者 boundary_check 用 0.85 * cs 找「恰好在门槛」的比值。对照有理数，看有没有漏。"""
    found = {"0.85": [], "0.95": []}
    missed = {"0.85": [], "0.95": []}
    for lit, thr in ((0.85, TH_G1), (0.95, TH_G2)):
        for cs in range(1, 901):
            c = lit * cs
            hit = abs(c - round(c)) <= 1e-9 and round(c) <= 900
            exact = Fraction(round(c), cs) == thr if hit else False
            rational_hit = any(Fraction(p, cs) == thr and p <= 900 for p in range(0, 901))
            if hit:
                found[str(lit)].append(cs)
                if not exact:
                    missed[str(lit)].append(("false_positive", cs, c))
            elif rational_hit:
                missed[str(lit)].append(("missed", cs))
    return {
        "n_found": {k: len(v) for k, v in found.items()},
        "problems": missed,
    }


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    summary = {
        "diff_exactness": {str(n): gap_ok(n) for n in (300, 900)},
        "ratio_g1": ratio_scan(TH_G1, 0.85),
        "ratio_g2": ratio_scan(TH_G2, 0.95),
        "old_census_900": old_diff_census(900),
        "boundary_enum": boundary_float_census(),
    }
    # 比值扫描的 min_rational_gap 用了分母，改成真实最小间距
    for key, thr in (("ratio_g1", TH_G1), ("ratio_g2", TH_G2)):
        summary[key]["min_gap_seen"] = None
    cases_out = []
    bad = []
    for i, (name, results, counts, n, expect, notes) in enumerate(build_cases()):
        dest = OUT / "synth" / f"{i:02d}_{name}.json"
        verdict = run_judge(results, expect, JUDGE, dest)
        row = case_row(name, verdict, counts, n, notes)
        # 下界恰好 0 的专例
        if name == "ci_lower_exactly_0":
            row["ci_is_origin"] = {
                G3: verdict["gates"][G3]["ci"] == [0.0, 0.0],
                G5: verdict["gates"][G5]["ci"] == [0.0, 0.0],
            }
            row["ok"] = row["ok"] and all(row["ci_is_origin"].values())
        cases_out.append(row)
        if not row["ok"]:
            bad.append(name)
        print(f"{name}: {'OK' if row['ok'] else 'FAIL'}")
    summary["cases"] = cases_out
    summary["case_failures"] = bad
    print("区间对照（dev，r1 vs r2）…")
    summary["interval"] = interval_compare()
    iv = summary["interval"]
    print(f"键 {iv['n_keys']}，差异 {iv['n_diff']}，ci 相同 {iv['ci_identical']}，"
          f"paired 相同 {iv['paired_identical']}，pass 相同 {iv['pass_identical']}")
    (OUT / "rational_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    ok = (
        not bad
        and not summary["diff_exactness"]["900"]["float_vs_fraction_mismatches"]
        and not summary["diff_exactness"]["300"]["float_vs_fraction_mismatches"]
        and not summary["ratio_g1"]["mismatches"]
        and not summary["ratio_g2"]["mismatches"]
        and summary["diff_exactness"]["900"]["equal_division_matches_literal_0_05"]
        and iv["ci_identical"] and iv["paired_identical"] and iv["pass_identical"]
        and not summary["boundary_enum"]["problems"]["0.85"]
        and not summary["boundary_enum"]["problems"]["0.95"]
    )
    print("ALL_OK" if ok else "NOT_OK")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
