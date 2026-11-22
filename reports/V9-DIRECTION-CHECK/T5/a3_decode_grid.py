"""放大计划 A3-b（方向验证板，探索，不算证据）：柱子检测的解码参数，在校准集上比较。只推理。

柱子网络不变（A3 的权重）。变的只有解码：存在阈值 THR、聚类半径 R、最小簇大小 MIN，以及全都太小时
要不要保底留一簇（keep / drop）。在校准集 `dirchk-t11c1c-cal`（DEFAULT、augv0）上，按 A3 的离线口径报
精度、5 米内召回、柱心误差中位与 p90、半径误差。挑出的一组要在新留出集上确认（见 BOARD.md 的 A3-b 细化）。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/a3_decode_grid.py --out reports/V9-DIRECTION-CHECK/T5/a3-decode-grid
"""
from __future__ import annotations

import argparse
import fcntl
import itertools
import json
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import numpy as np  # noqa: E402

import t5  # noqa: E402
import t11c1c  # noqa: E402
import a3_pillar as A3  # noqa: E402

GRID = {"thr": (0.5, 0.7), "r": (0.5, 1.0), "min": (2, 3), "fallback": ("keep", "drop")}


def set_decode(thr, r, mn, fallback):
    A3.PIL_THR, A3.PCL_R, A3.PCL_MIN = thr, r, mn
    A3.FALLBACK = fallback


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--pdir", default="a3-pillar")
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--n", type=int, default=t5.N_EVAL)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    fh = open(t5.LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("m0-worker.lock 忙，退出", flush=True)
        return 75
    out = args.out if args.out.is_absolute() else t5.ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    logf = open(out / "log.txt", "w")

    def log(msg):
        print(msg, flush=True)
        logf.write(msg + "\n")
        logf.flush()

    t0 = time.time()
    fr, _, _, _, ag, _, _, pil, pvis = A3.build_p(t11c1c.CAL_NS, args.n, t5.EVAL_STRIDE, 3, list(t11c1c.CAL_KINDS), args.workers)
    log(f"[data] {t11c1c.CAL_NS}：{len(ag)} 个样本；{time.time() - t0:.0f}s")
    p_runs = json.loads((HERE / args.pdir / "results.json").read_text())["runs"]
    outs = {}
    for seed in (int(s) for s in args.seeds.split(",")):
        prow = next(r for r in p_runs if r["seed"] == seed)
        net = A3.load_pilnet(seed, HERE / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors",
                             HERE / prow["gdir"] / "ckpt" / f"detg-s{seed}.safetensors", HERE / args.pdir / "ckpt" / f"detp-s{seed}.safetensors")
        outs[seed] = {k: t11c1c.infer(net, fr[k]) for k in t11c1c.CAL_KINDS}
    rows = []
    for thr, r, mn, fb in itertools.product(*GRID.values()):
        set_decode(thr, r, mn, fb)
        ev = {k: [A3.evaluate_p(outs[s][k], ag, pil, pvis) for s in outs] for k in t11c1c.CAL_KINDS}
        m = {k: {key: float(np.mean([e[key] for e in ev[k]])) for key in ("precision", "recall5", "center_median5", "center_p90_5", "radius_median5")}
             for k in ev}
        ok = all(x["recall5"] >= 0.9 and x["precision"] >= 0.9 and x["center_median5"] <= 0.12 and x["center_p90_5"] <= 0.35
                 and x["radius_median5"] <= 0.10 for x in m.values())
        rows.append({"thr": thr, "r": r, "min": mn, "fallback": fb, "metrics": m, "meets_a3": ok})
        log(f"[thr {thr} r {r} min {mn} {fb:4s}] " + "；".join(
            f"{k} 精度 {x['precision']:.3f} 召回 {x['recall5']:.3f} 柱心 {x['center_median5']:.3f}/{x['center_p90_5']:.3f} 半径 {x['radius_median5']:.3f}"
            for k, x in m.items()) + f" → {'满足' if ok else '不满足'}")
    (out / "results.json").write_text(json.dumps({"grid": rows, "args": vars(args) | {"out": str(args.out)}}, ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
