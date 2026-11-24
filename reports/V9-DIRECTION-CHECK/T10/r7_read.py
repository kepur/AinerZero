"""修复 R7（方向验证板「修复 R7 细化」）的读数：主动去看（_lk{L}，相机最多偏离走的方向 L 度）对 full_gc_bc_at30。

冒烟（--mode smoke，T11d-2 的回合）：每档都要满足
  步数：在 bc、这一档、_gp、struct90m 都成功的回合上，bc − 这一档的区间下界 > 0（按（种子, 回合）重抽样）；
  撞上比 bc 多不超过 0.02；成功率比 bc 低不超过 0.01（点估计）。
  种子 0 的 bc 与 R4 冒烟 `T10/r4-smoke-bc/` 逐回合相同，否则作废。
  过了的档里取成功率最高的；一样高取步数省得多的；再一样取 L 小的。
  只报告：每个臂转头的步占比（look_frac）；struct90m_lk{L} − struct90m。
确认（--mode confirm，新回合 `dirchk-r4-eval`）：成功率 选出的档 − bc 的回合整簇区间下界 > 0，超时、撞上都比 bc 多不超过 0.01
  （三个种子的同一回合一起抽）。
重抽样都是 4000 次，随机种子 0。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/r7_read.py --mode smoke --results reports/V9-DIRECTION-CHECK/T10/r7-smoke/results.json \
        --ref reports/V9-DIRECTION-CHECK/T10/r4-smoke-bc/results.json --out reports/V9-DIRECTION-CHECK/T10/r7-smoke/reading.json
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/r7_read.py --mode confirm --arm full_gc_bc_at30_lk90 \
        --results reports/V9-DIRECTION-CHECK/T10/r7-confirm/results.json --out reports/V9-DIRECTION-CHECK/T10/r7-confirm/reading.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

N_BOOT, BOOT_SEED = 4000, 0
BC, GP, ST = "full_gc_bc_at30", "full_gc_bc_at30_gp", "struct90m"
LK_ARMS = ("full_gc_bc_at30_lk45", "full_gc_bc_at30_lk90", "full_gc_bc_at30_lk180")


def st_lk(X):
    return ST + X[len(BC):]
SMOKE_COLL, SMOKE_SUCC, CONF_TO, CONF_COLL = 0.02, 0.01, 0.01, 0.01


def boot_units(x):
    """按（种子, 回合）重抽样的均值区间。"""
    rng = np.random.default_rng(BOOT_SEED)
    n = len(x)
    v = [x[rng.integers(0, n, n)].mean() for _ in range(N_BOOT)]
    lo, hi = np.percentile(v, [2.5, 97.5])
    return float(lo), float(hi)


def boot_cluster(d):
    """d [种子, 回合]：按回合整簇重抽样的均值区间。"""
    rng = np.random.default_rng(BOOT_SEED)
    n = d.shape[1]
    v = [d[:, rng.integers(0, n, n)].mean() for _ in range(N_BOOT)]
    lo, hi = np.percentile(v, [2.5, 97.5])
    return float(lo), float(hi)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("smoke", "confirm"), required=True)
    ap.add_argument("--arm", default=None, help="确认：冒烟选出的档，如 full_gc_bc_at30_lk90")
    ap.add_argument("--results", type=Path, required=True)
    ap.add_argument("--ref", type=Path, default=None, help="冒烟：R4 冒烟 r4-smoke-bc 的 results.json，核对种子 0 的 bc")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    d = json.loads(args.results.read_text())
    want = "t11d2" if args.mode == "smoke" else "r4"
    if d["args"]["episodes_from"] != want:
        raise RuntimeError(f"{args.mode} 要用 {want} 的回合")
    runs = sorted(d["runs"], key=lambda r: r["seed"])
    if args.mode == "smoke":
        cand = LK_ARMS
    else:
        if args.arm not in LK_ARMS:
            raise RuntimeError("确认要给冒烟选出的档")
        cand = (args.arm,)
    arms = (BC,) + cand + (GP, ST) + tuple(st_lk(X) for X in cand)
    for a in arms:
        if any(a not in r for r in runs):
            raise RuntimeError(f"缺臂 {a}")
    out = {"mode": args.mode, "n_seeds": len(runs), "n_episodes": len(runs[0][BC]["outcomes"])}
    ok = True
    if args.mode == "smoke":
        if args.ref is None:
            raise RuntimeError("冒烟要给 --ref")
        ref = {r["seed"]: r for r in json.loads(args.ref.read_text())["runs"]}
        bad = {s: sum(x != y for x, y in zip(next(r for r in runs if r["seed"] == s)[BC]["outcomes"], ref[s][BC]["outcomes"]))
               for s in ref if any(r["seed"] == s for r in runs)}
        out["check"] = {str(k): int(v) for k, v in bad.items()}
        ok = bool(bad) and all(v == 0 for v in bad.values())
    out["check_ok"] = bool(ok)
    m = {a: np.array([[o == "success" for o in r[a]["outcomes"]] for r in runs], float) for a in arms}
    rate = {a: {k: float(np.mean([r[a][k] for r in runs])) for k in ("success", "collision", "timeout")} for a in arms}
    out["outcomes"] = rate
    out["look_frac"] = {a: float(np.mean([r[a].get("look_frac", float("nan")) for r in runs])) for a in arms}

    def sdiff(a, b):
        x = m[a] - m[b]
        w = int(((m[a] == 1) & (m[b] == 0)).sum()); l_ = int(((m[a] == 0) & (m[b] == 1)).sum())
        ci = boot_units(x.ravel()) if args.mode == "smoke" else boot_cluster(x)
        return {"a": a, "b": b, "value": float(x.mean()), "ci": ci, "paired": [w, l_],
                "collision_delta": rate[a]["collision"] - rate[b]["collision"], "timeout_delta": rate[a]["timeout"] - rate[b]["timeout"]}

    per = {}
    for X in cand:
        use = (BC, X, GP, ST)
        st = {a: [] for a in use}
        for r in runs:                                       # bc、这一档、_gp、struct90m 都成功的回合
            for k in range(len(r[BC]["outcomes"])):
                if all(r[a]["outcomes"][k] == "success" for a in use):
                    for a in use:
                        st[a].append(r[a]["steps"][k])
        st = {a: np.array(x, float) for a, x in st.items()}
        gain, ideal = st[BC] - st[X], st[BC] - st[GP]
        sv = sdiff(X, BC)
        v = {"n_common": int(len(gain)), "mean_steps": {a: float(x.mean()) for a, x in st.items()},
             "steps_gain": {"value": float(gain.mean()), "ci": boot_units(gain)},
             "steps_ideal": {"value": float(ideal.mean()), "ci": boot_units(ideal)},
             "steps_share": float(gain.mean() / ideal.mean()) if ideal.mean() > 0 else None,
             "success_vs_bc": sv, "gp_vs_bc": sdiff(GP, BC), "struct_vs_arm": sdiff(ST, X),
             "struct_lk_vs_struct": sdiff(st_lk(X), ST)}
        if args.mode == "smoke":
            v["pass"] = bool(v["steps_gain"]["ci"][0] > 0 and sv["collision_delta"] <= SMOKE_COLL and sv["value"] >= -SMOKE_SUCC)
        else:
            v["pass"] = bool(sv["ci"][0] > 0 and sv["timeout_delta"] <= CONF_TO and sv["collision_delta"] <= CONF_COLL)
        v["gp_share_success"] = (sv["value"] / v["gp_vs_bc"]["value"]) if v["gp_vs_bc"]["value"] > 0 else None
        per[X] = v
    out["arms"] = per
    passed = [X for X in cand if per[X]["pass"]]
    if args.mode == "smoke":
        chosen = max(passed, key=lambda X: (per[X]["success_vs_bc"]["value"], per[X]["steps_gain"]["value"], -LK_ARMS.index(X)),
                     default=None)
        out["chosen"] = chosen
        if not ok:
            reading = "核对没过：种子 0 的 full_gc_bc_at30 与 R4 冒烟不是逐回合相同；先找原因，这次读数作废"
        elif chosen:
            reading = f"冒烟选出 {chosen}：到新回合 `dirchk-r4-eval` 确认（臂 {BC}、{chosen}、{GP}、{ST}、{st_lk(chosen)}）"
        else:
            reading = "三档冒烟都没过：报告用户再定"
    else:
        out["pass"] = bool(per[cand[0]]["pass"])
        reading = "成立：主动去看在新回合上拿回了" if out["pass"] else "不成立：报告用户再定"
    out["reading"] = reading
    if args.mode == "smoke":
        print("核对（种子 0 的 bc 对 R4 冒烟，不同的回合数）：" + "，".join(f"种子 {k} {v}" for k, v in out["check"].items()))
    for a, x in rate.items():
        print(f"  {a}：成功 {x['success']:.3f} 撞上 {x['collision']:.3f} 超时 {x['timeout']:.3f}；转头的步 {out['look_frac'][a]:.3f}")
    for X, v in per.items():
        g, i_, sv = v["steps_gain"], v["steps_ideal"], v["success_vs_bc"]
        print(f"{X}：共同成功 {v['n_common']} 个，少走 {g['value']:+.2f} [{g['ci'][0]:+.2f}, {g['ci'][1]:+.2f}]（理想 {i_['value']:+.2f}，份额 "
              f"{v['steps_share'] if v['steps_share'] is None else round(v['steps_share'], 2)}）；成功率 {sv['value']:+.3f} [{sv['ci'][0]:+.3f}, "
              f"{sv['ci'][1]:+.3f}]，配对 {sv['paired'][0]} 比 {sv['paired'][1]}，撞上 {sv['collision_delta']:+.3f}，超时 {sv['timeout_delta']:+.3f}"
              f"；离 struct90m {v['struct_vs_arm']['value']:+.3f}；struct90m 加同一档 {v['struct_lk_vs_struct']['value']:+.3f} "
              f"[{v['struct_lk_vs_struct']['ci'][0]:+.3f}, {v['struct_lk_vs_struct']['ci'][1]:+.3f}] → {'过' if v['pass'] else '不过'}")
    print("判定 →", reading)
    if args.out:
        args.out.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
