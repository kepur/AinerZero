"""T11c-1b 事后诊断（方向验证板，探索，不算证据）：精度为什么只有 0.43–0.63。

不训练，只读 T11c-1b 保存的三个检查点（T5/t11c1b/ckpt/detb-s*.safetensors），在原评测集
dirchk-t5-eval 上（DEFAULT、SHIFT_ALL）把每个误检归类，并比较几种只改解码的变体：
  - 误检分类：dup（同一个盘拆成多块，另一块已匹配上）、ineligible（附近确有盘，但可见像素 < 20 或距离 > 7，
    评测不计入）、misloc（最近的可见盘在 1.0–2.5 之间，定位偏）、pillar（落在柱子附近）、halluc（其余）；
  - 漏检分类（5 米内应计入的盘）：none（2.5 内没有检测）、misloc（有检测但 > 1.0）、merged（检测被别的盘占走）；
  - 解码变体：阈值、8 连通、滞后阈值（高阈值做种子、低阈值生长）、同列上下相邻的块合并。
诊断在旧评测集上挑解码，所以挑出来的变体必须到新留出集（T11c-1c）上按开跑前写好的判据再验。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/t11c1b_diag.py --out reports/V9-DIRECTION-CHECK/T5/t11c1b-diag
"""
from __future__ import annotations

import argparse
import fcntl
import json
import math
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np  # noqa: E402

import t5  # noqa: E402
import t11c1  # noqa: E402
import t11c1b  # noqa: E402

KINDS = ("DEFAULT", "SHIFT_ALL")
NEAR = 2.5


def components(mask, conn=4):
    nb = ((1, 0), (-1, 0), (0, 1), (0, -1))
    if conn == 8:
        nb = nb + ((1, 1), (1, -1), (-1, 1), (-1, -1))
    seen = np.zeros_like(mask, bool)
    comps = []
    for r0, c0 in zip(*np.nonzero(mask)):
        if seen[r0, c0]:
            continue
        stack, comp = [(r0, c0)], []
        seen[r0, c0] = True
        while stack:
            r, c = stack.pop()
            comp.append((r, c))
            for dr, dc in nb:
                a, b = r + dr, c + dc
                if 0 <= a < 14 and 0 <= b < 14 and mask[a, b] and not seen[a, b]:
                    seen[a, b] = True
                    stack.append((a, b))
        comps.append(comp)
    return comps


def merge_columns(comps):
    """同列（列范围重叠或相邻）且上下相邻（行间隔 ≤ 1 格）的块合并。"""
    comps = [list(c) for c in comps]
    changed = True
    while changed:
        changed = False
        for i in range(len(comps)):
            for j in range(i + 1, len(comps)):
                a, b = comps[i], comps[j]
                ca = (min(c for _, c in a), max(c for _, c in a)); cb = (min(c for _, c in b), max(c for _, c in b))
                ra = (min(r for r, _ in a), max(r for r, _ in a)); rb = (min(r for r, _ in b), max(r for r, _ in b))
                col_ok = ca[0] <= cb[1] + 1 and cb[0] <= ca[1] + 1
                row_gap = max(ra[0], rb[0]) - min(ra[1], rb[1]) - 1
                if col_ok and row_gap <= 1:
                    comps[i] = a + b
                    del comps[j]
                    changed = True
                    break
            if changed:
                break
    return comps


def comp_to_det(o, prob, comp):
    """与 t11c1b.decode_b 相同的单块解码（接地点测距，离地平线太近时退回回归深度）。"""
    w = np.array([prob[r, c] for r, c in comp])
    u = float(np.sum(w * np.array([c * 16 + 8 + o[r, c, 2] * 16 for r, c in comp])) / w.sum())
    rb = max(r * 16 + float(np.clip(o[r, c, 3], 0, 1)) * 16 for r, c in comp)
    y = rb - 112.0
    if y >= t11c1b.GEO_MIN:
        z = t11c1b.CAM_H * t11c1.F_PIX / y
    else:
        z = float(np.exp(np.sum(w * np.array([o[r, c, 1] for r, c in comp])) / w.sum()))
    fwd, left = z, z * (112.0 - u) / t11c1.F_PIX
    n = math.hypot(fwd, left)
    return (fwd + 0.3 * fwd / n, left + 0.3 * left / n), len(comp), float(w.max())


