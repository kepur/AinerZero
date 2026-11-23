#!/usr/bin/env python3
"""A41 独立复算。不 import judge_b，不 import t11e2，不调用 setup_episode。"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

ROOT = Path("/Users/mac/AinerWorkFlow/AinerZero")
B = ROOT / "reports/V9-DIRECTION-CHECK/B-I2R"
FINAL = B / "final/results.json"
VERDICT = B / "final/verdict.json"
HERE = Path(__file__).resolve().parent
N_BOOT = 4000
MAIN = "full_gc"


def matrix(runs, arm):
    return np.array([[1.0 if o == "success" else 0.0 for o in r[arm]["outcomes"]] for r in runs])


def paired(runs, a, b):
    w = l = 0
    for r in runs:
        for x, y in zip(r[a]["outcomes"], r[b]["outcomes"]):
            if x == "success" and y != "success":
                w += 1
            elif x != "success" and y == "success":
                l += 1
    return w, l


def boot(stat, mats, n_ep, seed):
    rng = np.random.default_rng(seed)
    vals = np.empty(N_BOOT)
    for i in range(N_BOOT):
        idx = rng.integers(0, n_ep, n_ep)
        vals[i] = stat({k: m[:, idx] for k, m in mats.items()})
    lo, hi = np.percentile(vals, [2.5, 97.5])
    return float(lo), float(hi)


def gates(res, seed):
    runs = res["runs"]
    shift, prior = MAIN + "_shift", MAIN + "_prior"
    arms = [a for a in ("struct90m", "full", MAIN, shift, prior, "oracle") if a in runs[0]]
    mats = {a: matrix(runs, a) for a in arms}
    n_ep = mats[MAIN].shape[1]
    if any(m.shape != (len(runs), n_ep) for m in mats.values()):
        raise RuntimeError("回合数不一致")
    success = {a: float(m.mean()) for a, m in mats.items()}
    vel = {a: float(np.mean([r[a]["near_vel_err_median"] for r in runs])) for a in ("full", MAIN)}
    g1 = success[MAIN] / success["struct90m"]
    g2 = success[shift] / success[MAIN]
    g3 = success[MAIN] - success["full"]
    g4 = vel[MAIN] / vel["full"]
    w, l = paired(runs, MAIN, "full")
    g1_ci = boot(lambda m: m[MAIN].mean() / m["struct90m"].mean(), mats, n_ep, seed)
    g2_ci = boot(lambda m: m[shift].mean() / m[MAIN].mean(), mats, n_ep, seed)
    g3_ci = boot(lambda m: m[MAIN].mean() - m["full"].mean(), mats, n_ep, seed)
    out = {
        "n_seeds": len(runs),
        "n_episodes": int(n_ep),
        "shapes": {a: list(m.shape) for a, m in mats.items()},
        "success": success,
        "per_seed_gain": [
            float(mats[MAIN][i].mean() - mats["full"][i].mean()) for i in range(len(runs))
        ],
        "vel_err": vel,
        "G1": {"value": g1, "ci": g1_ci, "pass": bool(g1 >= 0.85)},
        "G2": {"value": g2, "ci": g2_ci, "pass": bool(g2 >= 0.95)},
        "G3": {"value": g3, "ci": g3_ci, "paired": [w, l],
               "pass": bool(g3 >= 0.05 and g3_ci[0] > 0)},
        "G4": {"value": g4, "pass": bool(g4 <= 0.75)},
    }
    wp, lp = paired(runs, MAIN, prior)
    out["learned_minus_prior"] = {
        "value": success[MAIN] - success[prior],
        "ci": boot(lambda m: m[MAIN].mean() - m[prior].mean(), mats, n_ep, seed),
        "paired": [wp, lp],
    }
    out["main_over_oracle"] = success[MAIN] / success["oracle"]
    out["struct_over_oracle"] = success["struct90m"] / success["oracle"]
    ws, ls = paired(runs, "struct90m", MAIN)
    out["struct_minus_main"] = {"value": success["struct90m"] - success[MAIN], "paired": [ws, ls]}
    return out


def mean_field(runs, arm, path):
    vals = []
    for r in runs:
        cur = r[arm]
        for key in path:
            cur = cur[key]
        vals.append(float(cur))
    return float(np.mean(vals)), vals


def report_numbers(res):
    runs = res["runs"]
    def arm_mean(arm, *path):
        return mean_field(runs, arm, path)
    cf = {}
    for kind in ("learned/disk", "learned/none", "learned/wall_pillar", "prior/disk", "prior/none", "prior/wall_pillar"):
        cf[kind] = arm_mean("full_gc", "cf", kind, "median")
    return {
        "pose_full_gc": arm_mean("full_gc", "pose_err_mean"),
        "pose_full": arm_mean("full", "pose_err_mean"),
        "map_center": arm_mean("full_gc", "map", "center_err_median"),
        "map_phantom": arm_mean("full_gc", "map", "phantom_per_ep"),
        "map_missing_gc": arm_mean("full_gc", "map", "missing_per_ep"),
        "map_missing_full": arm_mean("full", "map", "missing_per_ep"),
        "det3_gc": arm_mean("full_gc", "det_err", "within3"),
        "det5_gc": arm_mean("full_gc", "det_err", "within5"),
        "det3_full": arm_mean("full", "det_err", "within3"),
        "det5_full": arm_mean("full", "det_err", "within5"),
        "col_gc": arm_mean("full_gc", "collision"),
        "to_gc": arm_mean("full_gc", "timeout"),
        "col_full": arm_mean("full", "collision"),
        "to_full": arm_mean("full", "timeout"),
        "col_struct": arm_mean("struct90m", "collision"),
        "to_struct": arm_mean("struct90m", "timeout"),
        "cf": {k: v[0] for k, v in cf.items()},
        "cf_per_seed": {k: v[1] for k, v in cf.items()},
    }


def hist_gain(path, a, b):
    res = json.loads(Path(path).read_text())
    mats = {a: matrix(res["runs"], a), b: matrix(res["runs"], b)}
    return float(mats[a].mean() - mats[b].mean())


def arm_mean_only(path, arm):
    res = json.loads(Path(path).read_text())
    return float(matrix(res["runs"], arm).mean())


def compare(got, official, seed_label):
    diffs = {}
    for name in ("G1", "G2", "G3", "G4"):
        key = {"G1": "G1_ratio_struct", "G2": "G2_ratio_shift", "G3": "G3_gain_vs_full", "G4": "G4_vel_ratio"}[name]
        src = official["gates"][key]
        item = {"value_abs": abs(got[name]["value"] - src["value"]), "pass_equal": got[name]["pass"] == src["pass"]}
        if "ci" in got[name]:
            item["ci_abs"] = [abs(got[name]["ci"][0] - src["ci"][0]), abs(got[name]["ci"][1] - src["ci"][1])]
        if "paired" in got[name]:
            item["paired_equal"] = got[name]["paired"] == src["paired"]
        diffs[name] = item
    return {"seed": seed_label, "diffs": diffs}


def main():
    res = json.loads(FINAL.read_text())
    official = json.loads(VERDICT.read_text())
    g0 = gates(res, 0)
    g1 = gates(res, 1)
    g12345 = gates(res, 12345)
    rep = report_numbers(res)
    t11g3 = hist_gain(ROOT / "reports/V9-DIRECTION-CHECK/T10/t11g3/results.json", "full_gc", "full")
    dev = hist_gain(B / "dev/results.json", "full_gc", "full")
    a2 = arm_mean_only(ROOT / "reports/V9-DIRECTION-CHECK/T10/a2-gap/results.json", "full_gc")
    d2 = arm_mean_only(ROOT / "reports/V9-DIRECTION-CHECK/T10/t11d2/results.json", "full")
    out = {
        "args": res["args"],
        "seed0": g0,
        "seed1": {k: g1[k] for k in ("G1", "G2", "G3")},
        "seed12345": {k: g12345[k] for k in ("G1", "G2", "G3")},
        "vs_verdict_seed0": compare(g0, official, 0),
        "report": rep,
        "history": {"t11g3": t11g3, "a2_full_gc": a2, "t11d2_full": d2, "a2_minus_t11d2": a2 - d2, "dev": dev},
        "repro_seed0": next(r["repro_t11d2_full_first20"] for r in res["runs"] if r["seed"] == 0),
    }
    (HERE / "recompute_metrics.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    d = out["vs_verdict_seed0"]["diffs"]
    print("max value", max(x["value_abs"] for x in d.values()))
    print("max ci", max(c for x in d.values() if "ci_abs" in x for c in x["ci_abs"]))
    print("G3", g0["G3"])
    print("per seed", g0["per_seed_gain"])
    print("prior", g0["learned_minus_prior"])
    print("ratios", g0["main_over_oracle"], g0["struct_over_oracle"], g0["struct_minus_main"])
    print("report", json.dumps(rep, ensure_ascii=False)[:2000])
    print("history", out["history"])
    print("seed1 G3", g1["G3"]["ci"], "G1", g1["G1"]["ci"], "G2", g1["G2"]["ci"])
    print("seed12345", {k: g12345[k]["ci"] for k in ("G1", "G2", "G3")})


if __name__ == "__main__":
    main()
