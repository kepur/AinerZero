"""放大计划阶段 B 重做（B-I2R2）的判定：从 t11e2 的 results.json 出发，按预登记的五条门判定。

区间按回合整簇重抽样：三个种子跑的是同一批回合，同一回合在不同种子之间不独立。每次有放回地抽同样多的回合，
在抽中的回合 × 三个种子上重算统计量；4000 次，每个统计量各用一个新的随机数发生器（种子 0），95% 百分位区间。
配对胜负：同一种子、同一回合上，A 成功而 B 不成功算 A 胜；只报告。
点估计按成功数算：差是成功数之差除以总格数，比是成功数之比。这样恰好等于门槛时按「≥」判过，不会因为
mean(a) − mean(b) 的浮点减法落到门槛下面一档（复核 A43 备注 1）。区间仍按均值之差重抽样，只和 0 比。

五条门（主臂 M = full_gc_bc_at30_lk180_w15）：
  G1 M / struct90m ≥ 0.85（点估计）；
  G2 M_shift / M ≥ 0.95（点估计）；
  G3 同一套规划与相机下比检测：M − full_bc_at30_lk180_w15 ≥ 0.05，且区间下界 > 0；
  G4 同一套规划与相机下的近处速度误差：M / full_bc_at30_lk180_w15 ≤ 0.75（各种子中位数的平均）；
  G5 修复本身：M − full_gc ≥ 0.05，且区间下界 > 0。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/B-I2R2/judge_b2.py --results <results.json> --expect b2-final --out <verdict.json>
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

N_BOOT, BOOT_SEED = 4000, 0
MAIN = "full_gc_bc_at30_lk180_w15"
DET = "full_bc_at30_lk180_w15"                           # T11d-2 的检测，规划与相机同主臂
SH, PR = MAIN + "_shift", MAIN + "_prior"
ST, STW = "struct90m", "struct90m_lk180_w15"
ARMS = ("oracle", ST, STW, "full", "full_gc", DET, MAIN, SH, PR)
EXPECT = {"b2-final": (300, 3), "b2-dev": (100, 3)}      # 回合数、种子数


def succ_matrix(runs, arm):
    """[种子, 回合] 的 0/1 成功矩阵。"""
    return np.array([[o == "success" for o in r[arm]["outcomes"]] for r in runs], float)


def paired(runs, a, b):
    w = l = 0
    for r in runs:
        for x, y in zip(r[a]["outcomes"], r[b]["outcomes"], strict=True):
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


def count(mats, a):
    return int(mats[a].sum())


def diff(runs, mats, n_ep, a, b):
    w, l = paired(runs, a, b)
    return {"a": a, "b": b, "value": (count(mats, a) - count(mats, b)) / mats[a].size,   # 按成功数，见文首
            "ci": boot(lambda m: m[a].mean() - m[b].mean(), mats, n_ep), "paired": [w, l]}


def judge(res: dict, expect: str) -> dict:
    runs = sorted(res["runs"], key=lambda r: r["seed"])
    if res["args"]["episodes_from"] != expect:
        raise RuntimeError(f"结果来自 {res['args']['episodes_from']}，不是 {expect}")
    n_want, s_want = EXPECT[expect]
    if [r["seed"] for r in runs] != list(range(s_want)):
        raise RuntimeError("种子不是 0、1、2")
    for a in ARMS:
        if any(a not in r for r in runs):
            raise RuntimeError(f"缺臂 {a}")
        if any(len(r[a]["outcomes"]) != n_want for r in runs):
            raise RuntimeError(f"{a} 不是每个种子 {n_want} 个回合")
    mats = {a: succ_matrix(runs, a) for a in ARMS}
    if any(m.shape != (s_want, n_want) for m in mats.values()):
        raise RuntimeError(f"各臂要 {s_want} 个种子 × {n_want} 个回合")
    n_ep = n_want
    s = {a: float(m.mean()) for a, m in mats.items()}
    rate = {a: {k: float(np.mean([r[a][k] for r in runs])) for k in ("success", "collision", "timeout")} for a in ARMS}
    ve = {a: float(np.mean([r[a]["near_vel_err_median"] for r in runs])) for a in ("full", "full_gc", DET, MAIN)}
    v = {"expect": expect, "n_seeds": len(runs), "n_episodes": n_ep, "success": s, "outcomes": rate, "vel_err": ve,
         "repro_t11d2_full_first20": [r.get("repro_t11d2_full_first20") for r in runs], "gates": {}, "report": {}}
    g = v["gates"]
    g["G1_ratio_struct"] = {"value": count(mats, MAIN) / count(mats, ST), "ci": boot(lambda m: m[MAIN].mean() / m[ST].mean(), mats, n_ep), "threshold": 0.85}
    g["G1_ratio_struct"]["pass"] = bool(g["G1_ratio_struct"]["value"] >= 0.85)
    g["G2_ratio_shift"] = {"value": count(mats, SH) / count(mats, MAIN), "ci": boot(lambda m: m[SH].mean() / m[MAIN].mean(), mats, n_ep), "threshold": 0.95}
    g["G2_ratio_shift"]["pass"] = bool(g["G2_ratio_shift"]["value"] >= 0.95)
    g["G3_detection_same_planner"] = diff(runs, mats, n_ep, MAIN, DET) | {"threshold": 0.05}
    g["G4_vel_ratio_same_planner"] = {"value": ve[MAIN] / ve[DET], "threshold": 0.75}
    g["G4_vel_ratio_same_planner"]["pass"] = bool(g["G4_vel_ratio_same_planner"]["value"] <= 0.75)
    g["G5_repairs"] = diff(runs, mats, n_ep, MAIN, "full_gc") | {"threshold": 0.05}
    for k in ("G3_detection_same_planner", "G5_repairs"):
        g[k]["pass"] = bool(g[k]["value"] >= 0.05 and g[k]["ci"][0] > 0)
    v["pass"] = all(x["pass"] for x in g.values())
    rp = v["report"]
    for key, a, b in (("main_minus_full", MAIN, "full"),               # 原 G3 的字面：整套对 T11d-2 的整套
                      ("gc_minus_full", "full_gc", "full"),            # 阶段 B 的 G3 在新回合上
                      ("det_minus_full", DET, "full"),                 # 修复用在 T11d-2 的检测上
                      ("learned_minus_prior", MAIN, PR),               # 短板 K1
                      ("struct_minus_main", ST, MAIN),
                      ("structw_minus_main", STW, MAIN),               # 参照加同一档去看
                      ("structw_minus_struct", STW, ST)):
        rp[key] = diff(runs, mats, n_ep, a, b)
        rp[key]["collision_delta"] = rate[a]["collision"] - rate[b]["collision"]
        rp[key]["timeout_delta"] = rate[a]["timeout"] - rate[b]["timeout"]
    rp["main_over_oracle"] = count(mats, MAIN) / count(mats, "oracle")
    rp["struct_over_oracle"] = count(mats, ST) / count(mats, "oracle")
    rp["main_over_structw"] = count(mats, MAIN) / count(mats, STW)
    rp["look_frac"] = {a: float(np.mean([r[a].get("look_frac", float("nan")) for r in runs])) for a in (DET, MAIN, SH, PR, STW)}
    rp["lag_frac"] = {a: float(np.mean([r[a].get("lag_frac", float("nan")) for r in runs])) for a in (DET, MAIN, SH, PR, STW)}
    return v


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", type=Path, required=True)
    ap.add_argument("--expect", choices=tuple(EXPECT), required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    v = judge(json.loads(args.results.read_text()), args.expect)
    args.out.write_text(json.dumps(v, ensure_ascii=False, indent=1))
    for k, x in v["gates"].items():
        ci = f" [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}]" if "ci" in x else ""
        print(f"{k}: {x['value']:+.3f}{ci}" + (f" 配对 {x['paired'][0]} 比 {x['paired'][1]}" if "paired" in x else "")
              + f" 门 {x['threshold']} → {'过' if x['pass'] else '不过'}")
    for k, x in v["report"].items():
        if isinstance(x, dict) and "ci" in x:
            print(f"[只报告] {k}: {x['value']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}] 配对 {x['paired'][0]} 比 {x['paired'][1]}，"
                  f"撞上 {x['collision_delta']:+.3f}，超时 {x['timeout_delta']:+.3f}")
        else:
            print(f"[只报告] {k}: {x}")
    print("成功率", {a: round(x, 3) for a, x in v["success"].items()})
    print("复现（种子 0 抄写的 full 循环）", v["repro_t11d2_full_first20"])
    print("→", "五条都过" if v["pass"] else "有门不过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