def decode_var(o, thr=0.5, conn=4, low=None, colmerge=False):
    prob = 1 / (1 + np.exp(-o[..., 0]))
    if low is None:
        comps = components(prob > thr, conn)
    else:                                   # 滞后阈值：低阈值连通块里至少有一格过高阈值
        comps = [c for c in components(prob > low, conn) if max(prob[r, cc] for r, cc in c) > thr]
    if colmerge:
        comps = merge_columns(comps)
    return [comp_to_det(o, prob, c) for c in comps]


VARIANTS = {
    "base_t0.5": dict(thr=0.5),                       # = t11c1b.decode_b
    "t0.6": dict(thr=0.6), "t0.7": dict(thr=0.7), "t0.8": dict(thr=0.8), "t0.9": dict(thr=0.9),
    "c8_t0.5": dict(thr=0.5, conn=8), "c8_t0.7": dict(thr=0.7, conn=8),
    "hys0.7/0.3": dict(thr=0.7, low=0.3), "hys0.8/0.4": dict(thr=0.8, low=0.4), "hys0.9/0.5": dict(thr=0.9, low=0.5),
    "col_t0.5": dict(thr=0.5, colmerge=True), "col_t0.7": dict(thr=0.7, colmerge=True),
    "hys0.8/0.4_col": dict(thr=0.8, low=0.4, colmerge=True),
    # 正样本权重 10 的换算：加权 BCE 的最优输出 p' = 10p/(1-p+10p)，真实后验 0.5 对应 p' = 10/11
    "prior_corr": dict(thr=10 / 11),
}
CLASSIFY = ("base_t0.5", "hys0.8/0.4_col", "prior_corr")


def ego_of(agent, pts):
    x0, y0, h = agent
    rel = np.asarray(pts, float)[:, :2] - np.array([x0, y0])
    ang = np.arctan2(rel[:, 1], rel[:, 0]) - h
    d = np.linalg.norm(rel, axis=-1)
    return np.stack([d * np.cos(ang), d * np.sin(ang)], -1), d


