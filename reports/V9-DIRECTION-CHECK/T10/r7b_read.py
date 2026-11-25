"""修复 R7-b（方向验证板「修复 R7-b 细化」）的读数：主动去看加转速上限（_lk180_w{w}，脖子每步最多转 w 度）对 full_gc_bc_at30。

冒烟（--mode smoke，T11d-2 的回合）：每档都要满足（同 R7 冒烟）
  步数：在 bc、这一档、_gp、struct90m 都成功的回合上，bc − 这一档的区间下界 > 0（按（种子, 回合）重抽样）；
  撞上比 bc 多不超过 0.02；成功率比 bc 低不超过 0.01（点估计）。
  核对：每个种子的 bc 与 _lk180 都与 R7 冒烟 `T10/r7-smoke/` 逐回合相同（结局与步数），否则作废。
  过了的档里取 w 最小的（转得最慢的）。
  只报告：各档 − _lk180（保留了多少）；转头的步占比；相机没转到想看的朝向的步占比。
确认（--mode confirm，新回合 `dirchk-r5-eval`）：成功率 选出的档 − bc 的回合整簇区间下界 > 0，超时、撞上都比 bc 多不超过 0.01
  （三个种子的同一回合一起抽）。
  只报告：选出的档 − _lk180、保留份额、_lk180 − bc、struct90m 加同一档 − struct90m、离 struct90m 多少、四个臂都成功的回合上的步数。
重抽样都是 4000 次，随机种子 0。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/r7b_read.py --mode smoke --results reports/V9-DIRECTION-CHECK/T10/r7b-smoke/results.json \
        --ref reports/V9-DIRECTION-CHECK/T10/r7-smoke/results.json --out reports/V9-DIRECTION-CHECK/T10/r7b-smoke/reading.json
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/r7b_read.py --mode confirm --arm full_gc_bc_at30_lk180_w30 \
        --results reports/V9-DIRECTION-CHECK/T10/r7b-confirm/results.json --out reports/V9-DIRECTION-CHECK/T10/r7b-confirm/reading.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

N_BOOT, BOOT_SEED = 4000, 0
BC, LK, GP, ST = "full_gc_bc_at30", "full_gc_bc_at30_lk180", "full_gc_bc_at30_gp", "struct90m"
W_ARMS = ("full_gc_bc_at30_lk180_w15", "full_gc_bc_at30_lk180_w30", "full_gc_bc_at30_lk180_w45", "full_gc_bc_at30_lk180_w90")
SMOKE_COLL, SMOKE_SUCC, CONF_TO, CONF_COLL = 0.02, 0.01, 0.01, 0.01


def st_w(X):
    return ST + X[len(BC):]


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
    ap.add_argument("--arm", default=None, help="确认：冒烟选出的档，如 full_gc_bc_at30_lk180_w30")
    ap.add_argument("--results", type=Path, required=True)
    ap.add_argument("--ref", type=Path, default=None, help="冒烟：R7 冒烟 r7-smoke 的 results.json，核对 bc 与 _lk180")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    d = json.loads(args.results.read_text())
    want = "t11d2" if args.mode == "smoke" else "r5"
    if d["args"]["episodes_from"] != want:
        raise RuntimeError(f"{args.mode} 要用 {want} 的回合")
    runs = sorted(d["runs"], key=lambda r: r["seed"])
    if args.mode == "smoke":
        cand = W_ARMS
        arms = (BC, LK) + cand + (GP, ST)
    else:
        if args.arm not in W_ARMS:
            raise RuntimeError("确认要给冒烟选出的档")
        cand = (args.arm,)
        arms = (BC, LK) + cand + (ST, st_w(args.arm))
    for a in arms:
        if any(a not in r for r in runs):
            raise RuntimeError(f"缺臂 {a}")
    out = {"mode": args.mode, "n_seeds": len(runs), "n_episodes": len(runs[0][BC]["outcomes"])}
    ok = True
    if args.mode == "smoke":
        if args.ref is None:
            raise RuntimeError("冒烟要给 --ref")
        ref = {r["seed"]: r for r in json.loads(args.ref.read_text())["runs"]}
        chk = {}
        for r in runs:
            for a in (BC, LK):
                x = ref[r["seed"]][a]
                chk[f"{r['seed']}/{a}"] = int(sum(p != q or u != v for p, q, u, v in zip(r[a]["outcomes"], x["outcomes"], r[a]["steps"], x["steps"])))
        out["check"] = chk
        ok = bool(chk) and len(runs) == len(ref) and all(v == 0 for v in chk.values())
    out["check_ok"] = bool(ok)
    m = {a: np.array([[o == "success" for o in r[a]["outcomes"]] for r in runs], float) for a in arms}
    rate = {a: {k: float(np.mean([r[a][k] for r in runs])) for k in ("success", "collision", "timeout")} for a in arms}
    out["outcomes"] = rate
    out["look_frac"] = {a: float(np.mean([r[a].get("look_frac", float("nan")) for r in runs])) for a in arms}
    out["lag_frac"] = {a: float(np.mean([r[a].get("lag_frac", float("nan")) for r in runs])) for a in arms}

    def sdiff(a, b):
        x = m[a] - m[b]
        w = int(((m[a] == 1) & (m[b] == 0)).sum()); l_ = int(((m[a] == 0) & (m[b] == 1)).sum())
        ci = boot_units(x.ravel()) if args.mode == "smoke" else boot_cluster(x)
        return {"a": a, "b": b, "value": float(x.mean()), "ci": ci, "paired": [w, l_],
                "collision_delta": rate[a]["collision"] - rate[b]["collision"], "timeout_delta": rate[a]["timeout"] - rate[b]["timeout"]}

    lk_bc = sdiff(LK, BC)
    out["lk_vs_bc"] = lk_bc
    per = {}
    for X in cand:
        use = (BC, X, GP, ST) if args.mode == "smoke" else (BC, X, LK, ST)
        st = {a: [] for a in use}
        for r in runs:                                       # 这几个臂都成功的回合
            for k in range(len(r[BC]["outcomes"])):
                if all(r[a]["outcomes"][k] == "success" for a in use):
                    for a in use:
                        st[a].append(r[a]["steps"][k])
        st = {a: np.array(x, float) for a, x in st.items()}
        gain = st[BC] - st[X]
        sv = sdiff(X, BC)
        v = {"n_common": int(len(gain)), "common_arms": list(use), "mean_steps": {a: float(x.mean()) for a, x in st.items()},
             "steps_gain": {"value": float(gain.mean()), "ci": boot_units(gain)},
             "success_vs_bc": sv, "vs_lk": sdiff(X, LK), "struct_vs_arm": sdiff(ST, X),
             "kept_share": (sv["value"] / lk_bc["value"]) if lk_bc["value"] > 0 else None}
        if args.mode == "smoke":
            ideal = st[BC] - st[GP]
            v["steps_ideal"] = {"value": float(ideal.mean()), "ci": boot_units(ideal)}
            v["pass"] = bool(v["steps_gain"]["ci"][0] > 0 and sv["collision_delta"] <= SMOKE_COLL and sv["value"] >= -SMOKE_SUCC)
        else:
            v["struct_w_vs_struct"] = sdiff(st_w(X), ST)
            v["struct_w_vs_arm"] = sdiff(st_w(X), X)
            v["pass"] = bool(sv["ci"][0] > 0 and sv["timeout_delta"] <= CONF_TO and sv["collision_delta"] <= CONF_COLL)
        per[X] = v
    out["arms"] = per
    passed = [X for X in cand if per[X]["pass"]]
    if args.mode == "smoke":
        chosen = passed[0] if passed else None               # W_ARMS 按 w 从小到大排
        out["chosen"] = chosen
        if not ok:
            reading = "核对没过：bc 或 _lk180 与 R7 冒烟不是逐回合相同；先找原因，这次读数作废"
        elif chosen:
            reading = f"冒烟选出 {chosen}：到新回合 `dirchk-r5-eval` 确认（臂 {BC}、{LK}、{chosen}、{ST}、{st_w(chosen)}）"
        else:
            reading = "四档冒烟都没过：报告用户再定"
    else:
        out["pass"] = bool(per[cand[0]]["pass"])
        reading = "成立：限转速的主动去看在新回合上仍拿回了" if out["pass"] else "不成立：报告用户再定"
    out["reading"] = reading
    if args.mode == "smoke":
        print("核对（bc、_lk180 对 R7 冒烟，结局或步数不同的回合数）：" + "，".join(f"{k} {v}" for k, v in out["check"].items()))
    for a, x in rate.items():
        print(f"  {a}：成功 {x['success']:.3f} 撞上 {x['collision']:.3f} 超时 {x['timeout']:.3f}；转头的步 {out['look_frac'][a]:.3f}；"
              f"没转到的步 {out['lag_frac'][a]:.3f}")
    print(f"_lk180 − bc：{lk_bc['value']:+.3f} [{lk_bc['ci'][0]:+.3f}, {lk_bc['ci'][1]:+.3f}]")
    for X, v in per.items():
        g, sv, vl = v["steps_gain"], v["success_vs_bc"], v["vs_lk"]
        line = (f"{X}：共同成功 {v['n_common']} 个，少走 {g['value']:+.2f} [{g['ci'][0]:+.2f}, {g['ci'][1]:+.2f}]"
                + (f"（理想 {v['steps_ideal']['value']:+.2f}）" if "steps_ideal" in v else "")
                + f"；成功率 {sv['value']:+.3f} [{sv['ci'][0]:+.3f}, {sv['ci'][1]:+.3f}]，配对 {sv['paired'][0]} 比 {sv['paired'][1]}，"
                f"撞上 {sv['collision_delta']:+.3f}，超时 {sv['timeout_delta']:+.3f}；对 _lk180 {vl['value']:+.3f} [{vl['ci'][0]:+.3f}, {vl['ci'][1]:+.3f}]"
                f"（保留 {v['kept_share'] if v['kept_share'] is None else round(v['kept_share'], 2)}）；离 struct90m {v['struct_vs_arm']['value']:+.3f}")
        if "struct_w_vs_struct" in v:
            sw = v["struct_w_vs_struct"]
            line += f"；struct90m 加同一档 {sw['value']:+.3f} [{sw['ci'][0]:+.3f}, {sw['ci'][1]:+.3f}]"
        print(line + f" → {'过' if v['pass'] else '不过'}")
    print("判定 →", reading)
    if args.out:
        args.out.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
