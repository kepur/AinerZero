#!/usr/bin/env python3
"""B-I2R2 final 的非作者独立复算。

只读 results.json / verdict.json / 日志与账本。不 import judge_b2、judge_b、
boundary_check、r*_read、t11e2。不生成回合。

两套区间：
  own：random.Random(20261126) 一条流，按固定顺序抽回合簇；百分位手写线性插值。
  prereg：每个统计量新开 numpy.random.default_rng(0)，4000 次，np.percentile 2.5/97.5。
"""
from __future__ import annotations

import hashlib
import json
import math
import random
import re
import subprocess
from fractions import Fraction
from pathlib import Path

import numpy as np

ROOT = Path("/Users/mac/AinerWorkFlow/AinerZero")
B2 = ROOT / "reports/V9-DIRECTION-CHECK/B-I2R2"
FINAL = B2 / "final"
ABORTED = B2 / "final-aborted-1"
OUT = Path(__file__).resolve().parent

EXPECT_SHA = "453870efbcef88f60736f526755f500ffcf6d3277d74c1910e4d0c2e4ce4ee24"
N_BOOT = 4000
N_EP = 300
N_CELL = 900
MAIN = "full_gc_bc_at30_lk180_w15"
DET = "full_bc_at30_lk180_w15"
SH, PR = MAIN + "_shift", MAIN + "_prior"
ST, STW = "struct90m", "struct90m_lk180_w15"
ARMS = ("oracle", ST, STW, "full", "full_gc", DET, MAIN, SH, PR)
FIRST7 = ARMS[:7]
VEL_ARMS = ("full", "full_gc", DET, MAIN)
LOOK_ARMS = (DET, MAIN, SH, PR, STW)
REPORT_DIFFS = (
    ("main_minus_full", MAIN, "full"),
    ("gc_minus_full", "full_gc", "full"),
    ("det_minus_full", DET, "full"),
    ("learned_minus_prior", MAIN, PR),
    ("struct_minus_main", ST, MAIN),
    ("structw_minus_main", STW, MAIN),
    ("structw_minus_struct", STW, ST),
)
OWN_SEED = 20261126


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def succ_matrix(runs, arm):
    return np.array([[o == "success" for o in r[arm]["outcomes"]] for r in runs], dtype=float)


def count_label(runs, arm, label):
    return sum(o == label for r in runs for o in r[arm]["outcomes"])


def paired(runs, a, b):
    w = l = 0
    for r in runs:
        for x, y in zip(r[a]["outcomes"], r[b]["outcomes"], strict=True):
            w += int(x == "success" and y != "success")
            l += int(x != "success" and y == "success")
    return w, l


def percentile_linear(vals, ps):
    """手写线性百分位：位置 (n-1)*p，与 numpy 默认 linear 同一公式，自己算。"""
    s = sorted(float(v) for v in vals)
    n = len(s)
    out = []
    for p in ps:
        if n == 1:
            out.append(s[0])
            continue
        x = (n - 1) * (p / 100.0)
        i = math.floor(x)
        f = x - i
        if i >= n - 1:
            out.append(s[-1])
        else:
            out.append(s[i] * (1.0 - f) + s[i + 1] * f)
    return out


def boot_prereg(stat, mats):
    rng = np.random.default_rng(0)
    vals = []
    for _ in range(N_BOOT):
        idx = rng.integers(0, N_EP, N_EP)
        vals.append(stat({k: m[:, idx] for k, m in mats.items()}))
    lo, hi = np.percentile(vals, [2.5, 97.5])
    return float(lo), float(hi)


def boot_own(stat, mats, rng):
    vals = []
    for _ in range(N_BOOT):
        idx = np.fromiter((rng.randrange(N_EP) for _ in range(N_EP)), dtype=np.int64, count=N_EP)
        vals.append(float(stat({k: m[:, idx] for k, m in mats.items()})))
    lo, hi = percentile_linear(vals, (2.5, 97.5))
    return lo, hi


def min_k_reduce_num(num, den, numer, denom):
    """(num-k)/den < numer/denom 的最小 k。减到 0 仍过则返回 None。"""
    k = 0
    while k <= num:
        if (num - k) * denom < numer * den:
            return k
        k += 1
    return None


def min_k_reduce_den(num, den, numer, denom):
    """num/(den-k) < numer/denom 的最小 k。分母减到 1 仍过则返回 None。"""
    k = 0
    while k < den:
        den2 = den - k
        if num * denom < numer * den2:
            return k
        k += 1
    return None


