"""放大计划阶段 B 的判定：从 t11e2 的 results.json 出发，按预登记的四条门判定，区间按回合整簇重抽样。

簇是回合：三个种子跑的是同一批回合，同一回合在不同种子之间不独立。每次有放回地抽同样多的回合，
在抽中的回合 × 三个种子上重算各臂成功率和各统计量；4000 次，随机种子 0，95% 百分位区间。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/B-I2R/judge_b.py --results <results.json> --main full_gc_vp --out <verdict.json>
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

N_BOOT, BOOT_SEED = 4000, 0


def succ_matrix(runs, arm):
    """[种子, 回合] 的 0/1 成功矩阵。"""
    return np.array([[o == "success" for o in r[arm]["outcomes"]] for r in runs], float)


def paired(runs, a, b):
    w = l = 0
    for r in runs:
        for x, y in zip(r[a]["outcomes"], r[b]["outcomes"]):
            w += x == "success" and y != "success"; l += x != "success" and y == "success"
    return w, l


def boot(stat, mats, n_ep):
    rng = np.random.default_rng(BOOT_SEED)
    vals = []
    for _ in range(N_BOOT):
        idx = rng.integers(0, n_ep, n_ep)
        vals.append(stat({k: m[:, idx] for k, m in mats.items()}))
    lo, hi = np.percentile(vals, [2.5, 97.5])
    return float(lo), float(hi)


def judge(res: dict, main: str) -> dict:
    runs = res["runs"]
    sh, pr = main + "_shift", main + "_prior"
    arms = [a for a in ("struct90m", "full", main, sh, pr, "oracle") if a in runs[0]]
    mats = {a: succ_matrix(runs, a) for a in arms}
    n_ep = mats[main].shape[1]
    if any(m.shape != mats[main].shape for m in mats.values()):
        raise RuntimeError("各臂的回合数不一致")
    s = {a: float(m.mean()) for a, m in mats.items()}
    ve = {a: float(np.mean([r[a]["near_vel_err_median"] for r in runs])) for a in ("full", main)}
    v = {"n_seeds": len(runs), "n_episodes": n_ep, "success": s, "vel_err": ve, "gates": {}, "report": {}}
    g = v["gates"]
    g["G1_ratio_struct"] = {"value": s[main] / s["struct90m"], "ci": boot(lambda m: m[main].mean() / m["struct90m"].mean(), mats, n_ep),
                            "threshold": 0.85}
    g["G1_ratio_struct"]["pass"] = bool(g["G1_ratio_struct"]["value"] >= 0.85)
    g["G2_ratio_shift"] = {"value": s[sh] / s[main], "ci": boot(lambda m: m[sh].mean() / m[main].mean(), mats, n_ep), "threshold": 0.95}
    g["G2_ratio_shift"]["pass"] = bool(g["G2_ratio_shift"]["value"] >= 0.95)
    w, l = paired(runs, main, "full")
    g["G3_gain_vs_full"] = {"value": s[main] - s["full"], "ci": boot(lambda m: m[main].mean() - m["full"].mean(), mats, n_ep),
                            "paired": [w, l], "threshold": 0.05}
    x = g["G3_gain_vs_full"]
    x["pass"] = bool(x["value"] >= 0.05 and x["ci"][0] > 0)          # r1：配对胜负只报告，不设门
    g["G4_vel_ratio"] = {"value": ve[main] / ve["full"], "threshold": 0.75}
    g["G4_vel_ratio"]["pass"] = bool(g["G4_vel_ratio"]["value"] <= 0.75)
    v["pass"] = all(x["pass"] for x in g.values())
    if pr in mats:
        w, l = paired(runs, main, pr)
        v["report"]["learned_minus_prior"] = {"value": s[main] - s[pr], "ci": boot(lambda m: m[main].mean() - m[pr].mean(), mats, n_ep),
                                              "paired": [w, l]}
    if "oracle" in mats:
        v["report"]["main_over_oracle"] = s[main] / s["oracle"]
    return v


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", type=Path, required=True)
    ap.add_argument("--main", required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    v = judge(json.loads(args.results.read_text()), args.main)
    args.out.write_text(json.dumps(v, ensure_ascii=False, indent=1))
    for k, x in v["gates"].items():
        ci = f" [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}]" if "ci" in x else ""
        print(f"{k}: {x['value']:.3f}{ci}" + (f" 配对 {x['paired'][0]} 比 {x['paired'][1]}" if "paired" in x else "")
              + f" 门 {x['threshold']} → {'过' if x['pass'] else '不过'}")
    for k, x in v["report"].items():
        print(f"[只报告] {k}: {x if not isinstance(x, dict) else x}")
    print("成功率", {a: round(x, 3) for a, x in v["success"].items()}, "→", "四条都过" if v["pass"] else "有门不过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