def score(dets_all, agent, pos, vis, pillars, classify=False):
    from ainerzero.v9.experiments.s4.assign import hungarian
    n_det = n_tp = 0
    tp5 = nt5 = 0
    err5 = []
    fp = {"dup": 0, "ineligible": 0, "misloc": 0, "range": 0, "pillar": 0, "halluc": 0}
    fp_where = {k: [] for k in fp}
    fp_size = {k: [] for k in fp}
    fn = {"none": 0, "misloc": 0, "merged": 0}
    for k, dets_k in enumerate(dets_all):
        ego, dist = ego_of(agent[k], pos[k])
        true_idx = [j for j in range(vis.shape[1]) if vis[k, j] >= t11c1.MIN_VIS and dist[j] <= 7]
        keep = [d for d in dets_k if math.hypot(*d[0]) <= 7.5]
        dets = [d[0] for d in keep]
        n_det += len(dets)
        matched, det_of = {}, {}
        if dets and true_idx:
            cost = np.array([[math.hypot(d[0] - ego[j, 0], d[1] - ego[j, 1]) for j in true_idx] for d in dets])
            for r, c in hungarian(cost):
                if cost[r, c] <= t11c1.MATCH:
                    matched[true_idx[c]] = cost[r, c]
                    det_of[r] = true_idx[c]
        n_tp += len(matched)
        for j in true_idx:
            if dist[j] < 5:
                nt5 += 1
                if j in matched:
                    tp5 += 1
                    err5.append(matched[j])
                elif classify:
                    dd = [math.hypot(d[0] - ego[j, 0], d[1] - ego[j, 1]) for d in dets]
                    near = [i for i, x in enumerate(dd) if x <= t11c1.MATCH]
                    if near and all(i in det_of for i in near):
                        fn["merged"] += 1
                    elif dd and min(dd) <= NEAR:
                        fn["misloc"] += 1
                    else:
                        fn["none"] += 1
        if not classify:
            continue
        pego, _ = ego_of(agent[k], [(p[0], p[1]) for p in pillars[k]])
        prad = [p[2] for p in pillars[k]]
        seen = [j for j in range(vis.shape[1]) if vis[k, j] > 0]
        for i, d in enumerate(dets):
            if i in det_of:
                continue
            dd = {j: math.hypot(d[0] - ego[j, 0], d[1] - ego[j, 1]) for j in seen}
            jn = min(dd, key=dd.get) if dd else None
            if jn is not None and dd[jn] <= t11c1.MATCH:
                cat = "dup" if jn in matched else ("ineligible" if jn not in true_idx else "dup")
            elif jn is not None and dd[jn] <= NEAR:
                cat = "misloc"
            elif seen and min(abs(math.remainder(math.atan2(d[1], d[0]) - math.atan2(ego[j, 1], ego[j, 0]), 2 * math.pi))
                              for j in seen) <= math.radians(4):
                cat = "range"                 # 方位对得上某个可见盘，距离错了 2.5 以上
            elif any(math.hypot(d[0] - pego[q, 0], d[1] - pego[q, 1]) <= prad[q] + 0.6 for q in range(len(prad))):
                cat = "pillar"
            else:
                cat = "halluc"
            fp[cat] += 1
            fp_size[cat].append(keep[i][1])
            fp_where[cat].append(math.hypot(*d))
    out = {"precision": n_tp / max(n_det, 1), "n_det": n_det, "recall5": tp5 / max(nt5, 1),
           "err5_median": float(np.median(err5)) if err5 else None, "n_true5": nt5}
    if classify:
        out["fp"] = fp
        out["fp_mean_patches"] = {k: (float(np.mean(v)) if v else None) for k, v in fp_size.items()}
        out["fn5"] = fn
        out["fp_mean_range"] = {k: (float(np.mean(v)) if v else None) for k, v in fp_where.items()}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--ckpt", type=Path, default=Path("reports/V9-DIRECTION-CHECK/T5/t11c1b/ckpt"))
    ap.add_argument("--ns", default="dirchk-t5-eval")
    ap.add_argument("--n-eval", type=int, default=t5.N_EVAL)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    fh = open(t5.LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("m0-worker.lock 忙，退出", flush=True)
        return 75
    import mlx.core as mx
    out = args.out if args.out.is_absolute() else t5.ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    ck = args.ckpt if args.ckpt.is_absolute() else t5.ROOT / args.ckpt
    t0 = time.time()
    frames, _, agent, pos, vis = t11c1b.build(args.ns, args.n_eval, t5.EVAL_STRIDE, 3, list(KINDS), args.workers)
    per_ep = len(range(3, t5.STEPS, t5.EVAL_STRIDE))
    pill = []
    for i in range(args.n_eval):
        pl = t5.W4.generate_episode(args.ns, i, 6, steps=t5.STEPS).pillars
        pill += [[tuple(map(float, p)) for p in pl]] * per_ep
    print(f"[data] {args.ns} {len(agent)} 个样本；{time.time() - t0:.0f}s", flush=True)
    rows = []
    for seed in (int(s) for s in args.seeds.split(",")):
        net = t11c1b.make_net(seed)
        net.load_weights(str(ck / f"detb-s{seed}.safetensors"))
        row = {"seed": seed}
        for kind in KINDS:
            o = np.concatenate([np.array(net(mx.array(t5.to_patches(frames[kind][i:i + 64]))))
                                for i in range(0, len(agent), 64)])
            # 基线自检：与 t11c1.evaluate + decode_b 的口径一致
            t11c1.decode = t11c1b.decode_b
            ref = t11c1.evaluate(net, frames[kind], agent, pos, vis)
            vres = {}
            for name, kw in VARIANTS.items():
                dets = [decode_var(o[k], **kw) for k in range(len(o))]
                vres[name] = score(dets, agent, pos, vis, pill, classify=name in CLASSIFY)
            b = vres["base_t0.5"]
            assert abs(b["precision"] - ref["precision"]) < 1e-12 and abs(b["recall5"] - ref["within5"]["recall"]) < 1e-12, (b, ref)
            row[kind] = vres
            print(f"[s{seed} {kind}] 基线 精度 {b['precision']:.3f} 召回(≤5m) {b['recall5']:.3f}；误检 {b['fp']}；漏检 {b['fn5']}", flush=True)
            for name, r in vres.items():
                print(f"      {name:16s} 精度 {r['precision']:.3f} 召回(≤5m) {r['recall5']:.3f} 误差中位 {r['err5_median']:.3f}", flush=True)
        rows.append(row)
        (out / "diag.json").write_text(json.dumps({"runs": rows, "args": {k: str(v) for k, v in vars(args).items()}},
                                                  ensure_ascii=False, indent=1))
    print(f"[done] {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