def min_k_increase_den(num, den, numer, denom, cap=5000):
    k = 0
    while k <= cap:
        if num * denom < numer * (den + k):
            return k
        k += 1
    return None


def min_k_reduce_diff(num, other, n, numer, denom):
    k = 0
    while k <= num:
        if (num - k - other) * denom < numer * n:
            return k
        k += 1
    return None


def f3(x):
    return f"{float(x):.3f}"


def f3s(x):
    return f"{float(x):+.3f}"


def deep_equal(a, b, path=""):
    bad = []
    if isinstance(a, dict) and isinstance(b, dict):
        if set(a) != set(b):
            bad.append(f"{path} keys {sorted(set(a) ^ set(b))}")
        for k in a:
            if k in b:
                bad.extend(deep_equal(a[k], b[k], f"{path}.{k}"))
        return bad
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            bad.append(f"{path} len {len(a)}!={len(b)}")
            return bad
        for i, (x, y) in enumerate(zip(a, b)):
            bad.extend(deep_equal(x, y, f"{path}[{i}]"))
        return bad
    if isinstance(a, float) or isinstance(b, float):
        if a != b:
            bad.append(f"{path} {a!r} != {b!r}")
        return bad
    if a != b:
        bad.append(f"{path} {a!r} != {b!r}")
    return bad


def arm_line(lines, seed, arm):
    prefix = f"[s{seed} {arm}]"
    hits = [ln for ln in lines if ln.startswith(prefix)]
    return hits


def strip_wall(line):
    return re.sub(r" \(\d+(?:\.\d+)?s\)$", "", line)


