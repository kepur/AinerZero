"""T11g-3（方向验证板，探索，不算证据）：盘心回归的块内解码改成投票聚类，离线确认。只推理。

连通块仍由 T11c-1b 检测器给出（阈值 10/11），定位网络用 T11g-b 的权重。块内每个 patch 投一票盘心；
按原检测器概率从高到低，离已有簇心 ≤ 0.35 的并入（簇心取簇内加权平均），否则开新簇；少于 2 个 patch 的簇丢掉，
全都太小时留权重最大的一簇。每簇一个检测，距离校准沿用 T11g-b。在新留出集 `dirchk-t11g-test2` 上确认。
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T11g-3 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/t11g3.py --out reports/V9-DIRECTION-CHECK/T5/t11g3
"""
from __future__ import annotations

import argparse
import copy
import fcntl
import hashlib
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
import t11c1b  # noqa: E402
import t11c1b_diag as D  # noqa: E402
import t11c1c  # noqa: E402
import t11g as TG  # noqa: E402
from ainerzero.v9.experiments.s4.assign import hungarian  # noqa: E402

TEST2_NS = "dirchk-t11g-test2"
CLUSTER_R, CLUSTER_MIN = 0.35, 2
G_DIR = "t11g-b"


def raw_Gc(o_base, o6):
    """原检测器的连通块，块内按投票聚类；返回 [(位置, 簇的 patch 数)]，格式同 t11g.raw_G。"""
    prob, comps = TG.comps_of(o_base)
    out = []
    for comp in comps:
        ij = tuple(np.array(comp).T)
        r = np.exp(o6[..., 4][ij]); b = o6[..., 5][ij]
        v = np.stack([r * np.cos(b), r * np.sin(b)], -1)
        w = prob[ij]
        clusters = []                                     # [(簇心, [下标])]
        for i in np.argsort(-w, kind="stable"):
            for c in clusters:
                if np.linalg.norm(v[i] - c[0]) <= CLUSTER_R:
                    c[1].append(i)
                    c[0][:] = (w[c[1], None] * v[c[1]]).sum(0) / w[c[1]].sum()
                    break
            else:
                clusters.append((v[i].copy(), [i]))
        keep = [c for c in clusters if len(c[1]) >= CLUSTER_MIN] or [max(clusters, key=lambda c: w[c[1]].sum())]
        out += [(cen.copy(), len(idx)) for cen, idx in keep]
    return out


