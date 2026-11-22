"""放大计划阶段 A3（方向验证板，探索，不算证据）：视觉柱子检测（离线）。

从各种子的 T11g-b 定位网络出发，输出头从 6 个通道加到 10 个：柱子存在、柱心 log 距离、柱心方位、半径
（patch 里像素最多且 ≥ 4 个像素的那根柱子）。原 6 个通道的损失照旧，新增柱子存在的二元交叉熵（不加权）和
柱心 log 距离 / 0.05、方位 / 0.05、半径 / 0.05 的 L1；18000 步，学习率 2e-4，预热 1000 步后余弦退到 0。
解码：柱子存在概率 > 0.5 的 4 连通块，块内按投票聚类（半径 0.5，簇 ≥ 2 个 patch），柱心与半径取簇内加权平均。
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的「放大计划阶段 A3 细化」。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/a3_pillar.py --out reports/V9-DIRECTION-CHECK/T5/a3-pillar
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import fcntl
import hashlib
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
import t5c  # noqa: E402
import t11c1  # noqa: E402
import t11c1b  # noqa: E402
import t11c1b_diag as D  # noqa: E402
import t11c1c  # noqa: E402
import t11g as TG  # noqa: E402
from ainerzero.v9.experiments.s4.assign import hungarian  # noqa: E402

TEST_NS = "dirchk-a3-heldout"   # dirchk-a3-test 被一次冒烟碰过（3 个世界），不再用
G_DIR = "t11g-b"
HEAD = 10
PIL_THR = 0.5
PCL_R, PCL_MIN = 0.5, 2
FALLBACK = "keep"          # 全都太小时：keep 留权重最大的一簇（A3 的做法）；drop 整块丢掉（A3-b 的候选）
LR_S = B_S = R_S = 0.05
WARMUP = 1000
SIG_BIN, SIG_MIN_PAIRS, SIG_FLOOR = 1.0, 20, 0.05


def pillar_labels(ids, agent, pillars):
    """[14, 14, 4]：(柱子存在, 柱心 log 距离, 柱心方位, 半径)，patch 里像素最多（≥ MIN_PX）的柱子；没有为 nan（存在为 0）。"""
    i = ids.reshape(14, 16, 14, 16).transpose(0, 2, 1, 3).reshape(14, 14, 256)
    counts = np.stack([(i == 1 + k).sum(-1) for k in range(len(pillars))], -1)
    maj = counts.argmax(-1)
    ok = counts.max(-1) >= t11c1b.MIN_PX
    x0, y0, h = agent
    P = np.asarray(pillars, float)
    rel = P[:, :2] - np.array([x0, y0])
    lr = np.log(np.hypot(rel[:, 0], rel[:, 1]))
    b = (np.arctan2(rel[:, 1], rel[:, 0]) - h + math.pi) % (2 * math.pi) - math.pi
    out = np.full((14, 14, 4), np.nan, np.float32)
    out[..., 0] = ok.astype(np.float32)
    out[..., 1] = np.where(ok, lr[maj], np.nan)
    out[..., 2] = np.where(ok, b[maj], np.nan)
    out[..., 3] = np.where(ok, P[maj, 2], np.nan)
    return out


def render_job_p(job):
    """与 t11g.render_job_g 相同的帧与标签，另返回柱子标签、各柱子的像素数和这一回合的柱子。"""
    ns, ep_idx, stride, offset, kinds = job
    ep = t5.W4.generate_episode(ns, ep_idx, 6, steps=t5.STEPS)
    ts = list(range(offset, t5.STEPS, stride))
    out = {k: np.zeros((len(ts), 2, 224, 224, 3), np.uint8) for k in kinds}
    lab = np.zeros((len(ts), 14, 14, 5), np.float32)
    clab = np.zeros((len(ts), 14, 14, 2), np.float32)
    plab = np.zeros((len(ts), 14, 14, 4), np.float32)
    agent = np.zeros((len(ts), 3)); pos = np.zeros((len(ts), 6, 2)); vis = np.zeros((len(ts), 6))
    pil = np.zeros((len(ts), len(ep.pillars), 3)); pvis = np.zeros((len(ts), len(ep.pillars)))
    for si, t in enumerate(ts):
        for fi, tt in enumerate((t - 1, t)):
            st = ep.steps[tt]
            img, depth, ids = t5.render(st.agent, st.positions, ep.pillars, width=224, height=224, return_ids=True)
            if fi == 1:
                lab[si] = t11c1b.patch_labels_b(depth, ids)
                clab[si] = TG.center_labels(ids, st.agent, st.positions)
                plab[si] = pillar_labels(ids, st.agent, ep.pillars)
                agent[si] = st.agent; pos[si] = st.positions
                vis[si] = [int((ids == 100 + j).sum()) for j in range(6)]
                pil[si] = np.asarray(ep.pillars, float)
                pvis[si] = [int((ids == 1 + k).sum()) for k in range(len(ep.pillars))]
            for k in kinds:
                if k == "DEFAULT":
                    out[k][si, fi] = t5.to_uint8(img)
                else:
                    im, _ = t5.render(st.agent, st.positions, ep.pillars, width=224, height=224,
                                      appearance=t5.appearance_for(k, ep_idx, t))
                    out[k][si, fi] = t5.to_uint8(im)
    return ep_idx, out, lab, clab, plab, agent, pos, vis, pil, pvis


def build_p(ns, n, stride, offset, kinds, workers):
    jobs = [(ns, i, stride, offset, tuple(kinds)) for i in range(n)]
    with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn")) as ex:
        res = sorted(ex.map(render_job_p, jobs), key=lambda r: r[0])
    frames = {k: np.concatenate([r[1][k] for r in res]) for k in kinds}
    return frames, *(np.concatenate([r[j] for r in res]) for j in range(2, 10))


def pdet_class():
    import mlx.nn as nn

    class PDet(nn.Module):
        def __init__(self, student, norm):
            super().__init__()
            self.student = student
            self.norm = norm
            self.head = nn.Linear(192, HEAD)

        def __call__(self, patches):
            tok, _ = self.student(patches)
            return self.head(self.norm(tok)).reshape(-1, 14, 14, HEAD)
    return PDet


def make_pilnet(seed, ck_base, ck_g):
    """T11g-b 定位网络的 6 个通道照搬，新 4 个（柱子）从零开始。"""
    import mlx.core as mx
    g = TG.load_gnet(seed, ck_base, ck_g)
    net = pdet_class()(g.student, g.norm)
    net.head.weight = mx.concatenate([g.head.weight, mx.zeros((4, 192))], 0)
    net.head.bias = mx.concatenate([g.head.bias, mx.zeros((4,))], 0)
    mx.eval(net.parameters())
    return net


def load_pilnet(seed, ck_base, ck_g, ck_p):
    net = make_pilnet(seed, ck_base, ck_g)
    net.load_weights(str(ck_p))
    return net


def train_p(net, frames, lab, clab, plab, steps, batch, lr, seed, log):
    import mlx.core as mx
    import mlx.nn as nn
    import mlx.optimizers as optim

    def sched(step):
        s = mx.minimum(step, steps).astype(mx.float32)
        return lr * mx.minimum(1.0, (s + 1) / WARMUP) * 0.5 * (1 + mx.cos(math.pi * s / steps))

    opt = optim.AdamW(learning_rate=sched, weight_decay=0.01)
    rng = np.random.default_rng([seed, 1128])

    def masked_l1(pred, y, m):
        return mx.sum(mx.abs(pred - mx.where(m > 0, y, 0.0)) * m) / (mx.sum(m) + 1e-6)

    def loss_fn(model, x, y, yc, yp):
        o = model(x)
        pos = y[..., 0]
        tot = mx.mean(t11c1b.POS_W * pos * nn.softplus(-o[..., 0]) + (1 - pos) * nn.softplus(o[..., 0]))
        for ch, c in ((1, 2), (2, 3), (3, 4)):
            tot = tot + masked_l1(o[..., ch], y[..., c], pos * (~mx.isnan(y[..., c])).astype(mx.float32))
        m = pos * (~mx.isnan(yc[..., 0])).astype(mx.float32)
        tot = tot + masked_l1(o[..., 4] / TG.LR_SCALE, yc[..., 0] / TG.LR_SCALE, m) + masked_l1(o[..., 5] / TG.B_SCALE, yc[..., 1] / TG.B_SCALE, m)
        pp = yp[..., 0]
        tot = tot + mx.mean(pp * nn.softplus(-o[..., 6]) + (1 - pp) * nn.softplus(o[..., 6]))
        mp_ = pp * (~mx.isnan(yp[..., 1])).astype(mx.float32)
        tot = tot + (masked_l1(o[..., 7] / LR_S, yp[..., 1] / LR_S, mp_) + masked_l1(o[..., 8] / B_S, yp[..., 2] / B_S, mp_)
                     + masked_l1(o[..., 9] / R_S, yp[..., 3] / R_S, mp_))
        return tot

    vg = nn.value_and_grad(net, loss_fn)
    t0 = time.time(); losses = []
    for s in range(steps):
        idx = rng.integers(0, len(lab), batch)
        loss, g = vg(net, mx.array(t5.to_patches(frames[idx])), mx.array(lab[idx]), mx.array(clab[idx]), mx.array(plab[idx]))
        opt.update(net, g)
        mx.eval(net.parameters(), opt.state, loss)
        losses.append(float(loss))
        if (s + 1) % 1000 == 0:
            log(f"      step {s + 1} loss {np.mean(losses[-500:]):.4f} ({time.time() - t0:.0f}s)")
    return {"train_sec": round(time.time() - t0, 1), "final_loss": float(np.mean(losses[-200:]))}


def raw_P(o):
    """柱子检测：[(柱心（前, 左）, 半径, 簇的 patch 数)]，相对当前相机。"""
    prob = 1 / (1 + np.exp(-o[..., 6]))
    out = []
    for comp in D.components(prob > PIL_THR, 4):
        ij = tuple(np.array(comp).T)
        r = np.exp(o[..., 7][ij]); b = o[..., 8][ij]; rad = o[..., 9][ij]
        v = np.stack([r * np.cos(b), r * np.sin(b)], -1)
        w = prob[ij]
        clusters = []
        for i in np.argsort(-w, kind="stable"):
            for c in clusters:
                if np.linalg.norm(v[i] - c[0]) <= PCL_R:
                    c[1].append(i)
                    c[0][:] = (w[c[1], None] * v[c[1]]).sum(0) / w[c[1]].sum()
                    break
            else:
                clusters.append((v[i].copy(), [i]))
        keep = [c for c in clusters if len(c[1]) >= PCL_MIN]
        if not keep and FALLBACK == "keep":
            keep = [max(clusters, key=lambda c: w[c[1]].sum())]
        for cen, idx in keep:
            out.append((cen.copy(), float((w[idx] * rad[idx]).sum() / w[idx].sum()), len(idx)))
    return out


def evaluate_p(o_all, agent, pil, pvis):
    """与「画面里 ≥ MIN_VIS 个像素、柱心 7 米内」的真柱子一一配对（≤ MATCH）。"""
    n_det = n_tp = t5n = tp5 = 0
    err, rerr = [], []
    for k in range(len(o_all)):
        dets = [d for d in raw_P(o_all[k]) if math.hypot(*d[0]) <= 7.5]
        ego, dist = D.ego_of(agent[k], pil[k][:, :2])
        true_idx = [j for j in range(len(pil[k])) if pvis[k, j] >= t11c1.MIN_VIS and dist[j] <= 7]
        n_det += len(dets)
        matched = {}
        if dets and true_idx:
            cost = np.array([[math.hypot(d[0][0] - ego[j, 0], d[0][1] - ego[j, 1]) for j in true_idx] for d in dets])
            for r, c in hungarian(cost):
                if cost[r, c] <= t11c1.MATCH:
                    matched[true_idx[c]] = (cost[r, c], abs(dets[r][1] - pil[k][true_idx[c], 2]))
        n_tp += len(matched)
        for j in true_idx:
            if dist[j] <= 5:
                t5n += 1
                if j in matched:
                    tp5 += 1; err.append(matched[j][0]); rerr.append(matched[j][1])
    med = lambda a: float(np.median(a)) if a else None  # noqa: E731
    return {"precision": n_tp / max(n_det, 1), "recall5": tp5 / max(t5n, 1), "n_true5": t5n, "n_det": n_det,
            "center_median5": med(err), "center_p90_5": float(np.percentile(err, 90)) if err else None,
            "radius_median5": med(rerr)}


def fit_sigma_p(o_all, agent, pil, pvis):
    """σ_p(r)：校准集上柱子检测的柱心误差 / 1.177，按检测距离 1 米分箱（≥ 20 对），下限 0.05。"""
    rs, es = [], []
    for k in range(len(o_all)):
        ego, dist = D.ego_of(agent[k], pil[k][:, :2])
        ok = [j for j in range(len(pil[k])) if pvis[k, j] >= t11c1.MIN_VIS and dist[j] <= 7.5]
        if not ok:
            continue
        for c, _, _ in raw_P(o_all[k]):
            j = min(ok, key=lambda j: math.hypot(c[0] - ego[j, 0], c[1] - ego[j, 1]))
            e = math.hypot(c[0] - ego[j, 0], c[1] - ego[j, 1])
            if e <= t11c1c.PAIR_MAX:
                rs.append(math.hypot(*c)); es.append(e)
    rs, es = np.array(rs), np.array(es)
    centers, sig = [], []
    for lo in np.arange(0, 8.0, SIG_BIN):
        m = (rs >= lo) & (rs < lo + SIG_BIN)
        if m.sum() >= SIG_MIN_PAIRS:
            centers.append(float(lo + SIG_BIN / 2)); sig.append(max(SIG_FLOOR, float(np.median(es[m])) / 1.177))
    fallback = None
    if not centers:                                       # 没有一档够数（只会出现在冒烟里）：用全部配对算一档，没有配对取 0.5
        fallback = "all_pairs" if len(rs) else "default_0.5"
        centers = [float(np.median(rs))] if len(rs) else [3.0]
        sig = [max(SIG_FLOOR, float(np.median(es)) / 1.177)] if len(rs) else [0.5]
    return {"centers": centers, "sigma": sig, "n_pairs": int(len(rs)), "fallback": fallback}


def judge(runs):
    v = {}
    for kind in ("DEFAULT", "SHIFT_ALL"):
        m = lambda key: float(np.mean([math.inf if r["eval"][kind][key] is None else r["eval"][kind][key] for r in runs]))  # noqa: E731
        v[kind] = {k: m(k) for k in ("recall5", "precision", "center_median5", "center_p90_5", "radius_median5")}
        x = v[kind]
        x["pass"] = bool(x["recall5"] >= 0.9 and x["precision"] >= 0.9 and x["center_median5"] <= 0.12
                         and x["center_p90_5"] <= 0.35 and x["radius_median5"] <= 0.10)
    v["pass"] = v["DEFAULT"]["pass"] and v["SHIFT_ALL"]["pass"]
    return v


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--steps", type=int, default=18000)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--n-train", type=int, default=t5.N_TRAIN)
    ap.add_argument("--n-eval", type=int, default=t5.N_EVAL)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--test-ns", default=TEST_NS, help="冒烟必须换成别的命名空间（如 dirchk-a3-smoke），留出集只给正式运行")
    args = ap.parse_args()
    fh = open(t5.LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("m0-worker.lock 忙，退出", flush=True)
        return 75
    out = args.out if args.out.is_absolute() else t5.ROOT / args.out
    (out / "ckpt").mkdir(parents=True, exist_ok=True)
    logf = open(out / "log.txt", "w")

    def log(msg):
        print(msg, flush=True)
        logf.write(msg + "\n")
        logf.flush()

    t0 = time.time()
    kinds = [f"augv{j}" for j in range(t11c1b.N_VIEWS)]
    tr = build_p("dirchk-t5-train", args.n_train, t5.TRAIN_STRIDE, 1, kinds, args.workers)
    tr_frames, tr_lab, tr_clab, tr_plab = tr[0], tr[1], tr[2], tr[3]
    views = [tr_frames[k] for k in kinds]
    log(f"[data] 训练 {len(tr_lab)} × {len(kinds)} 套外观；有柱子的 patch 占 {tr_plab[..., 0].mean():.3f}，"
        f"柱心距离中位 {np.exp(np.nanmedian(tr_plab[..., 1][tr_plab[..., 0] > 0])):.2f} 米；{time.time() - t0:.0f}s")
    sets = {}
    test_ns = args.test_ns
    for ns, ks in ((t11c1c.CAL_NS, t11c1c.CAL_KINDS), (test_ns, ("DEFAULT", "SHIFT_ALL"))):
        fr, _, _, _, ag, _, _, pil, pvis = build_p(ns, args.n_eval, t5.EVAL_STRIDE, 3, list(ks), args.workers)
        sets[ns] = (fr, ag, pil, pvis)
        log(f"[data] {ns}：{len(ag)} 个样本{'（新留出集）' if ns == TEST_NS else ''}；{time.time() - t0:.0f}s")
    g_runs = json.loads((HERE / G_DIR / "results.json").read_text())["runs"]
    runs = []
    f3 = lambda x: "—" if x is None else f"{x:.3f}"  # noqa: E731
    for seed in (int(s) for s in args.seeds.split(",")):
        ck = HERE / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"
        gck = HERE / G_DIR / "ckpt" / f"detg-s{seed}.safetensors"
        grow = next(r for r in g_runs if r["seed"] == seed)
        if hashlib.sha256(gck.read_bytes()).hexdigest() != grow["gnet_sha256"]:
            raise RuntimeError(f"{G_DIR} detg-s{seed} 与登记的哈希不一致")
        net = make_pilnet(seed, ck, gck)
        g = TG.load_gnet(seed, ck, gck)
        fr0 = sets[test_ns][0]["DEFAULT"][:32]
        diff = float(np.abs(t11c1c.infer(net, fr0)[..., :6] - t11c1c.infer(g, fr0)).max())
        if diff > 1e-4:
            raise RuntimeError(f"s{seed} 柱子网络开训前原 6 通道与 T11g-b 不一致（{diff:.2e}）")
        trn = train_p(net, t5c.MultiView(views, np.random.default_rng([seed, 81])), tr_lab, tr_clab, tr_plab,
                      args.steps, args.batch, args.lr, seed, log)
        pck = out / "ckpt" / f"detp-s{seed}.safetensors"
        net.save_weights(str(pck))
        row = {"seed": seed, "train": trn, "schedule": "warmup1000+cosine", "gdir": G_DIR, "gnet_sha256": grow["gnet_sha256"],
               "detector_sha256": hashlib.sha256(ck.read_bytes()).hexdigest(),
               "pnet_sha256": hashlib.sha256(pck.read_bytes()).hexdigest(),
               "decode": {"thr": PIL_THR, "cluster_r": PCL_R, "cluster_min": PCL_MIN}, "eval": {}}
        fr, ag, pil, pvis = sets[t11c1c.CAL_NS]
        oc = np.concatenate([t11c1c.infer(net, fr[k]) for k in t11c1c.CAL_KINDS])
        ag2, pil2, pv2 = (np.concatenate([a] * len(t11c1c.CAL_KINDS)) for a in (ag, pil, pvis))
        row["sigma_p"] = fit_sigma_p(oc, ag2, pil2, pv2)
        log(f"[s{seed}] σ_p(r)：{row['sigma_p']['n_pairs']} 对；" + "，".join(
            f"{a:.1f} 米 {b:.3f}" for a, b in zip(row["sigma_p"]["centers"], row["sigma_p"]["sigma"])))
        fr, ag, pil, pvis = sets[test_ns]
        for kind in ("DEFAULT", "SHIFT_ALL"):
            e = evaluate_p(t11c1c.infer(net, fr[kind]), ag, pil, pvis)
            row["eval"][kind] = e
            log(f"[s{seed} {kind}] 柱子 精度 {e['precision']:.3f} 召回(≤5m) {e['recall5']:.3f}（{e['n_true5']}）| 柱心误差 中位 "
                f"{f3(e['center_median5'])} p90 {f3(e['center_p90_5'])} | 半径误差中位 {f3(e['radius_median5'])}")
        runs.append(row)
        (out / "results.json").write_text(json.dumps({"runs": runs, "args": vars(args) | {"out": str(args.out)}}, ensure_ascii=False, indent=1))
    v = judge(runs)
    for kind in ("DEFAULT", "SHIFT_ALL"):
        x = v[kind]
        log(f"[判定 {kind}] 召回 {x['recall5']:.3f}、精度 {x['precision']:.3f}、柱心误差 {x['center_median5']:.3f} / p90 {x['center_p90_5']:.3f}、"
            f"半径误差 {x['radius_median5']:.3f} → {'过' if x['pass'] else '不过'}")
    log(f"[判定] {'成立' if v['pass'] else '不成立'}")
    (out / "results.json").write_text(json.dumps({"runs": runs, "verdict": v, "args": vars(args) | {"out": str(args.out)}}, ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
