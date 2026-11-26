"""阶段 C1-a 诊断（探索，只推理，不算通过）：12 个盘时 5 米内召回掉在哪。

与 c1_det.py 同一批画面、同一检测器与解码。每个 5 米内、可见像素 ≥ MIN_VIS 的真盘，按和画面里别的盘有没有重叠分三类：
  isolated   方位上不和任何别的盘重叠；
  in_front   只和更远的盘重叠（它挡住别人，连通块可能连在一起）；
  occluded   有更近的盘和它重叠（它被挡了一部分）。
重叠：两盘方位差 < 两盘角半径之和（角半径 asin(0.3 / 距离)），只算视野内、距离 ≤ 7.5 的盘。
另按可见像素数分档。每类报召回与占比；配对同 t11c1b_diag.score（匈牙利，≤ t11c1.MATCH）。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/C1/c1a_diag.py --out reports/V9-DIRECTION-CHECK/C1/c1a-diag
"""
from __future__ import annotations

import argparse
import fcntl
import json
import math
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "T5"))

import numpy as np  # noqa: E402

import c1_det as C  # noqa: E402
import t5  # noqa: E402
import t11c1  # noqa: E402
import t11c1b  # noqa: E402
import t11c1b_diag as D  # noqa: E402
import t11c1c  # noqa: E402
import t11g as TG  # noqa: E402
import t11g3 as TG3  # noqa: E402
from ainerzero.v9.experiments.s4.assign import hungarian  # noqa: E402

R = 0.3
PIX_BINS = ((20, 60), (60, 200), (200, 10 ** 9))


def classify(ego, dist, j):
    b = np.arctan2(ego[:, 1], ego[:, 0])
    w = np.arcsin(np.clip(R / np.maximum(dist, R), 0, 1))
    front = behind = False
    for i in range(len(dist)):
        if i == j or dist[i] > 7.5 or abs(b[i]) > math.radians(45) + w[i]:
            continue
        if abs((b[i] - b[j] + math.pi) % (2 * math.pi) - math.pi) < w[i] + w[j]:
            if dist[i] < dist[j]:
                front = True
            else:
                behind = True
    return "occluded" if front else ("in_front" if behind else "isolated")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    fh = open(t5.LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("m0-worker.lock 忙，退出", flush=True)
        return 75
    out = args.out if args.out.is_absolute() else t5.ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    g_runs = json.loads((C.T5 / TG3.G_DIR / "results.json").read_text())["runs"]
    rows = []                                             # (盘数, 种子, 外观, 类别, 像素档, 配上)
    for n in C.DISKS:
        fr, _, _, ag, ps, vs = TG.build_g(C.TEST_NS, t5.N_EVAL, t5.EVAL_STRIDE, 3, list(C.KINDS), 8, n_disks=n)
        for seed in (0, 1, 2):
            ck = C.T5 / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"
            gck = C.T5 / TG3.G_DIR / "ckpt" / f"detg-s{seed}.safetensors"
            grow = next(r for r in g_runs if r["seed"] == seed)
            base = t11c1b.make_net(seed); base.load_weights(str(ck))
            gnet = TG.load_gnet(seed, ck, gck)
            for kind in C.KINDS:
                ob, og = t11c1c.infer(base, fr[kind]), t11c1c.infer(gnet, fr[kind])
                for k in range(len(ob)):
                    dets = [d for d, _ in TG.apply_calib(TG3.raw_Gc(ob[k], og[k]), grow["calibration"]["G"]) if math.hypot(*d) <= 7.5]
                    ego, dist = D.ego_of(ag[k], ps[k])
                    true_idx = [j for j in range(vs.shape[1]) if vs[k, j] >= t11c1.MIN_VIS and dist[j] <= 7]
                    matched = set()
                    if dets and true_idx:
                        cost = np.array([[math.hypot(d[0] - ego[j, 0], d[1] - ego[j, 1]) for j in true_idx] for d in dets])
                        for r, c in hungarian(cost):
                            if cost[r, c] <= t11c1.MATCH:
                                matched.add(true_idx[c])
                    for j in true_idx:
                        if dist[j] < 5:
                            pb = next(q for q, (lo, hi) in enumerate(PIX_BINS) if lo <= vs[k, j] < hi)
                            rows.append((n, seed, kind, classify(ego, dist, j), pb, j in matched))
    rep = {}
    for n in C.DISKS:
        for kind in C.KINDS:
            sel = [r for r in rows if r[0] == n and r[2] == kind]
            tot = len(sel)
            e = {"n_true": tot, "recall": sum(r[5] for r in sel) / tot, "by_class": {}, "by_pix": {}}
            for cls in ("isolated", "in_front", "occluded"):
                s = [r for r in sel if r[3] == cls]
                e["by_class"][cls] = {"share": len(s) / tot, "recall": (sum(r[5] for r in s) / len(s)) if s else None}
            for q, (lo, hi) in enumerate(PIX_BINS):
                s = [r for r in sel if r[4] == q]
                e["by_pix"][f"{lo}-{hi if hi < 10 ** 9 else 'inf'}"] = {"share": len(s) / tot, "recall": (sum(r[5] for r in s) / len(s)) if s else None}
            rep[f"{n} {kind}"] = e
            print(f"[{n:2d} 盘 {kind:9s}] 真盘 {tot}，召回 {e['recall']:.3f} | "
                  + "，".join(f"{c} 占 {x['share']:.2f} 召回 {x['recall']:.3f}" for c, x in e["by_class"].items() if x["recall"] is not None)
                  + " | 像素 " + "，".join(f"{b} 占 {x['share']:.2f} 召回 {x['recall']:.3f}" for b, x in e["by_pix"].items() if x["recall"] is not None),
                  flush=True)
    # 按 6 个盘的分类召回、12 个盘的构成，算「只换构成」时 12 个盘的召回
    for kind in C.KINDS:
        a, b = rep[f"6 {kind}"]["by_class"], rep[f"12 {kind}"]["by_class"]
        mix = sum(b[c]["share"] * (a[c]["recall"] or 0.0) for c in b)
        rep[f"composition_only {kind}"] = mix
        print(f"[{kind}] 只换构成（6 个盘各类召回 × 12 个盘的构成）：{mix:.3f}；实际 12 个盘 {rep[f'12 {kind}']['recall']:.3f}；6 个盘 {rep[f'6 {kind}']['recall']:.3f}")
    (out / "diag.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
