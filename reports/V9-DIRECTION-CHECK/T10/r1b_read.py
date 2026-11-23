"""修复 R1-b（方向验证板「修复 R1-b 细化」）的读数：两两组合臂与 R1 的单换臂、full_gc、struct90m 在同一批
`dirchk-r1-eval` 回合上逐回合配对。区间按回合整簇重抽样（三个种子的同一回合一起抽），4000 次，随机种子 0。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/r1b_read.py --r1 reports/V9-DIRECTION-CHECK/T10/r1-gap/results.json \
        --r1b reports/V9-DIRECTION-CHECK/T10/r1b-pairs/results.json --out reports/V9-DIRECTION-CHECK/T10/r1b-pairs/reading.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

N_BOOT, BOOT_SEED = 4000, 0
SINGLE = {"tp": "full_gc_tp", "det": "full_detstruct", "ms": "full_gc_ms", "km": "full_gc_km"}
PAIRS = {("tp", "ms"): "full_gc_tp_ms", ("tp", "km"): "full_gc_tp_km", ("ms", "km"): "full_gc_ms_km",
         ("det", "tp"): "full_detstruct_tp", ("det", "ms"): "full_detstruct_ms", ("det", "km"): "full_detstruct_km"}


def load(path, arms):
    runs = {r["seed"]: r for r in json.loads(Path(path).read_text())["runs"]}
    return runs, {a: np.array([[o == "success" for o in runs[s][a]["outcomes"]] for s in sorted(runs)], float)
                  for a in arms if a in next(iter(runs.values()))}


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
    ap.add_argument("--r1b", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    r1, m1 = load(args.r1, ["struct90m", "full_gc", *SINGLE.values()])
    r2, m2 = load(args.r1b, list(PAIRS.values()))
    if sorted(r1) != sorted(r2):
        raise RuntimeError("R1 与 R1-b 的种子不同")
    m = m1 | m2
    n = m["full_gc"].shape[1]
    if any(x.shape != m["full_gc"].shape for x in m.values()):
        raise RuntimeError("回合数不一致")
    s = {a: float(x.mean()) for a, x in m.items()}
    gap = s["struct90m"] - s["full_gc"]
    half = 0.5 * gap
    sh = {k: s[a] - s["full_gc"] for k, a in SINGLE.items()}
    out = {"gap": gap, "half": half, "success": s, "pairs": {}}
    for (x, y), a in PAIRS.items():
        v = s[a] - s["full_gc"]
        ci = boot(lambda q, a=a: q[a].mean() - q["full_gc"].mean(), m, n)
        ia = SINGLE[x]; ib = SINGLE[y]
        inter = v - sh[x] - sh[y]
        ici = boot(lambda q, a=a, ia=ia, ib=ib: (q[a].mean() - q["full_gc"].mean()) - (q[ia].mean() - q["full_gc"].mean())
                   - (q[ib].mean() - q["full_gc"].mean()), m, n)
        w = int(((m[a] == 1) & (m["full_gc"] == 0)).sum()); l = int(((m[a] == 0) & (m["full_gc"] == 1)).sum())
        out["pairs"][f"{x}+{y}"] = {"arm": a, "value": v, "ci": ci, "paired": [w, l], "interaction": inter, "interaction_ci": ici,
                                    "bottleneck": bool(v >= half and ci[0] > 0)}
    frame = bool(s["full_gc_tp_km"] >= s["full_gc_tp"] - 0.01 and s["full_gc_km"] < s["full_gc"])
    out["frame_mismatch"] = frame
    bn = [k for k, x in out["pairs"].items() if x["bottleneck"]]
    out["reading"] = ("瓶颈组合：" + "、".join(bn) + "，下一步修这两项") if bn else \
        "没有组合到总差距的一半：差距不在两项以内，修复循环在这一档上找不到可修的瓶颈，报告用户再定"
    print(f"R1 总差距 {gap:+.3f}，一半 {half:.3f}；单换：" + "，".join(f"{k} {v:+.3f}" for k, v in sh.items()))
    for k, x in out["pairs"].items():
        print(f"  {k}（{x['arm']}）：{s[x['arm']]:.3f}，对 full_gc {x['value']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}]，"
              f"配对 {x['paired'][0]} 比 {x['paired'][1]}；交互 {x['interaction']:+.3f} [{x['interaction_ci'][0]:+.3f}, "
              f"{x['interaction_ci'][1]:+.3f}]" + ("　← 瓶颈" if x["bottleneck"] else ""))
    print(f"参考系检验：full_gc_tp_km {s['full_gc_tp_km']:.3f}、full_gc_tp {s['full_gc_tp']:.3f}、full_gc_km {s['full_gc_km']:.3f}、"
          f"full_gc {s['full_gc']:.3f} → {'参考系不一致成立' if frame else '不成立'}")
    print("读法 →", out["reading"])
    if args.out:
        args.out.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