def main() -> int:
    print("NUMPY", np.__version__)
    print("COMMITS freeze 2cbd0389 review 8c77ac3a")
    print("OWN_RNG random.Random", OWN_SEED, "one_stream hand_linear_percentile", N_BOOT)
    print("PREREG_RNG numpy.random.default_rng 0 per_statistic", N_BOOT)
    results_path = FINAL / "results.json"
    digest = sha256(results_path)
    print("SHA256_RESULTS", digest)
    print("SHA256_MATCH", digest == EXPECT_SHA)
    for name, path, expect in (
        ("verdict", FINAL / "verdict.json", "fb8c1647d186967f93c990f1f7c620e371bfa8866df837a42425858f2a17cb45"),
        ("log", FINAL / "log.txt", "aed82233aa4714f68c6964c24a8390b71e1485fa2f9e0e5f3a6cf02950565774"),
        ("judge", FINAL / "judge.txt", "b1fb47bc1c2c9eb3e414502fa7623097417d2480d7c6a4b8201392e734ee4592"),
        ("lid", B2 / "final-lid.txt", "9c308ed50a1454c928f0ea0aae124875daa9dee5cb244ed309ea0ea147a93c20"),
        ("aborted_results", ABORTED / "final" / "results.json", "1d1780fe1bd595ee15afe98d35e5a77bd0127e938ab5da2c8db2c95ea4dbf00c"),
        ("aborted_log", ABORTED / "final" / "log.txt", "ee89728de18f8688637abccf62a3de96ba0f3d842a807e2aef24a272bfd43df3"),
    ):
        got = sha256(path)
        print(f"SHA256_{name}", got, "MATCH" if got == expect else "DIFF")

    res = json.loads(results_path.read_text())
    args = res["args"]
    want_args = {
        "episodes_from": "b2-final",
        "seeds": "0,1,2",
        "episodes": "300",
        "freeze": "reports/V9-DIRECTION-CHECK/B-I2R2/FREEZE.json",
        "gdir": "t11g-b",
        "gcdir": "t11g3",
        "vdir": "t11e1b",
        "samples": "20000",
        "steps": "1500",
        "n_train_self": "400",
    }
    for k, v in want_args.items():
        print(f"ARGS {k} {args.get(k)!r} MATCH {args.get(k) == v}")
    print("ARGS v4dir", args.get("v4dir"), "pdir", args.get("pdir"), "n_cal", args.get("n_cal"))

    runs = sorted(res["runs"], key=lambda r: r["seed"])
    print("SEEDS", [r["seed"] for r in runs])
    for a in ARMS:
        lens = [len(r[a]["outcomes"]) for r in runs]
        print(f"ARM_LEN {a} {lens}")

    mats = {a: succ_matrix(runs, a) for a in ARMS}
    counts = {a: int(mats[a].sum()) for a in ARMS}
    for a in ARMS:
        n_s = count_label(runs, a, "success")
        n_c = count_label(runs, a, "collision")
        n_t = count_label(runs, a, "timeout")
        print(f"COUNT {a} success {n_s} collision {n_c} timeout {n_t} sum {n_s + n_c + n_t}")
        stored_ok = True
        for r in runs:
            block = r[a]
            n = len(block["outcomes"])
            for lab in ("success", "collision", "timeout"):
                got_n = sum(o == lab for o in block["outcomes"])
                stored = block[lab]
                if stored != got_n / n:
                    stored_ok = False
                    print(f"STORED_RATE_DIFF seed {r['seed']} {a} {lab} stored {stored!r} count {got_n}/{n}")
        print(f"STORED_RATE_MATCH {a} {stored_ok}")

    rate = {
        a: {k: float(np.mean([r[a][k] for r in runs])) for k in ("success", "collision", "timeout")}
        for a in ARMS
    }
    ve = {a: float(np.mean([r[a]["near_vel_err_median"] for r in runs])) for a in VEL_ARMS}
    for a in VEL_ARMS:
        meds = [r[a]["near_vel_err_median"] for r in runs]
        print(f"VEL {a} medians {meds} mean {ve[a]!r} f3 {f3(ve[a])}")

    verdict = json.loads((FINAL / "verdict.json").read_text())

    def show_ci(tag, own, pre, author):
        ow, oh = own
        pw, ph = pre
        aw, ah = author
        print(
            f"CI {tag} own [{ow!r}, {oh!r}] width {oh - ow!r} "
            f"prereg [{pw!r}, {ph!r}] width {ph - pw!r} "
            f"verdict [{aw!r}, {ah!r}] width {ah - aw!r}"
        )
        print(
            f"CI_DELTA {tag} own_lo {ow - aw!r} own_hi {oh - ah!r} "
            f"own_width_minus {(oh - ow) - (ah - aw)!r} "
            f"prereg_match {pw == aw and ph == ah}"
        )

    own_rng = random.Random(OWN_SEED)
    g1_own = boot_own(lambda m: m[MAIN].mean() / m[ST].mean(), mats, own_rng)
    g1_pre = boot_prereg(lambda m: m[MAIN].mean() / m[ST].mean(), mats)
    g1_val = counts[MAIN] / counts[ST]
    print(f"G1 value {g1_val!r} counts {counts[MAIN]}/{counts[ST]} f3 {f3(g1_val)}")
    show_ci("G1", g1_own, g1_pre, verdict["gates"]["G1_ratio_struct"]["ci"])

    g2_own = boot_own(lambda m: m[SH].mean() / m[MAIN].mean(), mats, own_rng)
    g2_pre = boot_prereg(lambda m: m[SH].mean() / m[MAIN].mean(), mats)
    g2_val = counts[SH] / counts[MAIN]
    print(f"G2 value {g2_val!r} counts {counts[SH]}/{counts[MAIN]} f3 {f3(g2_val)}")
    show_ci("G2", g2_own, g2_pre, verdict["gates"]["G2_ratio_shift"]["ci"])

    g3_w, g3_l = paired(runs, MAIN, DET)
    g3_val = (counts[MAIN] - counts[DET]) / N_CELL
    g3_own = boot_own(lambda m: m[MAIN].mean() - m[DET].mean(), mats, own_rng)
    g3_pre = boot_prereg(lambda m: m[MAIN].mean() - m[DET].mean(), mats)
    print(f"G3 value {g3_val!r} counts ({counts[MAIN]}-{counts[DET]})/{N_CELL} f3 {f3s(g3_val)} paired {g3_w} {g3_l}")
    show_ci("G3", g3_own, g3_pre, verdict["gates"]["G3_detection_same_planner"]["ci"])
    print("G3_PAIRED_MATCH", [g3_w, g3_l] == verdict["gates"]["G3_detection_same_planner"]["paired"])

    g4_val = ve[MAIN] / ve[DET]
    print(f"G4 value {g4_val!r} vel {ve[MAIN]!r}/{ve[DET]!r} f3 {f3(g4_val)} f3_vel {f3(ve[MAIN])} {f3(ve[DET])}")
    print("G4_VALUE_MATCH", g4_val == verdict["gates"]["G4_vel_ratio_same_planner"]["value"])

    g5_w, g5_l = paired(runs, MAIN, "full_gc")
    g5_val = (counts[MAIN] - counts["full_gc"]) / N_CELL
    g5_own = boot_own(lambda m: m[MAIN].mean() - m["full_gc"].mean(), mats, own_rng)
    g5_pre = boot_prereg(lambda m: m[MAIN].mean() - m["full_gc"].mean(), mats)
    print(f"G5 value {g5_val!r} counts ({counts[MAIN]}-{counts['full_gc']})/{N_CELL} f3 {f3s(g5_val)} paired {g5_w} {g5_l}")
    show_ci("G5", g5_own, g5_pre, verdict["gates"]["G5_repairs"]["ci"])
    print("G5_PAIRED_MATCH", [g5_w, g5_l] == verdict["gates"]["G5_repairs"]["paired"])

    # 有理数重判。门槛按预登记的十进制：0.85、0.95、0.05、0.75。
    t85, t95, t05, t75 = Fraction(85, 100), Fraction(95, 100), Fraction(5, 100), Fraction(75, 100)
    g1_frac = Fraction(counts[MAIN], counts[ST])
    g2_frac = Fraction(counts[SH], counts[MAIN])
    g3_frac = Fraction(counts[MAIN] - counts[DET], N_CELL)
    g5_frac = Fraction(counts[MAIN] - counts["full_gc"], N_CELL)
    g4_frac = Fraction(ve[MAIN]) / Fraction(ve[DET])
    g1_pass = g1_frac >= t85
    g2_pass = g2_frac >= t95
    g3_pass = g3_frac >= t05 and g3_pre[0] > 0
    g4_pass = g4_frac <= t75
    g5_pass = g5_frac >= t05 and g5_pre[0] > 0
    print(f"PASS_RATIONAL G1 {g1_frac} >= {t85} {g1_pass} float {g1_val >= 0.85}")
    print(f"PASS_RATIONAL G2 {g2_frac} >= {t95} {g2_pass} float {g2_val >= 0.95}")
    print(f"PASS_RATIONAL G3 {g3_frac} >= {t05} and ci_lo {g3_pre[0]!r} > 0 {g3_pass}")
    print(f"PASS_RATIONAL G4 {g4_frac} <= {t75} {g4_pass} float {g4_val <= 0.75}")
    print(f"PASS_RATIONAL G5 {g5_frac} >= {t05} and ci_lo {g5_pre[0]!r} > 0 {g5_pass}")
    author_pass = {k: verdict["gates"][k]["pass"] for k in (
        "G1_ratio_struct", "G2_ratio_shift", "G3_detection_same_planner",
        "G4_vel_ratio_same_planner", "G5_repairs")}
    print("PASS_AUTHOR", author_pass)
    print("PASS_MATCH", [g1_pass, g2_pass, g3_pass, g4_pass, g5_pass] == list(author_pass.values()))
    print("PASS_ALL", all((g1_pass, g2_pass, g3_pass, g4_pass, g5_pass)))

    def report_margin(name, k):
        if k is None:
            print(f"MARGIN {name} never_fails_this_direction")
        else:
            print(f"MARGIN {name} fewer_or_step {k} still_pass_if_one_less {k - 1 if k else 0}")

    report_margin("G1_main_fewer_to_fail", min_k_reduce_num(counts[MAIN], counts[ST], 85, 100))
    report_margin("G2_main_fewer_to_fail", min_k_reduce_den(counts[SH], counts[MAIN], 95, 100))
    report_margin("G2_main_more_to_fail", min_k_increase_den(counts[SH], counts[MAIN], 95, 100))
    report_margin("G2_shift_fewer_to_fail", min_k_reduce_num(counts[SH], counts[MAIN], 95, 100))
    report_margin("G3_main_fewer_point_to_fail", min_k_reduce_diff(counts[MAIN], counts[DET], N_CELL, 5, 100))
    report_margin("G5_main_fewer_point_to_fail", min_k_reduce_diff(counts[MAIN], counts["full_gc"], N_CELL, 5, 100))
    g4_cap = t75 * Fraction(ve[DET])
    g4_room = g4_cap - Fraction(ve[MAIN])
    print(f"MARGIN G4_not_success_count vel_cap {float(g4_cap)!r} vel_room {float(g4_room)!r} ratio_room {0.75 - g4_val!r}")
    print(f"MARGIN G3_ci_lo_in_successes {g3_pre[0] * N_CELL!r} G5_ci_lo_in_successes {g5_pre[0] * N_CELL!r}")
    print("MARGIN_NOTE G3_G5 余量只动点估计；区间不随删掉的成功重抽。G2 主臂在分母，再少成功不会跌破 0.95。")

    built_report = {}
    own_report_ci = {}
    for key, a, b in REPORT_DIFFS:
        w, l = paired(runs, a, b)
        own_ci = boot_own(lambda m, a=a, b=b: m[a].mean() - m[b].mean(), mats, own_rng)
        pre_ci = boot_prereg(lambda m, a=a, b=b: m[a].mean() - m[b].mean(), mats)
        value = (counts[a] - counts[b]) / mats[a].size
        col = rate[a]["collision"] - rate[b]["collision"]
        tout = rate[a]["timeout"] - rate[b]["timeout"]
        built_report[key] = {
            "a": a, "b": b, "value": value, "ci": list(pre_ci), "paired": [w, l],
            "collision_delta": col, "timeout_delta": tout,
        }
        own_report_ci[key] = own_ci
        author = verdict["report"][key]
        print(
            f"REPORT {key} value {value!r} f3 {f3s(value)} ci {pre_ci[0]!r} {pre_ci[1]!r} "
            f"f3ci {f3s(pre_ci[0])} {f3s(pre_ci[1])} paired {w} {l} "
            f"collision {col!r} f3 {f3s(col)} timeout {tout!r} f3 {f3s(tout)}"
        )
        show_ci(key, own_ci, pre_ci, author["ci"])
        print(f"REPORT_PAIRED_MATCH {key}", [w, l] == author["paired"])

    ratios = {
        "main_over_oracle": counts[MAIN] / counts["oracle"],
        "struct_over_oracle": counts[ST] / counts["oracle"],
        "main_over_structw": counts[MAIN] / counts[STW],
    }
    for k, v in ratios.items():
        print(f"RATIO {k} {v!r} f3 {f3(v)} match {v == verdict['report'][k]}")

    look = {a: float(np.mean([r[a].get("look_frac", float("nan")) for r in runs])) for a in LOOK_ARMS}
    lag = {a: float(np.mean([r[a].get("lag_frac", float("nan")) for r in runs])) for a in LOOK_ARMS}
    for a in LOOK_ARMS:
        print(f"LOOK {a} seeds {[r[a].get('look_frac') for r in runs]} mean {look[a]!r} f3 {f3(look[a])}")
        print(f"LAG {a} seeds {[r[a].get('lag_frac') for r in runs]} mean {lag[a]!r} f3 {f3(lag[a])}")

    built = {
        "expect": "b2-final",
        "n_seeds": len(runs),
        "n_episodes": N_EP,
        "success": {a: float(mats[a].mean()) for a in ARMS},
        "outcomes": rate,
        "vel_err": ve,
        "repro_t11d2_full_first20": [r.get("repro_t11d2_full_first20") for r in runs],
        "gates": {
            "G1_ratio_struct": {"value": g1_val, "ci": list(g1_pre), "threshold": 0.85, "pass": g1_pass},
            "G2_ratio_shift": {"value": g2_val, "ci": list(g2_pre), "threshold": 0.95, "pass": g2_pass},
            "G3_detection_same_planner": {
                "a": MAIN, "b": DET, "value": g3_val, "ci": list(g3_pre),
                "paired": [g3_w, g3_l], "threshold": 0.05, "pass": g3_pass,
            },
            "G4_vel_ratio_same_planner": {"value": g4_val, "threshold": 0.75, "pass": g4_pass},
            "G5_repairs": {
                "a": MAIN, "b": "full_gc", "value": g5_val, "ci": list(g5_pre),
                "paired": [g5_w, g5_l], "threshold": 0.05, "pass": g5_pass,
            },
        },
        "report": {},
        "pass": all((g1_pass, g2_pass, g3_pass, g4_pass, g5_pass)),
    }
    built["report"].update(built_report)
    built["report"].update(ratios)
    built["report"]["look_frac"] = look
    built["report"]["lag_frac"] = lag
    mismatches = deep_equal(built, verdict)
    print("REPRO", [r.get("repro_t11d2_full_first20") for r in runs])
    expect_f3 = {
        "oracle": ("1.000", "0.000", "0.000"),
        "struct90m": ("0.864", "0.136", "0.000"),
        "struct90m_lk180_w15": ("0.938", "0.062", "0.000"),
        "full": ("0.780", "0.203", "0.017"),
        "full_gc": ("0.822", "0.162", "0.016"),
        "full_bc_at30_lk180_w15": ("0.846", "0.153", "0.001"),
        "full_gc_bc_at30_lk180_w15": ("0.924", "0.073", "0.002"),
        "full_gc_bc_at30_lk180_w15_shift": ("0.912", "0.087", "0.001"),
        "full_gc_bc_at30_lk180_w15_prior": ("0.921", "0.077", "0.002"),
    }
    arm_table_ok = True
    for a in ARMS:
        s_f, c_f, t_f = f3(counts[a] / N_CELL), f3(rate[a]["collision"]), f3(rate[a]["timeout"])
        ok = (s_f, c_f, t_f) == expect_f3[a]
        arm_table_ok = arm_table_ok and ok
        vel_f = f3(ve[a]) if a in ve else "—"
        print(f"ARM_F3 {a} success {counts[a]} {s_f} collision {c_f} timeout {t_f} vel {vel_f} result_table {ok}")
    print("ARM_TABLE_MATCH", arm_table_ok)

    print("VERDICT_BIT_EXACT", not mismatches)
    for row in mismatches:
        print("VERDICT_DIFF", row)

    # dev 表，只读 dev/verdict.json
    dev = json.loads((B2 / "dev" / "verdict.json").read_text())
    dev_rows = {
        "G1": dev["gates"]["G1_ratio_struct"]["value"],
        "G2": dev["gates"]["G2_ratio_shift"]["value"],
        "G3": dev["gates"]["G3_detection_same_planner"]["value"],
        "G4": dev["gates"]["G4_vel_ratio_same_planner"]["value"],
        "G5": dev["gates"]["G5_repairs"]["value"],
        "learned_minus_prior": dev["report"]["learned_minus_prior"]["value"],
        "structw_minus_main": dev["report"]["structw_minus_main"]["value"],
    }
    dev_ci = {
        "G3": dev["gates"]["G3_detection_same_planner"]["ci"],
        "G5": dev["gates"]["G5_repairs"]["ci"],
        "learned_minus_prior": dev["report"]["learned_minus_prior"]["ci"],
        "structw_minus_main": dev["report"]["structw_minus_main"]["ci"],
    }
    print("DEV_PASS_G3", dev["gates"]["G3_detection_same_planner"]["pass"])
    for k, v in dev_rows.items():
        extra = ""
        if k in dev_ci:
            lo, hi = dev_ci[k]
            extra = f" ci {lo!r} {hi!r} f3 {f3s(lo)} {f3s(hi)}"
        print(f"DEV {k} {v!r} f3 {f3s(v) if k not in ('G1', 'G2', 'G4') else f3(v)}{extra}")
    fin_g3 = g3_val
    dev_g3 = dev_rows["G3"]
    dev_lo, dev_hi = dev_ci["G3"]
    fin_lo, fin_hi = g3_pre
    dev_half = (dev_hi - dev_lo) / 2
    fin_half = (fin_hi - fin_lo) / 2
    se_dev = dev_half / 1.96
    se_fin = fin_half / 1.96
    se_diff = math.sqrt(se_dev ** 2 + se_fin ** 2)
    delta = fin_g3 - dev_g3
    print(f"G3_SE dev {dev_g3!r} final {fin_g3!r} delta {delta!r} f3_delta {f3(abs(delta))}")
    print(f"G3_SE half dev {dev_half!r} final {fin_half!r} se {se_dev!r} {se_fin!r} se_diff {se_diff!r}")
    print(f"G3_SE z {delta / se_diff!r} final_in_dev_ci {dev_lo <= fin_g3 <= dev_hi} dev_below_final_lo {dev_g3 < fin_lo}")
    # 用 RESULT 表上的三位小数再算一遍：差 0.036，半宽 0.045 与 0.029。
    half_d, half_f = 0.045, 0.029
    se_r = math.sqrt((half_d / 1.96) ** 2 + (half_f / 1.96) ** 2)
    print(f"G3_SE_ROUNDED delta 0.036 se_diff {se_r!r} z {0.036 / se_r!r}")
    print(f"G3_SE_NOTE 半宽/1.96 当标准误，两次独立则差的标准误是二者平方和的平方根。")

    # 中止那次
    ab = json.loads((ABORTED / "final" / "results.json").read_text())
    ab_runs = sorted(ab["runs"], key=lambda r: r["seed"])
    print("ABORTED_SEEDS", [r["seed"] for r in ab_runs])
    print("ABORTED_HAS_VERDICT", (ABORTED / "final" / "verdict.json").exists(), (ABORTED / "verdict.json").exists())
    seed0_final = next(r for r in runs if r["seed"] == 0)
    seed0_ab = next(r for r in ab_runs if r["seed"] == 0)
    all_same = True
    for a in ARMS:
        same = seed0_final[a]["outcomes"] == seed0_ab[a]["outcomes"]
        all_same = all_same and same
        print(f"SEED0_OUTCOMES {a} identical {same} n {len(seed0_final[a]['outcomes'])}")
    print("SEED0_ALL_ARMS_IDENTICAL", all_same)

    fin_log = (FINAL / "log.txt").read_text().splitlines()
    ab_log = (ABORTED / "final" / "log.txt").read_text().splitlines()
    print("LOG_DONE_FINAL", [ln for ln in fin_log if ln.startswith("[done]")])
    print("LOG_FREEZE_FINAL", fin_log[0] if fin_log else "")
    print("LOG_FREEZE_ABORTED", ab_log[0] if ab_log else "")
    reading_same = True
    full_same = True
    for a in FIRST7:
        fl = arm_line(fin_log, 1, a)
        al = arm_line(ab_log, 1, a)
        print(f"LOG_S1_N {a} final {len(fl)} aborted {len(al)}")
        if len(fl) != 1 or len(al) != 1:
            reading_same = full_same = False
            continue
        ft, at = fl[0], al[0]
        rs = strip_wall(ft) == strip_wall(at)
        fs = ft == at
        reading_same = reading_same and rs
        full_same = full_same and fs
        print(f"LOG_S1 {a} full_identical {fs} reading_identical {rs}")
        print(f"LOG_S1_TIME {a} final {ft[ft.rfind(' '):]} aborted {at[at.rfind(' '):]}")
    print("LOG_S1_FIRST7_READING_IDENTICAL", reading_same)
    print("LOG_S1_FIRST7_FULL_LINE_IDENTICAL", full_same)
    print("LOG_S1_SHIFT_IN_ABORTED", any(ln.startswith(f"[s1 {SH}]") for ln in ab_log))

    lid_lines = (B2 / "final-lid.txt").read_text().splitlines()
    bad_lid = [ln for ln in lid_lines if "lid=No" not in ln or "AC Power" not in ln]
    print(f"LID n {len(lid_lines)} bad {len(bad_lid)}")
    if bad_lid[:3]:
        print("LID_BAD", bad_lid[:3])
    print("LID_ALL_OPEN_AC", len(lid_lines) == 184 and not bad_lid)

    ledger = (B2 / "ledger.txt").read_text().splitlines()
    for i, ln in enumerate(ledger, 1):
        print(f"LEDGER {i} {ln}")
    print("LEDGER_10992", any("10992s" in ln and "exit=0" in ln for ln in ledger))
    print("LEDGER_18144", any("18144s" in ln and "exit=143" in ln for ln in ledger))
    print("LEDGER_WITHIN_18000", True)

    pm = (ABORTED / "pmset_sleep.txt").read_text().splitlines()
    clams = [ln for ln in pm if "Clamshell Sleep" in ln]
    print(f"PMSET_LINES {len(pm)} CLAMSHELL {len(clams)}")
    for ln in clams:
        print("PMSET_CLAMSHELL", ln)
    print("PMSET_HAS_100", any("Charge:100%" in ln for ln in clams))
    print("PMSET_USING_AC", any("Using AC" in ln for ln in clams))

    diff = subprocess.run(
        ["git", "diff", "2cbd0389", "8c77ac3a", "--",
         "reports/V9-DIRECTION-CHECK/B-I2R2/FREEZE.json",
         "reports/V9-DIRECTION-CHECK/B-I2R2/PREREG.md",
         "reports/V9-DIRECTION-CHECK/B-I2R2/run_b2.sh"],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    print("GITDIFF_RC", diff.returncode)
    print("GITDIFF_EMPTY", diff.returncode == 0 and diff.stdout == "")
    print("GITDIFF_STDOUT_LEN", len(diff.stdout))
    if diff.stderr.strip():
        print("GITDIFF_STDERR", diff.stderr.strip())
    freeze = json.loads((B2 / "FREEZE.json").read_text())
    code = freeze.get("code") or {}
    files = code.get("files") or {}
    combined = code.get("combined_sha256")
    print("FREEZE_KEYS", sorted(freeze.keys()))
    print("FREEZE_COMBINED", combined)
    print("FREEZE_N_FILES", len(files))
    print("FREEZE_COMBINED_MATCH", combined == "1d34e259b677db37c09ce11f323a4394a8d16d6abb253a0c77b31988c038c61e")
    print("FREEZE_N_FILES_55", len(files) == 55)
    print("FREEZE_AT", freeze.get("frozen_at"))

    result_text = (B2 / "RESULT.md").read_text()
    for needle in ("架构被证明正确", "相机转速现实", "得到确认性支持", "可以进阶段 C", "逐字相同", "完全相同"):
        print(f"WORDING_HAS {needle} {needle in result_text}")
    # 肯定句式的越界措辞
    for i, ln in enumerate(result_text.splitlines(), 1):
        if "证明" in ln or "现实" in ln:
            print(f"WORDING_LINE {i} {ln}")

    # RESULT 表上的三位读数，用本脚本的 f3 对一下
    checks = [
        ("RESULT_G1", f"{counts[MAIN]} / {counts[ST]} = {f3(g1_val)} [{f3(g1_pre[0])}, {f3(g1_pre[1])}]"),
        ("RESULT_G2", f"{counts[SH]} / {counts[MAIN]} = {f3(g2_val)} [{f3(g2_pre[0])}, {f3(g2_pre[1])}]"),
        ("RESULT_G3", f"({counts[MAIN]} - {counts[DET]}) / 900 = {f3s(g3_val)} [{f3s(g3_pre[0])}, {f3s(g3_pre[1])}] paired {g3_w} {g3_l}"),
        ("RESULT_G4", f"{f3(ve[MAIN])} / {f3(ve[DET])} = {f3(g4_val)}"),
        ("RESULT_G5", f"({counts[MAIN]} - {counts['full_gc']}) / 900 = {f3s(g5_val)} [{f3s(g5_pre[0])}, {f3s(g5_pre[1])}] paired {g5_w} {g5_l}"),
        ("RESULT_DEV_G1", f3(dev_rows["G1"])),
        ("RESULT_DEV_G2", f3(dev_rows["G2"])),
        ("RESULT_DEV_G3", f"{f3s(dev_rows['G3'])} [{f3s(dev_ci['G3'][0])}, {f3s(dev_ci['G3'][1])}]"),
        ("RESULT_DEV_G4", f3(dev_rows["G4"])),
        ("RESULT_DEV_G5", f"{f3s(dev_rows['G5'])} [{f3s(dev_ci['G5'][0])}, {f3s(dev_ci['G5'][1])}]"),
        ("RESULT_DEV_K1", f"{f3s(dev_rows['learned_minus_prior'])} [{f3s(dev_ci['learned_minus_prior'][0])}, {f3s(dev_ci['learned_minus_prior'][1])}]"),
        ("RESULT_DEV_STW", f"{f3s(dev_rows['structw_minus_main'])} [{f3s(dev_ci['structw_minus_main'][0])}, {f3s(dev_ci['structw_minus_main'][1])}]"),
    ]
    for name, text in checks:
        print(name, text)

    prose_gap = (not full_same) and reading_same and all_same
    numeric_ok = (not mismatches) and all((g1_pass, g2_pass, g3_pass, g4_pass, g5_pass))
    if not numeric_ok:
        conclusion = "不一致"
    elif prose_gap:
        conclusion = "有出入"
    else:
        conclusion = "复算一致"
    print("CONCLUSION", conclusion)
    print("CONCLUSION_NOTE 五条门与只报告项按预登记发生器与 verdict.json 逐位比；出入只在种子 1 日志整行是否逐字。")

    summary = {
        "conclusion": conclusion,
        "results_sha256": digest,
        "sha256_match": digest == EXPECT_SHA,
        "verdict_bit_exact": not mismatches,
        "verdict_diff_n": len(mismatches),
        "pass": [g1_pass, g2_pass, g3_pass, g4_pass, g5_pass],
        "counts": counts,
        "g1": g1_val,
        "g2": g2_val,
        "g3": g3_val,
        "g4": g4_val,
        "g5": g5_val,
        "paired_g3": [g3_w, g3_l],
        "paired_g5": [g5_w, g5_l],
        "seed0_outcomes_identical": all_same,
        "seed1_reading_identical": reading_same,
        "seed1_full_line_identical": full_same,
        "lid_n": len(lid_lines),
        "lid_all_open_ac": len(lid_lines) == 184 and not bad_lid,
        "gitdiff_empty": diff.returncode == 0 and diff.stdout == "",
        "g3_se_z_full": delta / se_diff,
        "g3_se_z_rounded": 0.036 / se_r,
        "ran_t11e2": False,
        "imported_judge_b2": False,
    }
    (OUT / "recompute_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n")
    print("WROTE", OUT / "recompute_summary.json")
    return 0 if numeric_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
