"""放大计划 A3 诊断（方向验证板，探索，不算证据）：柱子检测多出来的检测是什么。只推理。

在校准集 `dirchk-t11c1c-cal`（DEFAULT、augv0）上，用 A3 的柱子网络，把配不上的检测（7.5 米内）分类：
  - dup：离一根已配对的真柱子 ≤ 1.0，即同一根柱子拆成两个；
  - ineligible：离一根不计入的真柱子 ≤ 1.0（画面里不到 20 个像素，或柱心在 7 米外）；
  - misloc：离某根真柱子 1.0–2.5；
  - disc：离某个盘的中心 ≤ 0.8；
  - other：其余（墙等）。
另报每类的簇大小和检测距离。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/a3_fp.py --out reports/V9-DIRECTION-CHECK/T5/a3-fp
"""
from __future__ import annotations

import argparse
import fcntl
import json
import math
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import numpy as np  # noqa: E402

import t5  # noqa: E402
import t11c1  # noqa: E402
import t11c1b_diag as D  # noqa: E402
import t11c1c  # noqa: E402
import a3_pillar as A3  # noqa: E402
from ainerzero.v9.experiments.s4.assign import hungarian  # noqa: E402

CATS = ("dup", "ineligible", "misloc", "disc", "other")


def classify(o_all, agent, pos, pil, pvis):
    rows = []
    for k in range(len(o_all)):
        dets = [d for d in A3.raw_P(o_all[k]) if math.hypot(*d[0]) <= 7.5]
        ego, dist = D.ego_of(agent[k], pil[k][:, :2])
        degos, _ = D.ego_of(agent[k], pos[k])
        elig = [j for j in range(len(pil[k])) if pvis[k, j] >= t11c1.MIN_VIS and dist[j] <= 7]
        det_of = {}
        if dets and elig:
            cost = np.array([[math.hypot(d[0][0] - ego[j, 0], d[0][1] - ego[j, 1]) for j in elig] for d in dets])
            for r, c in hungarian(cost):
                if cost[r, c] <= t11c1.MATCH:
                    det_of[r] = elig[c]
        for i, (c, rad, n) in enumerate(dets):
            if i in det_of:
                continue
            dd = {j: math.hypot(c[0] - ego[j, 0], c[1] - ego[j, 1]) for j in range(len(pil[k]))}
            jn = min(dd, key=dd.get)
            if dd[jn] <= t11c1.MATCH:
                cat = "dup" if jn in det_of.values() else "ineligible"
            elif dd[jn] <= 2.5:
                cat = "misloc"
            elif min(math.hypot(c[0] - degos[j, 0], c[1] - degos[j, 1]) for j in range(len(pos[k]))) <= 0.8:
                cat = "disc"
            else:
                cat = "other"
            rows.append({"cat": cat, "n": int(n), "range": float(math.hypot(*c)),
                         "nearest_pvis": int(pvis[k, jn]), "nearest_dist": float(dist[jn])})
    return rows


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
    fr, _, _, _, ag, ps, _, pil, pvis = A3.build_p(t11c1c.CAL_NS, args.n, t5.EVAL_STRIDE, 3, list(t11c1c.CAL_KINDS), args.workers)
    log(f"[data] {t11c1c.CAL_NS}：{len(ag)} 个样本；{time.time() - t0:.0f}s")
    p_runs = json.loads((HERE / args.pdir / "results.json").read_text())["runs"]
    res = []
    for seed in (int(s) for s in args.seeds.split(",")):
        prow = next(r for r in p_runs if r["seed"] == seed)
        net = A3.load_pilnet(seed, HERE / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors",
                             HERE / prow["gdir"] / "ckpt" / f"detg-s{seed}.safetensors", HERE / args.pdir / "ckpt" / f"detp-s{seed}.safetensors")
        row = {"seed": seed}
        for kind in t11c1c.CAL_KINDS:
            o = t11c1c.infer(net, fr[kind])
            ev = A3.evaluate_p(o, ag, pil, pvis)
            rows = classify(o, ag, ps, pil, pvis)
            cnt = {c: sum(1 for x in rows if x["cat"] == c) for c in CATS}
            row[kind] = {"eval": ev, "fp_counts": cnt, "fp_rows": rows}
            def desc(c):
                xs = [x for x in rows if x["cat"] == c]
                if not xs:
                    return f"{c} 0"
                return (f"{c} {len(xs)}（簇中位 {np.median([x['n'] for x in xs]):.0f} 个 patch、距离中位 {np.median([x['range'] for x in xs]):.1f} 米"
                        + (f"、该柱像素中位 {np.median([x['nearest_pvis'] for x in xs]):.0f}、柱心距离中位 {np.median([x['nearest_dist'] for x in xs]):.1f}" if c == "ineligible" else "") + "）")
            log(f"[s{seed} {kind}] 精度 {ev['precision']:.3f}（{ev['n_det']} 个检测）召回 {ev['recall5']:.3f} | 配不上的：" + "；".join(desc(c) for c in CATS))
        res.append(row)
        (out / "results.json").write_text(json.dumps({"runs": res, "args": vars(args) | {"out": str(args.out)}}, ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