def tails(dets_all, agent, pos, vis):
    """与 t11g.evaluate 相同的配对；3 米内（真值距离）误差的中位数、p90、超过 0.2 的比例。"""
    errs = []
    for k, dets in enumerate(dets_all):
        ego, dist = D.ego_of(agent[k], pos[k])
        true_idx = [j for j in range(vis.shape[1]) if vis[k, j] >= t11c1.MIN_VIS and dist[j] <= 7]
        keep = [d for d, _ in dets if math.hypot(*d) <= 7.5]
        if not keep or not true_idx:
            continue
        cost = np.array([[math.hypot(d[0] - ego[j, 0], d[1] - ego[j, 1]) for j in true_idx] for d in keep])
        for r, c in hungarian(cost):
            if cost[r, c] <= t11c1.MATCH and dist[true_idx[c]] <= 3:
                errs.append(cost[r, c])
    e = np.array(errs)
    return {"n3": int(len(e)), "median3": float(np.median(e)), "p90_3": float(np.percentile(e, 90)), "frac_gt0.2_3": float(np.mean(e > 0.2))}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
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
    fr, _, _, ag, ps, vs = TG.build_g(TEST2_NS, args.n, t5.EVAL_STRIDE, 3, kinds, args.workers)
    log(f"[data] {TEST2_NS}：{len(ag)} 个样本（新留出集）；{time.time() - t0:.0f}s")
    cal_runs = json.loads((HERE / "t11c1c" / "results.json").read_text())["runs"]
    g_runs = json.loads((HERE / G_DIR / "results.json").read_text())["runs"]
    runs = []
    f3 = lambda x: "—" if x is None else f"{x:.3f}"  # noqa: E731
    for seed in (int(s) for s in args.seeds.split(",")):
        ck = HERE / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"
        gck = HERE / G_DIR / "ckpt" / f"detg-s{seed}.safetensors"
        grow = next(r for r in g_runs if r["seed"] == seed)
        if hashlib.sha256(gck.read_bytes()).hexdigest() != grow["gnet_sha256"]:
            raise RuntimeError(f"{G_DIR} detg-s{seed} 与登记的哈希不一致")
        base = t11c1b.make_net(seed); base.load_weights(str(ck))
        gnet = TG.load_gnet(seed, ck, gck)
        cal_base = next(r["calibration"] for r in cal_runs if r["seed"] == seed)
        cal_g = grow["calibration"]["G"]
        row = {"seed": seed, "detector_sha256": hashlib.sha256(ck.read_bytes()).hexdigest(), "gnet_sha256": grow["gnet_sha256"],
               "gdir": G_DIR, "calibration": {"G": cal_g}, "decode": {"cluster_r": CLUSTER_R, "cluster_min": CLUSTER_MIN},
               "eval": {}, "tails": {}}
        for kind in kinds:
            ob, og = t11c1c.infer(base, fr[kind]), t11c1c.infer(gnet, fr[kind])
            dets = {"base": [[(np.array(d[0]), 0) for d in t11c1c.calibrated(ob[k], np.array(cal_base["centers"]),
                                                                              np.array(cal_base["offsets"]))] for k in range(len(ob))],
                    "G": [TG.apply_calib(TG.raw_G(ob[k], og[k]), cal_g) for k in range(len(ob))],
                    "Gc": [TG.apply_calib(raw_Gc(ob[k], og[k]), cal_g) for k in range(len(ob))]}
            row["eval"][kind] = {a: TG.evaluate(d, ag, ps, vs) for a, d in dets.items()}
            row["tails"][kind] = {a: tails(d, ag, ps, vs) for a, d in dets.items()}
            for a in dets:
                e, t = row["eval"][kind][a], row["tails"][kind][a]
                log(f"[s{seed} {kind} {a:4s}] 精度 {e['precision']:.3f} 召回(≤5m) {e['recall5']:.3f} 误差中位(≤5m) {f3(e['err5_median'])} | "
                    + "，".join(f"{b} 米 {f3(x['median'])}" for b, x in e["by_range"].items())
                    + f" | 斜率 {e['range_slope']:.3f} | 3 米内 p90 {t['p90_3']:.3f}，>0.2 占 {t['frac_gt0.2_3']:.3f}")
        runs.append(row)
        (out / "results.json").write_text(json.dumps({"runs": runs, "args": vars(args) | {"out": str(args.out)}}, ensure_ascii=False, indent=1))
    jr = copy.deepcopy(runs)
    for r in jr:                                          # T11g 的五条：主臂换成 Gc
        for kind in kinds:
            r["eval"][kind]["G"] = r["eval"][kind]["Gc"]
    v5 = TG.judge(jr)
    mean = lambda kind, a, key, src="eval": float(np.mean([r[src][kind][a][key] for r in runs]))  # noqa: E731
    tl = {kind: {"p90": mean(kind, "Gc", "p90_3", "tails"), "frac": mean(kind, "Gc", "frac_gt0.2_3", "tails")} for kind in kinds}
    v = {"t11g_five": v5, "tails": tl,
         "recall": {"Gc": mean("DEFAULT", "Gc", "recall5"), "G": mean("DEFAULT", "G", "recall5")},
         "precision": {"Gc": mean("DEFAULT", "Gc", "precision"), "G": mean("DEFAULT", "G", "precision")}}
    v["c1_five"] = v5["pass"]
    v["c2_tails"] = all(tl[k]["p90"] <= 0.15 and tl[k]["frac"] <= 0.06 for k in kinds)
    v["c3_recall_precision"] = (v["recall"]["Gc"] >= v["recall"]["G"] + 0.05 and v["precision"]["Gc"] >= v["precision"]["G"] - 0.02)
    v["pass"] = bool(v["c1_five"] and v["c2_tails"] and v["c3_recall_precision"])
    log(f"[判定] T11g 五条：{v5['pass']}（5 米内 {v5['err5']:.3f}，分档 " + "，".join(f"{b} {v5['bins'][b]:.3f}/{v5['base_bins'][b]:.3f}" for b in v5["bins"])
        + f"，精度 {v5['precision']:.3f}/{v5['base_precision']:.3f}，召回 {v5['recall']:.3f}/{v5['base_recall']:.3f}，全换 {v5['shift_err5']:.3f}，"
        f"斜率 {min(v5['slopes'].values()):.3f}–{max(v5['slopes'].values()):.3f}）；拖尾 " + "，".join(f"{k} p90 {x['p90']:.3f} >0.2 {x['frac']:.3f}" for k, x in tl.items())
        + f"（{v['c2_tails']}）；召回 {v['recall']['Gc']:.3f} 对加权平均 {v['recall']['G']:.3f}，精度 {v['precision']['Gc']:.3f} 对 {v['precision']['G']:.3f}"
        f"（{v['c3_recall_precision']}） → {'成立' if v['pass'] else '不成立'}")
    (out / "results.json").write_text(json.dumps({"runs": runs, "verdict": v, "args": vars(args) | {"out": str(args.out)}}, ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
