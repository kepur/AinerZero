"""A42 独立复算。不 import r4_read / r7_read / r7b_read。

从 results.json 重算 R4 / R7 的点估计、配对和回合整簇（或冒烟的种子×回合）区间，
并核对几份已有结果是否逐回合相同。区间：4000 次，numpy default_rng(0)，
np.percentile 的 2.5 与 97.5（与读数脚本同一算法，代码是这里重写的）。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]  # reports/V9-DIRECTION-CHECK
T10 = ROOT / "T10"
N_BOOT, BOOT_SEED = 4000, 0


def load(rel):
    return json.loads((T10 / rel).read_text())


def runs_by_seed(doc):
    return sorted(doc["runs"], key=lambda r: r["seed"])


def succ(runs, arm):
    return np.array([[o == "success" for o in r[arm]["outcomes"]] for r in runs], float)


def rate(runs, arm, key):
    return float(np.mean([r[arm][key] for r in runs]))


def boot_cluster(d, separate=None):
    """separate=(a, b) 时按 mean(a)−mean(b) 抽，与 r4_read.boot 同一浮点路径。"""
    rng = np.random.default_rng(BOOT_SEED)
    n = d.shape[1] if separate is None else separate[0].shape[1]
    v = []
    for _ in range(N_BOOT):
        i = rng.integers(0, n, n)
        if separate is None:
            v.append(d[:, i].mean())
        else:
            a, b = separate
            v.append(a[:, i].mean() - b[:, i].mean())
    lo, hi = np.percentile(v, [2.5, 97.5])
    return float(lo), float(hi)


def boot_units(x):
    rng = np.random.default_rng(BOOT_SEED)
    n = len(x)
    v = [x[rng.integers(0, n, n)].mean() for _ in range(N_BOOT)]
    lo, hi = np.percentile(v, [2.5, 97.5])
    return float(lo), float(hi)


def sdiff(m, runs, a, b, mode, r4_path=False):
    x = m[a] - m[b]
    w = int(((m[a] == 1) & (m[b] == 0)).sum())
    l_ = int(((m[a] == 0) & (m[b] == 1)).sum())
    if mode == "smoke":
        ci = boot_units(x.ravel())
    elif r4_path:
        ci = boot_cluster(x, separate=(m[a], m[b]))
    else:
        ci = boot_cluster(x)
    point = float(m[a].mean() - m[b].mean()) if r4_path else float(x.mean())
    return {
        "value": point,
        "ci": ci,
        "paired": [w, l_],
        "collision_delta": rate(runs, a, "collision") - rate(runs, b, "collision"),
        "timeout_delta": rate(runs, a, "timeout") - rate(runs, b, "timeout"),
    }


def common_steps(runs, arms):
    st = {a: [] for a in arms}
    for r in runs:
        n = len(r[arms[0]]["outcomes"])
        for k in range(n):
            if all(r[a]["outcomes"][k] == "success" for a in arms):
                for a in arms:
                    st[a].append(r[a]["steps"][k])
    return {a: np.array(x, float) for a, x in st.items()}


def mismatch(a_out, b_out, a_steps=None, b_steps=None):
    n = min(len(a_out), len(b_out))
    bad = [i for i in range(n) if a_out[i] != b_out[i] or (
        a_steps is not None and a_steps[i] != b_steps[i])]
    return {"n_compared": n, "len_a": len(a_out), "len_b": len(b_out), "n_mismatch": len(bad), "first": bad[:8]}


def arm_of(run, name):
    return run[name]["outcomes"], run[name].get("steps")


def main() -> int:
    out = {}

    # ----- 逐回合对照 -----
    r4bc = runs_by_seed(load("r4-smoke-bc/results.json"))
    r7s = runs_by_seed(load("r7-smoke/results.json"))
    r7c = runs_by_seed(load("r7-check/results.json"))
    r7b = runs_by_seed(load("r7b-check/results.json"))
    t11 = {r["seed"]: r for r in load("t11d2/results.json")["runs"]}
    cmp_ = {}
    s0_r4 = next(r for r in r4bc if r["seed"] == 0)
    s0_r7 = next(r for r in r7s if r["seed"] == 0)
    a_o, a_s = arm_of(s0_r4, "full_gc_bc_at30")
    b_o, b_s = arm_of(s0_r7, "full_gc_bc_at30")
    cmp_["r4smoke_bc_vs_r7smoke_bc_seed0"] = mismatch(a_o, b_o, a_s, b_s)

    chk = r7c[0]
    o1, s1 = arm_of(chk, "full_gc_bc_at30_lk0")
    o2, s2 = arm_of(chk, "full_gc_bc_at30")
    cmp_["r7check_lk0_vs_bc"] = mismatch(o1, o2, s1, s2)
    o1, s1 = arm_of(chk, "struct90m_lk0")
    o2, s2 = arm_of(chk, "struct90m")
    cmp_["r7check_struct_lk0_vs_struct"] = mismatch(o1, o2, s1, s2)
    o1, s1 = arm_of(r7b[0], "full_gc_bc_at30_lk180_w180")
    o2, s2 = arm_of(r7b[0], "full_gc_bc_at30_lk180")
    cmp_["r7bcheck_w180_vs_lk180"] = mismatch(o1, o2, s1, s2)
    o1, s1 = arm_of(r7b[0], "struct90m_lk180_w180")
    o2, s2 = arm_of(r7b[0], "struct90m_lk180")
    cmp_["r7bcheck_struct_w180_vs_struct_lk"] = mismatch(o1, o2, s1, s2)
    o1, s1 = arm_of(r7b[0], "full_gc_bc_at30_lk180")
    o2, s2 = arm_of(chk, "full_gc_bc_at30_lk180")
    cmp_["r7bcheck_lk180_vs_r7check_lk180"] = mismatch(o1, o2, s1, s2)

    # r7-check 只跑了 20 个回合；日志里「与 T11d-2 逐回合不同」比的是整表长度。这里比前 20。
    ref = t11[0]["struct90m"]
    # T11d-2 的结果里没有逐步步数，只能比结局。r7-check 只跑了前 20 个回合。
    cmp_["r7check_struct_vs_t11d2_first20"] = mismatch(
        chk["struct90m"]["outcomes"], ref["outcomes"][:20])
    cmp_["r7check_struct_vs_t11d2_fulllength"] = {
        "len_run": len(chk["struct90m"]["outcomes"]),
        "len_t11d2": len(ref["outcomes"]),
        "lists_equal": chk["struct90m"]["outcomes"] == ref["outcomes"],
    }
    for r in r7s:
        ref = t11[r["seed"]]["struct90m"]
        cmp_[f"r7smoke_struct_vs_t11d2_seed{r['seed']}"] = mismatch(
            r["struct90m"]["outcomes"], ref["outcomes"])
    cmp_["repro_flags"] = {
        "r4-smoke-bc": r4bc[0].get("repro_t11d2_full_first20"),
        "r7-smoke": r7s[0].get("repro_t11d2_full_first20"),
        "r7-check": r7c[0].get("repro_t11d2_full_first20"),
        "r7b-check": r7b[0].get("repro_t11d2_full_first20"),
        "r4-confirm": runs_by_seed(load("r4-confirm/results.json"))[0].get("repro_t11d2_full_first20"),
        "r7-confirm": runs_by_seed(load("r7-confirm/results.json"))[0].get("repro_t11d2_full_first20"),
    }
    out["compare"] = cmp_

    # ----- R4 确认 -----
    r4 = runs_by_seed(load("r4-confirm/results.json"))
    arms = ("full_gc_bc_at30", "full_gc", "full_gc_at30", "full_gc_bk_at30", "struct90m")
    m = {a: succ(r4, a) for a in arms}
    main = sdiff(m, r4, "full_gc_bc_at30", "full_gc", "confirm", r4_path=True)
    out["r4_confirm"] = {
        "n_seeds": len(r4),
        "n_episodes": int(m["full_gc"].shape[1]),
        "episodes_from": load("r4-confirm/results.json")["args"]["episodes_from"],
        "success": {a: float(m[a].mean()) for a in arms},
        "timeout": {a: rate(r4, a, "timeout") for a in arms},
        "collision": {a: rate(r4, a, "collision") for a in arms},
        "main_bc_minus_full_gc": main,
        "pass_rule": bool(main["ci"][0] > 0 and main["timeout_delta"] <= 0.01),
        "per_seed_success": {a: [float(x) for x in m[a].mean(1)] for a in arms},
    }

    # ----- R7 确认 + 事后另算 -----
    r7 = runs_by_seed(load("r7-confirm/results.json"))
    BC, LK, GP, ST, STL = (
        "full_gc_bc_at30", "full_gc_bc_at30_lk180", "full_gc_bc_at30_gp", "struct90m", "struct90m_lk180")
    arms = (BC, LK, GP, ST, STL)
    m = {a: succ(r7, a) for a in arms}
    lk_bc = sdiff(m, r7, LK, BC, "confirm")
    st = common_steps(r7, (BC, LK, GP, ST))
    gain = st[BC] - st[LK]
    post = sdiff(m, r7, STL, LK, "confirm")
    out["r7_confirm"] = {
        "n_seeds": len(r7),
        "n_episodes": int(m[BC].shape[1]),
        "episodes_from": load("r7-confirm/results.json")["args"]["episodes_from"],
        "success": {a: float(m[a].mean()) for a in arms},
        "collision": {a: rate(r7, a, "collision") for a in arms},
        "timeout": {a: rate(r7, a, "timeout") for a in arms},
        "lk_minus_bc": lk_bc,
        "pass_rule": bool(lk_bc["ci"][0] > 0 and lk_bc["timeout_delta"] <= 0.01 and lk_bc["collision_delta"] <= 0.01),
        "gp_minus_bc": sdiff(m, r7, GP, BC, "confirm"),
        "struct_minus_lk": sdiff(m, r7, ST, LK, "confirm"),
        "struct_lk_minus_struct": sdiff(m, r7, STL, ST, "confirm"),
        "posthoc_struct_lk_minus_lk": post,
        "posthoc_ci_contains_0": bool(post["ci"][0] <= 0 <= post["ci"][1]),
        "n_common": int(len(gain)),
        "mean_steps": {a: float(st[a].mean()) for a in st},
        "steps_gain": {"value": float(gain.mean()), "ci": boot_units(gain)},
        "per_seed_lk": [float(x) for x in m[LK].mean(1)],
        "per_seed_bc": [float(x) for x in m[BC].mean(1)],
    }

    # ----- R7 冒烟选档 -----
    arms_s = (BC, "full_gc_bc_at30_lk45", "full_gc_bc_at30_lk90", LK, GP, ST,
              "struct90m_lk45", "struct90m_lk90", STL)
    m = {a: succ(r7s, a) for a in arms_s}
    smoke = {}
    for X in ("full_gc_bc_at30_lk45", "full_gc_bc_at30_lk90", LK):
        st = common_steps(r7s, (BC, X, GP, ST))
        gain = st[BC] - st[X]
        sv = sdiff(m, r7s, X, BC, "smoke")
        passed = bool(boot_units(gain)[0] > 0 and sv["collision_delta"] <= 0.02 and sv["value"] >= -0.01)
        smoke[X] = {
            "n_common": int(len(gain)),
            "steps_gain": {"value": float(gain.mean()), "ci": boot_units(gain)},
            "success_vs_bc": sv,
            "pass": passed,
        }
    order = ("full_gc_bc_at30_lk45", "full_gc_bc_at30_lk90", LK)
    passed = [X for X in order if smoke[X]["pass"]]
    chosen = max(passed, key=lambda X: (smoke[X]["success_vs_bc"]["value"], smoke[X]["steps_gain"]["value"], -order.index(X)))
    out["r7_smoke"] = {"per": smoke, "chosen": chosen, "episodes_from": load("r7-smoke/results.json")["args"]["episodes_from"]}

    # R7-b 冒烟：判据与 R7 冒烟相同，过了的档里取名单里最靠前的（w 最小）。确认段结果文件还不在。
    r7b_doc = load("r7b-smoke/results.json")
    r7b_runs = runs_by_seed(r7b_doc)
    W_ARMS = ("full_gc_bc_at30_lk180_w15", "full_gc_bc_at30_lk180_w30",
              "full_gc_bc_at30_lk180_w45", "full_gc_bc_at30_lk180_w90")
    chk_b = {}
    ref7 = {r["seed"]: r for r in r7s}
    for r in r7b_runs:
        for a in (BC, LK):
            chk_b[f"{r['seed']}/{a}"] = mismatch(
                r[a]["outcomes"], ref7[r["seed"]][a]["outcomes"], r[a]["steps"], ref7[r["seed"]][a]["steps"])
    mb = {a: succ(r7b_runs, a) for a in (BC, LK) + W_ARMS + (GP, ST)}
    per_b = {}
    for X in W_ARMS:
        st = common_steps(r7b_runs, (BC, X, GP, ST))
        gain = st[BC] - st[X]
        sv = sdiff(mb, r7b_runs, X, BC, "smoke")
        per_b[X] = {
            "n_common": int(len(gain)),
            "steps_gain": {"value": float(gain.mean()), "ci": boot_units(gain)},
            "success_vs_bc": sv,
            "pass": bool(boot_units(gain)[0] > 0 and sv["collision_delta"] <= 0.02 and sv["value"] >= -0.01),
        }
    passed_b = [X for X in W_ARMS if per_b[X]["pass"]]
    out["r7b_smoke"] = {
        "episodes_from": r7b_doc["args"]["episodes_from"],
        "check_vs_r7_smoke": chk_b,
        "check_ok": all(v["n_mismatch"] == 0 and v["len_a"] == v["len_b"] for v in chk_b.values()),
        "per": per_b,
        "chosen": passed_b[0] if passed_b else None,
    }

    dest = Path(__file__).resolve().parent / "recompute_metrics.json"
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
