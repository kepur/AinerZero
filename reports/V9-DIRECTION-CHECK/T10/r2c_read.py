"""修复 R2 确认段（方向验证板「修复 R2 细化」）的读数：新回合 `dirchk-r2-eval` 上 full_gc_at30 对 full_gc。
成立：回合整簇区间下界 > 0，且超时比 full_gc 多不超过 0.01。区间按回合整簇重抽样（三个种子的同一回合一起抽），4000 次，随机种子 0。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/r2c_read.py --results reports/V9-DIRECTION-CHECK/T10/r2-confirm/results.json \
        --out reports/V9-DIRECTION-CHECK/T10/r2-confirm/reading.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

N_BOOT, BOOT_SEED = 4000, 0
MAIN, BASE, REF = "full_gc_at30", "full_gc", "struct90m"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    d = json.loads(args.results.read_text())
    if d["args"]["episodes_from"] != "r2":
        raise RuntimeError("不是确认段的回合")
    runs = d["runs"]
    m = {a: np.array([[o == "success" for o in r[a]["outcomes"]] for r in runs], float) for a in (MAIN, BASE, REF)}
    n = m[BASE].shape[1]
    s = {a: float(x.mean()) for a, x in m.items()}
    fail = {a: {k: float(np.mean([r[a][k] for r in runs])) for k in ("collision", "timeout")} for a in m}
    rng = np.random.default_rng(BOOT_SEED)
    v = []
    for _ in range(N_BOOT):
        i = rng.integers(0, n, n)
        v.append(m[MAIN][:, i].mean() - m[BASE][:, i].mean())
    lo, hi = (float(x) for x in np.percentile(v, [2.5, 97.5]))
    w = int(((m[MAIN] == 1) & (m[BASE] == 0)).sum()); l_ = int(((m[MAIN] == 0) & (m[BASE] == 1)).sum())
    dt = fail[MAIN]["timeout"] - fail[BASE]["timeout"]
    ok = bool(lo > 0 and dt <= 0.01)
    out = {"n_seeds": len(runs), "n_episodes": n, "success": s, "fail": fail, "diff": s[MAIN] - s[BASE], "ci": [lo, hi],
           "paired": [w, l_], "timeout_delta": dt, "per_seed": {a: [float(x) for x in m[a].mean(1)] for a in m},
           "ratio_struct": {a: s[a] / s[REF] for a in (MAIN, BASE)},
           "pose_cal": {a: [r[a].get("pose_cal") for r in runs] for a in (MAIN, BASE)}, "pass": ok,
           "reading": "成立" if ok else ("不成立：区间下界 ≤ 0" if lo <= 0 else "不成立：超时多了超过 0.01")}
    print(f"成功率：{MAIN} {s[MAIN]:.3f}，{BASE} {s[BASE]:.3f}，{REF} {s[REF]:.3f}")
    print(f"{MAIN} − {BASE} = {out['diff']:+.3f} [{lo:+.3f}, {hi:+.3f}]，配对 {w} 比 {l_}，超时 {dt:+.3f}")
    print("各种子：" + "；".join(f"{a} " + " / ".join(f"{x:.3f}" for x in out["per_seed"][a]) for a in m))
    print(f"对 {REF} 的比：{MAIN} {out['ratio_struct'][MAIN]:.3f}，{BASE} {out['ratio_struct'][BASE]:.3f}")
    for a, x in fail.items():
        print(f"  {a}：撞上 {x['collision']:.3f} 超时 {x['timeout']:.3f}")
    print("判定 →", out["reading"])
    if args.out:
        args.out.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
