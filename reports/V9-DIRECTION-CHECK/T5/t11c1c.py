"""T11c-1c（方向验证板，探索，不算证据）：不重训，修 T11c-1b 的解码。

两处修复（开跑前定死，见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T11c-1c 细化）：
  1. 阈值按正样本权重换算：logit > ln 10（p' > 10/11）；
  2. 距离校准：在新校准集 dirchk-t11c1c-cal（DEFAULT + 训练分布 augv0）上，每个种子各自按原始距离 0.5 米分箱，
     取（真值距离 − 原始距离）的中位数（每箱 ≥ 20 对），箱中心之间线性插值、两端取常数；方位不改。
臂：A 只换阈值；B 换阈值 + 距离校准（主臂）。判定用新留出集 dirchk-t11c1c-test；原评测集 dirchk-t5-eval 只作对照。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/t11c1c.py --out reports/V9-DIRECTION-CHECK/T5/t11c1c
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
import t11c1b_diag as D  # noqa: E402

THR = 10 / 11
BIN = 0.5
MIN_PAIRS = 20
PAIR_MAX = 2.5
CAL_NS, TEST_NS, OLD_NS = "dirchk-t11c1c-cal", "dirchk-t11c1c-test", "dirchk-t5-eval"
CAL_KINDS = ("DEFAULT", "augv0")
TEST_KINDS = ("DEFAULT", "SHIFT_ALL", "RAND")


def infer(net, fr):
    import mlx.core as mx
    return np.concatenate([np.array(net(mx.array(t5.to_patches(fr[i:i + 64])))) for i in range(0, len(fr), 64)])


def raw_dets(o):
    return [d[0] for d in D.decode_var(o, thr=THR)]


def fit_calibration(outs, agent, pos, vis):
    """outs: 各外观的网络输出列表。返回 (箱中心, 偏移, 每箱对数)。"""
    pairs = []
    for o in outs:
        for k in range(len(o)):
            ego, dist = D.ego_of(agent[k], pos[k])
            ok = [j for j in range(6) if vis[k, j] >= t11c1.MIN_VIS and dist[j] <= 7.5]
            if not ok:
                continue
            for d in raw_dets(o[k]):
                j = min(ok, key=lambda j: math.hypot(d[0] - ego[j, 0], d[1] - ego[j, 1]))
                if math.hypot(d[0] - ego[j, 0], d[1] - ego[j, 1]) <= PAIR_MAX:
                    pairs.append((math.hypot(*d), float(dist[j])))
    pairs = np.array(pairs)
    edges = np.arange(0, 8.0 + BIN, BIN)
    centers, offs, counts = [], [], []
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (pairs[:, 0] >= lo) & (pairs[:, 0] < hi)
        counts.append(int(m.sum()))
        if m.sum() >= MIN_PAIRS:
            centers.append((lo + hi) / 2)
            offs.append(float(np.median(pairs[m, 1] - pairs[m, 0])))
    return np.array(centers), np.array(offs), counts, len(pairs)


def calibrated(o, centers, offs):
    out = []
    for d in raw_dets(o):
        r = math.hypot(*d)
        r2 = max(0.05, r + float(np.interp(r, centers, offs)))
        out.append(((d[0] * r2 / r, d[1] * r2 / r), 0, 0.0))
    return out


def radial_bias(dets_all, agent, pos, vis):
    res = {b: [] for b in t11c1.BANDS}
    for k, dets in enumerate(dets_all):
        ego, dist = D.ego_of(agent[k], pos[k])
        ok = [j for j in range(6) if vis[k, j] >= t11c1.MIN_VIS and dist[j] <= 7]
        if not ok:
            continue
        for d, _, _ in dets:
            if math.hypot(*d) > 7.5:
                continue
            j = min(ok, key=lambda j: math.hypot(d[0] - ego[j, 0], d[1] - ego[j, 1]))
            if math.hypot(d[0] - ego[j, 0], d[1] - ego[j, 1]) <= PAIR_MAX:
                for b in t11c1.BANDS:
                    if b[0] <= dist[j] < b[1] or (b == t11c1.BANDS[-1] and dist[j] == b[1]):
                        res[b].append(math.hypot(*d) - dist[j])
    return {f"{b[0]}-{b[1]}": (float(np.median(v)) if v else None) for b, v in res.items()}


def band_recall(dets_all, agent, pos, vis):
    """与 t11c1.evaluate 同口径，按距离档报召回（用解码好的检测）。"""
    from ainerzero.v9.experiments.s4.assign import hungarian
    st = {b: [0, 0] for b in t11c1.BANDS}
    for k, dets_k in enumerate(dets_all):
        ego, dist = D.ego_of(agent[k], pos[k])
        true_idx = [j for j in range(6) if vis[k, j] >= t11c1.MIN_VIS and dist[j] <= 7]
        dets = [d[0] for d in dets_k if math.hypot(*d[0]) <= 7.5]
        matched = set()
        if dets and true_idx:
            cost = np.array([[math.hypot(d[0] - ego[j, 0], d[1] - ego[j, 1]) for j in true_idx] for d in dets])
            matched = {true_idx[c] for r, c in hungarian(cost) if cost[r, c] <= t11c1.MATCH}
        for j in true_idx:
            for b in t11c1.BANDS:
                if b[0] <= dist[j] < b[1] or (b == t11c1.BANDS[-1] and dist[j] == b[1]):
                    st[b][1] += 1
                    st[b][0] += j in matched
    return {f"{b[0]}-{b[1]}": v[0] / max(v[1], 1) for b, v in st.items()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--ckpt", type=Path, default=Path("reports/V9-DIRECTION-CHECK/T5/t11c1b/ckpt"))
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
    ck = args.ckpt if args.ckpt.is_absolute() else t5.ROOT / args.ckpt
    logf = open(out / "log.txt", "w")

    def log(msg):
        print(msg, flush=True)
        logf.write(msg + "\n")
        logf.flush()

    t0 = time.time()
    sets = {}
    for ns, kinds in ((CAL_NS, CAL_KINDS), (TEST_NS, TEST_KINDS), (OLD_NS, ("DEFAULT", "SHIFT_ALL"))):
        fr, _, ag, ps, vs = t11c1b.build(ns, args.n, t5.EVAL_STRIDE, 3, list(kinds), args.workers)
        per_ep = len(range(3, t5.STEPS, t5.EVAL_STRIDE))
        pill = []
        for i in range(args.n):
            pl = t5.W4.generate_episode(ns, i, 6, steps=t5.STEPS).pillars
            pill += [[tuple(map(float, p)) for p in pl]] * per_ep
        sets[ns] = (fr, ag, ps, vs, pill)
    log(f"[data] 校准 {len(sets[CAL_NS][1])}、留出 {len(sets[TEST_NS][1])}、原评测 {len(sets[OLD_NS][1])} 个样本；{time.time() - t0:.0f}s")
    rows = []
    for seed in (int(s) for s in args.seeds.split(",")):
        net = t11c1b.make_net(seed)
        net.load_weights(str(ck / f"detb-s{seed}.safetensors"))
        fr, ag, ps, vs, _ = sets[CAL_NS]
        centers, offs, counts, n_pairs = fit_calibration([infer(net, fr[k]) for k in CAL_KINDS], ag, ps, vs)
        log(f"[s{seed}] 校准 {n_pairs} 对；箱中心 {[round(c, 2) for c in centers]}；偏移 {[round(o, 2) for o in offs]}")
        row = {"seed": seed, "calibration": {"centers": centers.tolist(), "offsets": offs.tolist(),
                                              "bin_counts": counts, "n_pairs": n_pairs}}
        for ns, kinds in ((TEST_NS, TEST_KINDS), (OLD_NS, ("DEFAULT", "SHIFT_ALL"))):
            fr, ag, ps, vs, pill = sets[ns]
            row[ns] = {}
            for kind in kinds:
                o = infer(net, fr[kind])
                arms = {"A": [D.decode_var(o[k], thr=THR) for k in range(len(o))],
                        "B": [calibrated(o[k], centers, offs) for k in range(len(o))]}
                row[ns][kind] = {}
                for arm, dets in arms.items():
                    r = D.score(dets, ag, ps, vs, pill)
                    r["band_recall"] = band_recall(dets, ag, ps, vs)
                    r["radial_bias"] = radial_bias(dets, ag, ps, vs)
                    row[ns][kind][arm] = r
                    log(f"[s{seed} {ns} {kind} {arm}] 精度 {r['precision']:.3f} 召回(≤5m) {r['recall5']:.3f} "
                        f"误差中位(≤5m) {r['err5_median']:.3f} | 召回 3–5 {r['band_recall']['3-5']:.3f} 5–7 {r['band_recall']['5-7']:.3f} "
                        f"| 径向偏差 {r['radial_bias']}")
        rows.append(row)
        (out / "results.json").write_text(json.dumps({"runs": rows, "args": {k: str(v) for k, v in vars(args).items()}},
                                                     ensure_ascii=False, indent=1))
    # 判据（主臂 B，留出集，三个种子均值）
    m = lambda kind, key: float(np.mean([r[TEST_NS][kind]["B"][key] for r in rows]))
    rd, pd, ed = m("DEFAULT", "recall5"), m("DEFAULT", "precision"), m("DEFAULT", "err5_median")
    rs, es = m("SHIFT_ALL", "recall5"), m("SHIFT_ALL", "err5_median")
    verdict = {"recall_default": rd, "precision_default": pd, "err_default": ed, "recall_shift": rs, "err_shift": es,
               "pass": bool(rd >= 0.8 and pd >= 0.8 and ed <= 0.3 and rs >= 0.9 * rd and es <= 1.2 * ed)}
    log(f"[判定 B 留出集] 召回 {rd:.3f} 精度 {pd:.3f} 误差 {ed:.3f} | 全换 召回 {rs:.3f}（{rs / rd:.3f} 倍）误差 {es:.3f}（{es / ed:.3f} 倍）"
        f" → {'成立' if verdict['pass'] else '不成立'}")
    (out / "results.json").write_text(json.dumps({"runs": rows, "verdict": verdict,
                                                 "args": {k: str(v) for k, v in vars(args).items()}},
                                                ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
