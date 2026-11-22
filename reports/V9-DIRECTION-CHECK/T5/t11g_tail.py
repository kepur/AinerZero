"""T11g-3 离线分析（方向验证板，探索，不算证据）：盘心回归的大误差从哪来，换哪种块内解码。只推理。

检测器 T11c-1b（连通块）+ T11g-b 定位网络。在 --ns 指定的集合上（默认 T11c-1c 留出集，用来挑；确认用新集合）：
  - 大误差（> 0.2）的检测分类：块里有几个盘（patch 标签里像素最多的盘号）、盘心是否在画面外或贴边；
  - 块内解码比较：mean（现状，按概率加权平均）、median（加权中位数）、cluster（按投票把块拆成多个盘：
    按概率从高到低，离已有簇心 ≤ CLUSTER_R 的 patch 并入，否则开新簇；每簇一个检测）。
距离校准用 T11g-b 在校准集上拟合的那份（各解码共用）。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/t11g_tail.py --out reports/V9-DIRECTION-CHECK/T5/t11g-tail
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import fcntl
import json
import math
import multiprocessing as mp
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import numpy as np  # noqa: E402

import t5  # noqa: E402
import t11c1  # noqa: E402
import t11c1b  # noqa: E402
import t11c1b_diag as D  # noqa: E402
import t11c1c  # noqa: E402
import t11g as TG  # noqa: E402
from ainerzero.v9.experiments.s4.assign import hungarian  # noqa: E402

CLUSTER_R = 0.35
DECODERS = ("mean", "median", "cluster", "cluster_min2", "cluster_min3", "cluster_r50_min2")


def render_job_pid(job):
    """与 t11c1b.render_det_b 相同的帧，另返回每个 patch 像素最多的盘号（不足 MIN_PX 为 −1）。"""
    ns, ep_idx, stride, offset, kinds = job
    ep = t5.W4.generate_episode(ns, ep_idx, 6, steps=t5.STEPS)
    ts = list(range(offset, t5.STEPS, stride))
    out = {k: np.zeros((len(ts), 2, 224, 224, 3), np.uint8) for k in kinds}
    pid = np.full((len(ts), 14, 14), -1, np.int8)
    agent = np.zeros((len(ts), 3)); pos = np.zeros((len(ts), 6, 2)); vis = np.zeros((len(ts), 6))
    for si, t in enumerate(ts):
        for fi, tt in enumerate((t - 1, t)):
            st = ep.steps[tt]
            img, _, ids = t5.render(st.agent, st.positions, ep.pillars, width=224, height=224, return_ids=True)
            if fi == 1:
                i = ids.reshape(14, 16, 14, 16).transpose(0, 2, 1, 3).reshape(14, 14, 256)
                counts = np.stack([(i == 100 + j).sum(-1) for j in range(6)], -1)
                pid[si] = np.where(counts.max(-1) >= t11c1b.MIN_PX, counts.argmax(-1), -1)
                agent[si] = st.agent; pos[si] = st.positions
                vis[si] = [int((ids == 100 + j).sum()) for j in range(6)]
            for k in kinds:
                if k == "DEFAULT":
                    out[k][si, fi] = t5.to_uint8(img)
                else:
                    im, _ = t5.render(st.agent, st.positions, ep.pillars, width=224, height=224,
                                      appearance=t5.appearance_for(k, ep_idx, t))
                    out[k][si, fi] = t5.to_uint8(im)
    return ep_idx, out, pid, agent, pos, vis


def build_pid(ns, n, kinds, workers):
    jobs = [(ns, i, t5.EVAL_STRIDE, 3, tuple(kinds)) for i in range(n)]
    with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn")) as ex:
        res = sorted(ex.map(render_job_pid, jobs), key=lambda r: r[0])
    return {k: np.concatenate([r[1][k] for r in res]) for k in kinds}, *(np.concatenate([r[j] for r in res]) for j in (2, 3, 4, 5))


def votes(o6, comp):
    ij = tuple(np.array(comp).T)
    r = np.exp(o6[..., 4][ij]); b = o6[..., 5][ij]
    return np.stack([r * np.cos(b), r * np.sin(b)], -1)


def decode(o_base, o6, how):
    """返回 [(位置, 块里的 patch 列表)]。"""
    prob, comps = TG.comps_of(o_base)
    out = []
    for comp in comps:
        v = votes(o6, comp); w = np.array([prob[a, b] for a, b in comp])
        if how == "mean":
            out.append(((w[:, None] * v).sum(0) / w.sum(), comp))
        elif how == "median":                            # 两个分量各取加权中位数
            p = []
            for k in range(2):
                o = np.argsort(v[:, k]); cw = np.cumsum(w[o])
                p.append(v[o[np.searchsorted(cw, cw[-1] / 2)], k])
            out.append((np.array(p), comp))
        else:
            rad = 0.50 if "r50" in how else CLUSTER_R
            min_n = int(how.split("min")[1]) if "min" in how else 1
            clusters = []                                # [(簇心, [下标])]
            for i in np.argsort(-w):
                for c in clusters:
                    if np.linalg.norm(v[i] - c[0]) <= rad:
                        c[1].append(i)
                        c[0][:] = (w[c[1], None] * v[c[1]]).sum(0) / w[c[1]].sum()
                        break
                else:
                    clusters.append((v[i].copy(), [i]))
            big = [c for c in clusters if len(c[1]) >= min_n] or [max(clusters, key=lambda c: w[c[1]].sum())]
            for cen, idx in big:                          # 太小的簇丢掉（全都太小时留权重最大的一簇）
                out.append((cen, [comp[i] for i in idx]))
    return out


def calibrate(p, cal):
    r = math.hypot(*p)
    r2 = max(0.05, r + float(np.interp(r, cal["centers"], cal["offsets"])))
    return p * r2 / r


def analyse(o_base, o6, cal, pid, agent, pos, vis, how):
    dets_all, rows = [], []
    for k in range(len(o_base)):
        dk = [(calibrate(p, cal), comp) for p, comp in decode(o_base[k], o6[k], how)]
        dets_all.append([(p, len(c)) for p, c in dk])
        ego, dist = D.ego_of(agent[k], pos[k])
        true_idx = [j for j in range(6) if vis[k, j] >= t11c1.MIN_VIS and dist[j] <= 7]
        keep = [(p, c) for p, c in dk if math.hypot(*p) <= 7.5]
        if not keep or not true_idx:
            continue
        cost = np.array([[math.hypot(p[0] - ego[j, 0], p[1] - ego[j, 1]) for j in true_idx] for p, _ in keep])
        for r, c in hungarian(cost):
            if cost[r, c] > t11c1.MATCH:
                continue
            j = true_idx[c]
            comp = keep[r][1]
            ids = {int(pid[k][a, b]) for a, b in comp if pid[k][a, b] >= 0}
            bear = math.degrees(abs(math.atan2(ego[j, 1], ego[j, 0])))
            edge_cols = any(b in (0, 13) for _, b in comp) or any(a == 13 for a, _ in comp)
            rows.append({"dist": float(dist[j]), "err": float(cost[r, c]), "n_discs": len(ids), "own": j in ids,
                         "bearing": bear, "edge": bool(edge_cols)})
    return dets_all, rows


def tail_stats(rows):
    near = [x for x in rows if x["dist"] <= 3]
    e = np.array([x["err"] for x in near])
    big = [x for x in near if x["err"] > 0.2]
    out = {"n3": len(near), "median3": float(np.median(e)), "p90_3": float(np.percentile(e, 90)), "frac_gt0.2_3": float(np.mean(e > 0.2))}
    if big:
        out["big"] = {"n": len(big), "merged": float(np.mean([x["n_discs"] >= 2 for x in big])),
                      "edge": float(np.mean([x["edge"] for x in big])), "no_own_patch": float(np.mean([not x["own"] for x in big])),
                      "bearing_gt40": float(np.mean([x["bearing"] > 40 for x in big]))}
        small = [x for x in near if x["err"] <= 0.2]
        out["small_ref"] = {"merged": float(np.mean([x["n_discs"] >= 2 for x in small])), "edge": float(np.mean([x["edge"] for x in small]))}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--ns", default=t11c1c.TEST_NS)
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
    kinds = ["DEFAULT", "SHIFT_ALL"]
    fr, pid, ag, ps, vs = build_pid(args.ns, args.n, kinds, args.workers)
    log(f"[data] {args.ns}：{len(ag)} 个样本；{time.time() - t0:.0f}s")
    g_runs = json.loads((HERE / "t11g-b" / "results.json").read_text())["runs"]
    res = []
    for seed in (int(s) for s in args.seeds.split(",")):
        ck = HERE / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"
        grow = next(r for r in g_runs if r["seed"] == seed)
        base = t11c1b.make_net(seed); base.load_weights(str(ck))
        gnet = TG.load_gnet(seed, ck, HERE / "t11g-b" / "ckpt" / f"detg-s{seed}.safetensors")
        cal = {k: np.array(v) for k, v in grow["calibration"]["G"].items() if k in ("centers", "offsets")}
        row = {"seed": seed}
        for kind in kinds:
            ob, og = t11c1c.infer(base, fr[kind]), t11c1c.infer(gnet, fr[kind])
            row[kind] = {}
            for how in DECODERS:
                dets_all, rows = analyse(ob, og, cal, pid, ag, ps, vs, how)
                ev = TG.evaluate(dets_all, ag, ps, vs)
                ts = tail_stats(rows)
                row[kind][how] = {"eval": ev, "tail": ts}
                b = ts.get("big", {})
                log(f"[s{seed} {kind} {how:7s}] 精度 {ev['precision']:.3f} 召回 {ev['recall5']:.3f} 5 米内 {ev['err5_median']:.3f} | 3 米内 中位 "
                    f"{ts['median3']:.3f} p90 {ts['p90_3']:.3f} >0.2 占 {ts['frac_gt0.2_3']:.3f}"
                    + (f" | 大误差里 块含 ≥2 盘 {b['merged']:.2f}（小误差里 {ts['small_ref']['merged']:.2f}）、贴边 {b['edge']:.2f}"
                       f"（{ts['small_ref']['edge']:.2f}）、块里没有该盘 {b['no_own_patch']:.2f}、方位 > 40° {b['bearing_gt40']:.2f}" if b else ""))
        res.append(row)
        (out / "results.json").write_text(json.dumps({"runs": res, "args": vars(args) | {"out": str(args.out)}}, ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
