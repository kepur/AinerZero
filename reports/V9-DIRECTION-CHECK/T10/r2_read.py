"""修复 R2 诊断（方向验证板「修复 R2 细化」）的读数：选到达容差的 k，并定位姿连同容差的份额、平手项的作用。
新臂在 `dirchk-r1-eval` 上与 R1（full_gc、full_gc_tp、struct90m）和 R1-c（E0、E1）逐回合配对。
区间按回合整簇重抽样（三个种子的同一回合一起抽），4000 次，随机种子 0。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/r2_read.py --r1 reports/V9-DIRECTION-CHECK/T10/r1-gap/results.json \
        --r1c reports/V9-DIRECTION-CHECK/T10/r1c-rest/results.json --r2 reports/V9-DIRECTION-CHECK/T10/r2-diag/results.json \
        --out reports/V9-DIRECTION-CHECK/T10/r2-diag/reading.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

N_BOOT, BOOT_SEED = 4000, 0
A5 = "full_detstruct_tp_ms_km_r7"
E0, E1 = A5 + "_pl_nn_eq", A5 + "_nn_eq"
T40 = A5 + "_r40t_nn_eq"
KS = {"at20": "full_gc_at20", "at30": "full_gc_at30"}
TP40 = "full_gc_tp_r40t"


def load(path, arms):
    runs = {r["seed"]: r for r in json.loads(Path(path).read_text())["runs"]}
    return runs, {a: np.array([[o == "success" for o in runs[s][a]["outcomes"]] for s in sorted(runs)], float) for a in arms}


def boot(f, m, n):
    rng = np.random.default_rng(BOOT_SEED)
    v = []
    for _ in range(N_BOOT):
        i = rng.integers(0, n, n)
        v.append(f({k: x[:, i] for k, x in m.items()}))
    lo, hi = np.percentile(v, [2.5, 97.5])
    return float(lo), float(hi)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--r1", type=Path, required=True)
    ap.add_argument("--r1c", type=Path, required=True)
    ap.add_argument("--r2", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    r1, m1 = load(args.r1, ["struct90m", "full_gc", "full_gc_tp"])
    rc, mc = load(args.r1c, [E0, E1])
    r2, m2 = load(args.r2, [*KS.values(), TP40, T40])
    if not (sorted(r1) == sorted(rc) == sorted(r2)):
        raise RuntimeError("种子不同")
    m = m1 | mc | m2
    n = m["full_gc"].shape[1]
    if any(x.shape != m["full_gc"].shape for x in m.values()):
        raise RuntimeError("回合数不一致")
    s = {a: float(x.mean()) for a, x in m.items()}
    src = {**{a: r1 for a in m1}, **{a: rc for a in mc}, **{a: r2 for a in m2}}
    fail = {a: {k: float(np.mean([src[a][q][a][k] for q in sorted(src[a])])) for k in ("collision", "timeout")} for a in m}
    gap = s["struct90m"] - s["full_gc"]

    def diff(a, b):
        w = int(((m[a] == 1) & (m[b] == 0)).sum()); l_ = int(((m[a] == 0) & (m[b] == 1)).sum())
        return {"a": a, "b": b, "value": s[a] - s[b], "ci": boot(lambda q: q[a].mean() - q[b].mean(), m, n), "paired": [w, l_],
                "timeout_delta": fail[a]["timeout"] - fail[b]["timeout"]}

    out = {"success": s, "fail": fail, "gap": gap, "half": 0.5 * gap, "k": {k: diff(a, "full_gc") for k, a in KS.items()}}
    best = max(KS, key=lambda k: (round(s[KS[k]], 9), int(k[2:])))   # 持平取 k 大的
    out["k_star"] = best
    out["go_confirm"] = bool(out["k"][best]["value"] > 0)
    out["tol_on_main"] = diff(TP40, "full_gc_tp")
    out["pose_total"] = diff(TP40, "full_gc")
    out["pose_total"]["bottleneck"] = bool(out["pose_total"]["value"] >= 0.5 * gap and out["pose_total"]["ci"][0] > 0)
    out["tie_at_04"] = diff(T40, E0)
    out["tol_with_tie"] = diff(T40, E1)
    cal = {a: next(iter(r2.values()))[a].get("pose_cal") for a in m2}
    out["pose_cal_seed0"] = cal
    rd = [f"k* = {best[2]}.{best[3]}（{KS[best]}）" + ("，点估计 > 0，进确认段" if out["go_confirm"] else
                                                     "，点估计 ≤ 0：估计位姿下放宽容差拿不回，下一步改修终点附近的位姿精度")]
    rd.append("位姿连同容差是瓶颈" if out["pose_total"]["bottleneck"] else "位姿连同容差不到总差距的一半")
    out["reading"] = "；".join(rd)
    fmt = lambda x: f"{x['value']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}]，配对 {x['paired'][0]} 比 {x['paired'][1]}，超时 {x['timeout_delta']:+.3f}"  # noqa: E731
    print(f"R1 总差距 {gap:+.3f}，一半 {0.5 * gap:.3f}")
    for k, x in out["k"].items():
        print(f"  {KS[k]} − full_gc：{fmt(x)}")
    print(f"  容差（主系统底，真值位姿）{TP40} − full_gc_tp：{fmt(out['tol_on_main'])}")
    print(f"  位姿连同容差 {TP40} − full_gc：{fmt(out['pose_total'])}" + ("　← 瓶颈" if out["pose_total"]["bottleneck"] else ""))
    print(f"  平手项（0.4 下）{T40} − E0：{fmt(out['tie_at_04'])}")
    print(f"  容差（有平手项）{T40} − E1：{fmt(out['tol_with_tie'])}")
    for a in m:
        print(f"  {a}：成功 {s[a]:.3f} 撞上 {fail[a]['collision']:.3f} 超时 {fail[a]['timeout']:.3f}")
    print("读法 →", out["reading"])
    if args.out:
        args.out.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
