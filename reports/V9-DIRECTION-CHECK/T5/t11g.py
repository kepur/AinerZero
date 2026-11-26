"""T11g（方向验证板，探索，不算证据）：检测头直接回归盘心（离线）。

从各种子的 T11c-1b 检测器出发，输出头从 4 个通道加到 6 个：盘心到相机的 log 距离、盘心方位（patch 里像素最多、
且 ≥ 4 个像素的那个盘）。原 4 个通道的损失照旧，新增 log 距离 / 0.05、方位 / 0.05 的 L1；18000 步，学习率 2e-4，
前 1000 步线性预热。连通块仍由原检测器（T11c-1b + 阈值 10/11）给出，位置由定位网络在块内按原检测器概率加权读出，
距离校准在校准集上按 T11c-1c 的做法重拟合。判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T11g 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/t11g.py --out reports/V9-DIRECTION-CHECK/T5/t11g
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
from ainerzero.v9.experiments.s4.assign import hungarian  # noqa: E402

LR_SCALE, B_SCALE = 0.05, 0.05
WARMUP = 1000
BINS = ((0.0, 1.5), (1.5, 3.0), (3.0, 5.0))
SLOPE_OK = (0.95, 1.05)
ARMS = ("base", "base_dec", "G", "G_raw")


def center_labels(ids, agent, positions):
    """[14, 14, 2]：patch 里像素最多（且 ≥ MIN_PX）的盘的盘心 (log 距离, 方位)，相对当前相机；没有为 nan。"""
    i = ids.reshape(14, 16, 14, 16).transpose(0, 2, 1, 3).reshape(14, 14, 256)
    counts = np.stack([(i == 100 + j).sum(-1) for j in range(len(positions))], -1)
    maj = counts.argmax(-1)
    ok = counts.max(-1) >= t11c1b.MIN_PX
    x0, y0, h = agent
    rel = np.asarray(positions, float) - np.array([x0, y0])
    r = np.hypot(rel[:, 0], rel[:, 1])
    b = (np.arctan2(rel[:, 1], rel[:, 0]) - h + math.pi) % (2 * math.pi) - math.pi
    out = np.full((14, 14, 2), np.nan, np.float32)
    out[..., 0] = np.where(ok, np.log(r[maj]), np.nan)
    out[..., 1] = np.where(ok, b[maj], np.nan)
    return out


def render_job_g(job):
    """与 t11c1b.render_det_b 相同的帧与标签，另返回盘心标签。"""
    ns, ep_idx, stride, offset, kinds, *rest = job
    nd = rest[0] if rest else 6                           # 阶段 C1：盘数，缺省 6
    ep = t5.W4.generate_episode(ns, ep_idx, nd, steps=t5.STEPS)
    ts = list(range(offset, t5.STEPS, stride))
    out = {k: np.zeros((len(ts), 2, 224, 224, 3), np.uint8) for k in kinds}
    lab = np.zeros((len(ts), 14, 14, 5), np.float32)
    clab = np.zeros((len(ts), 14, 14, 2), np.float32)
    agent = np.zeros((len(ts), 3)); pos = np.zeros((len(ts), nd, 2)); vis = np.zeros((len(ts), nd))
    for si, t in enumerate(ts):
        for fi, tt in enumerate((t - 1, t)):
            st = ep.steps[tt]
            img, depth, ids = t5.render(st.agent, st.positions, ep.pillars, width=224, height=224, return_ids=True)
            if fi == 1:
                lab[si] = t11c1b.patch_labels_b(depth, ids)
                clab[si] = center_labels(ids, st.agent, st.positions)
                agent[si] = st.agent; pos[si] = st.positions
                vis[si] = [int((ids == 100 + j).sum()) for j in range(nd)]
            for k in kinds:
                if k == "DEFAULT":
                    out[k][si, fi] = t5.to_uint8(img)
                else:
                    im, _ = t5.render(st.agent, st.positions, ep.pillars, width=224, height=224,
                                      appearance=t5.appearance_for(k, ep_idx, t))
                    out[k][si, fi] = t5.to_uint8(im)
    return ep_idx, out, lab, clab, agent, pos, vis


def build_g(ns, n, stride, offset, kinds, workers, n_disks=6):
    jobs = [(ns, i, stride, offset, tuple(kinds)) + ((n_disks,) if n_disks != 6 else ()) for i in range(n)]
    with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn")) as ex:
        res = sorted(ex.map(render_job_g, jobs), key=lambda r: r[0])
    frames = {k: np.concatenate([r[1][k] for r in res]) for k in kinds}
    return frames, *(np.concatenate([r[j] for r in res]) for j in (2, 3, 4, 5, 6))


def gdet_class():
    import mlx.nn as nn

    class GDet(nn.Module):
        def __init__(self, student, norm):
            super().__init__()
            self.student = student
            self.norm = norm
            self.head = nn.Linear(192, 6)

        def __call__(self, patches):
            tok, _ = self.student(patches)
            return self.head(self.norm(tok)).reshape(-1, 14, 14, 6)
    return GDet


def make_gnet(seed, ck):
    """原 4 通道照搬，新 2 通道（log 距离、方位）从零开始。"""
    import mlx.core as mx
    base = t11c1b.make_net(seed)
    base.load_weights(str(ck))
    net = gdet_class()(base.student, base.norm)
    net.head.weight = mx.concatenate([base.head.weight, mx.zeros((2, 192))], 0)
    net.head.bias = mx.concatenate([base.head.bias, mx.zeros((2,))], 0)
    mx.eval(net.parameters())
    return net


def load_gnet(seed, ck_base, ck_g):
    net = make_gnet(seed, ck_base)
    net.load_weights(str(ck_g))
    return net


def train_g(net, frames, lab, clab, steps, batch, lr, seed, log):
    import mlx.core as mx
    import mlx.nn as nn
    import mlx.optimizers as optim

    opt = optim.AdamW(learning_rate=lambda step: lr * mx.minimum(1.0, (step + 1) / WARMUP), weight_decay=0.01)
    rng = np.random.default_rng([seed, 1126])

    def masked_l1(pred, y, m):
        return mx.sum(mx.abs(pred - mx.where(m > 0, y, 0.0)) * m) / (mx.sum(m) + 1e-6)

    def loss_fn(model, x, y, yc):
        o = model(x)
        pos = y[..., 0]
        tot = mx.mean(t11c1b.POS_W * pos * nn.softplus(-o[..., 0]) + (1 - pos) * nn.softplus(o[..., 0]))
        for ch, c in ((1, 2), (2, 3), (3, 4)):
            tot = tot + masked_l1(o[..., ch], y[..., c], pos * (~mx.isnan(y[..., c])).astype(mx.float32))
        m = pos * (~mx.isnan(yc[..., 0])).astype(mx.float32)
        tot = tot + masked_l1(o[..., 4] / LR_SCALE, yc[..., 0] / LR_SCALE, m) + masked_l1(o[..., 5] / B_SCALE, yc[..., 1] / B_SCALE, m)
        return tot

    vg = nn.value_and_grad(net, loss_fn)
    t0 = time.time(); losses = []
    for s in range(steps):
        idx = rng.integers(0, len(lab), batch)
        loss, g = vg(net, mx.array(t5.to_patches(frames[idx])), mx.array(lab[idx]), mx.array(clab[idx]))
        opt.update(net, g)
        mx.eval(net.parameters(), opt.state, loss)
        losses.append(float(loss))
        if (s + 1) % 1000 == 0:
            log(f"      step {s + 1} loss {np.mean(losses[-500:]):.4f} ({time.time() - t0:.0f}s)")
    return {"train_sec": round(time.time() - t0, 1), "final_loss": float(np.mean(losses[-200:]))}


def comps_of(o_base):
    prob = 1 / (1 + np.exp(-o_base[..., 0]))
    return prob, D.components(prob > t11c1c.THR, 4)


def raw_G(o_base, o6):
    """原检测器的连通块；位置 = 定位网络块内按原检测器概率加权的 (log 距离, 方位)。"""
    prob, comps = comps_of(o_base)
    out = []
    for comp in comps:
        ij = tuple(np.array(comp).T)
        w = prob[ij]
        lr = float((w * o6[..., 4][ij]).sum() / w.sum()); b = float((w * o6[..., 5][ij]).sum() / w.sum())
        r = math.exp(lr)
        out.append((np.array([r * math.cos(b), r * math.sin(b)]), len(comp)))
    return out


def raw_base_dec(o_base):
    """现状的平地几何解码，但接地行取块内最低一排 patch 的加权平均，不取最大值。"""
    prob, comps = comps_of(o_base)
    out = []
    for comp in comps:
        w = np.array([prob[r, c] for r, c in comp])
        u = float(np.sum(w * np.array([c * 16 + 8 + o_base[r, c, 2] * 16 for r, c in comp])) / w.sum())
        rmax = max(r for r, _ in comp)
        bot = [(r, c) for r, c in comp if r == rmax]
        wb = np.array([prob[r, c] for r, c in bot])
        rb = float(np.sum(wb * np.array([r * 16 + float(np.clip(o_base[r, c, 3], 0, 1)) * 16 for r, c in bot])) / wb.sum())
        y = rb - 112.0
        if y >= t11c1b.GEO_MIN:
            z = t11c1b.CAM_H * t11c1.F_PIX / y
        else:
            z = float(np.exp(np.sum(w * np.array([o_base[r, c, 1] for r, c in comp])) / w.sum()))
        fwd, left = z, z * (112.0 - u) / t11c1.F_PIX
        n = math.hypot(fwd, left)
        out.append((np.array([fwd + 0.3 * fwd / n, left + 0.3 * left / n]), len(comp)))
    return out


def fit_calib(raw_all, agent, pos, vis):
    """同 t11c1c.fit_calibration：检测原始距离按 0.5 米分箱（≥ 20 对），取 (真值距离 − 原始距离) 的中位数。"""
    pairs = []
    for k, dets in enumerate(raw_all):
        ego, dist = D.ego_of(agent[k], pos[k])
        ok = [j for j in range(vis.shape[1]) if vis[k, j] >= t11c1.MIN_VIS and dist[j] <= 7.5]
        if not ok:
            continue
        for d, _ in dets:
            j = min(ok, key=lambda j: math.hypot(d[0] - ego[j, 0], d[1] - ego[j, 1]))
            if math.hypot(d[0] - ego[j, 0], d[1] - ego[j, 1]) <= t11c1c.PAIR_MAX:
                pairs.append((math.hypot(*d), float(dist[j])))
    pairs = np.array(pairs)
    edges = np.arange(0, 8.0 + t11c1c.BIN, t11c1c.BIN)
    centers, offs = [], []
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (pairs[:, 0] >= lo) & (pairs[:, 0] < hi)
        if m.sum() >= t11c1c.MIN_PAIRS:
            centers.append((lo + hi) / 2); offs.append(float(np.median(pairs[m, 1] - pairs[m, 0])))
    return {"centers": centers, "offsets": offs, "n_pairs": int(len(pairs))}


def apply_calib(dets, cal):
    if cal is None:
        return dets
    c, o = np.array(cal["centers"]), np.array(cal["offsets"])
    out = []
    for d, n in dets:
        r = math.hypot(*d)
        r2 = max(0.05, r + float(np.interp(r, c, o)))
        out.append((d * r2 / r, n))
    return out


def evaluate(dets_all, agent, pos, vis):
    """口径同 T11c-1c（D.score：精度、5 米内召回、误差中位数），另报按真值距离分档的误差和距离回归斜率。"""
    sc = D.score([[(tuple(d), n, 0.0) for d, n in dets] for dets in dets_all], agent, pos, vis, None)
    rows = []
    for k, dets in enumerate(dets_all):
        ego, dist = D.ego_of(agent[k], pos[k])
        true_idx = [j for j in range(vis.shape[1]) if vis[k, j] >= t11c1.MIN_VIS and dist[j] <= 7]
        keep = [d for d, _ in dets if math.hypot(*d) <= 7.5]
        if not keep or not true_idx:
            continue
        cost = np.array([[math.hypot(d[0] - ego[j, 0], d[1] - ego[j, 1]) for j in true_idx] for d in keep])
        for r, c in hungarian(cost):
            if cost[r, c] <= t11c1.MATCH:
                j = true_idx[c]
                rows.append((float(dist[j]), float(math.hypot(*keep[r])), float(cost[r, c])))
    rows = np.array(rows).reshape(-1, 3)
    out = {"precision": sc["precision"], "recall5": sc["recall5"], "err5_median": sc["err5_median"], "by_range": {}}
    for lo, hi in BINS:
        m = (rows[:, 0] >= lo) & (rows[:, 0] < hi)
        out["by_range"][f"{lo}-{hi}"] = {"n": int(m.sum()), "median": float(np.median(rows[m, 2])) if m.any() else None}
    m = (rows[:, 0] >= 0.5) & (rows[:, 0] < 5.0)
    A = np.stack([rows[m, 0], np.ones(m.sum())], 1)
    out["range_slope"] = float(np.linalg.lstsq(A, rows[m, 1], rcond=None)[0][0])
    return out


def judge(runs):
    mean = lambda kind, arm, key: float(np.mean([math.inf if r["eval"][kind][arm][key] is None else r["eval"][kind][arm][key] for r in runs]))  # noqa: E731
    val = lambda x: math.inf if x is None else x  # noqa: E731   （某档没有配对时按不成立算）
    bins = {b: float(np.mean([val(r["eval"]["DEFAULT"]["G"]["by_range"][b]["median"]) for r in runs])) for b in (f"{lo}-{hi}" for lo, hi in BINS)}
    base_bins = {b: float(np.mean([val(r["eval"]["DEFAULT"]["base"]["by_range"][b]["median"]) for r in runs])) for b in bins}
    v = {"err5": mean("DEFAULT", "G", "err5_median"), "bins": bins, "base_bins": base_bins,
         "recall": mean("DEFAULT", "G", "recall5"), "precision": mean("DEFAULT", "G", "precision"),
         "base_recall": mean("DEFAULT", "base", "recall5"), "base_precision": mean("DEFAULT", "base", "precision"),
         "shift_err5": mean("SHIFT_ALL", "G", "err5_median"), "shift_recall": mean("SHIFT_ALL", "G", "recall5"),
         "slopes": {f"s{r['seed']} {kind}": r["eval"][kind]["G"]["range_slope"] for r in runs for kind in ("DEFAULT", "SHIFT_ALL")}}
    v["c1"] = v["err5"] <= 0.09
    v["c2"] = all(bins[b] <= 0.55 * base_bins[b] for b in bins)
    v["c3"] = v["recall"] >= v["base_recall"] - 0.02 and v["precision"] >= v["base_precision"] - 0.02
    v["c4"] = v["shift_err5"] <= 1.2 * v["err5"] and v["shift_recall"] >= 0.9 * v["recall"]
    v["c5"] = all(SLOPE_OK[0] <= s <= SLOPE_OK[1] for s in v["slopes"].values())
    v["pass"] = bool(v["c1"] and v["c2"] and v["c3"] and v["c4"] and v["c5"])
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
    tr_frames, tr_lab, tr_clab, _, _, _ = build_g("dirchk-t5-train", args.n_train, t5.TRAIN_STRIDE, 1, kinds, args.workers)
    views = [tr_frames[k] for k in kinds]
    m = tr_lab[..., 0] > 0
    log(f"[data] 训练 {len(tr_lab)} × {len(kinds)} 套外观；正样本 patch 里有盘心标签 {np.isfinite(tr_clab[..., 0][m]).mean():.3f}，"
        f"盘心距离中位 {np.exp(np.nanmedian(tr_clab[..., 0][m])):.2f} 米；{time.time() - t0:.0f}s")
    sets = {}
    for ns, ks in ((t11c1c.CAL_NS, t11c1c.CAL_KINDS), (t11c1c.TEST_NS, ("DEFAULT", "SHIFT_ALL"))):
        fr, _, _, ag, ps, vs = build_g(ns, args.n_eval, t5.EVAL_STRIDE, 3, list(ks), args.workers)
        sets[ns] = (fr, ag, ps, vs)
        log(f"[data] {ns}：{len(ag)} 个样本；{time.time() - t0:.0f}s")
    cal_runs = json.loads((HERE / "t11c1c" / "results.json").read_text())["runs"]
    runs = []
    f3 = lambda x: "—" if x is None else f"{x:.3f}"  # noqa: E731
    for seed in (int(s) for s in args.seeds.split(",")):
        ck = HERE / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"
        base = t11c1b.make_net(seed); base.load_weights(str(ck))
        cal_base = next(r["calibration"] for r in cal_runs if r["seed"] == seed)
        net = make_gnet(seed, ck)
        fr0 = sets[t11c1c.TEST_NS][0]["DEFAULT"][:32]
        diff = float(np.abs(t11c1c.infer(net, fr0)[..., :4] - t11c1c.infer(base, fr0)).max())
        if diff > 1e-4:
            raise RuntimeError(f"s{seed} 定位网络开训前原 4 通道与 T11c-1b 不一致（{diff:.2e}）")
        tr = train_g(net, t5c.MultiView(views, np.random.default_rng([seed, 79])), tr_lab, tr_clab,
                     args.steps, args.batch, args.lr, seed, log)
        gck = out / "ckpt" / f"detg-s{seed}.safetensors"
        net.save_weights(str(gck))
        row = {"seed": seed, "train": tr, "warmup": WARMUP, "scales": {"logr": LR_SCALE, "b": B_SCALE},
               "detector_sha256": hashlib.sha256(ck.read_bytes()).hexdigest(),
               "gnet_sha256": hashlib.sha256(gck.read_bytes()).hexdigest(), "calibration": {}, "eval": {}}
        fr, ag, ps, vs = sets[t11c1c.CAL_NS]
        raws = {"base_dec": [], "G": []}
        for kind in t11c1c.CAL_KINDS:
            ob, og = t11c1c.infer(base, fr[kind]), t11c1c.infer(net, fr[kind])
            raws["base_dec"] += [raw_base_dec(ob[k]) for k in range(len(ob))]
            raws["G"] += [raw_G(ob[k], og[k]) for k in range(len(ob))]
        ag2, ps2, vs2 = (np.concatenate([a] * len(t11c1c.CAL_KINDS)) for a in (ag, ps, vs))
        for arm in ("base_dec", "G"):
            row["calibration"][arm] = fit_calib(raws[arm], ag2, ps2, vs2)
        log(f"[s{seed}] 距离校准：" + "；".join(
            f"{arm} {c['n_pairs']} 对，偏移 " + ",".join(f"{x:+.2f}" for x in c["offsets"]) for arm, c in row["calibration"].items()))
        fr, ag, ps, vs = sets[t11c1c.TEST_NS]
        for kind in ("DEFAULT", "SHIFT_ALL"):
            ob, og = t11c1c.infer(base, fr[kind]), t11c1c.infer(net, fr[kind])
            dets = {"base": [[(np.array(d[0]), 0) for d in t11c1c.calibrated(ob[k], np.array(cal_base["centers"]),
                                                                              np.array(cal_base["offsets"]))] for k in range(len(ob))],
                    "base_dec": [apply_calib(raw_base_dec(ob[k]), row["calibration"]["base_dec"]) for k in range(len(ob))],
                    "G": [apply_calib(raw_G(ob[k], og[k]), row["calibration"]["G"]) for k in range(len(ob))],
                    "G_raw": [raw_G(ob[k], og[k]) for k in range(len(ob))]}
            row["eval"][kind] = {arm: evaluate(dets[arm], ag, ps, vs) for arm in ARMS}
            for arm in ARMS:
                e = row["eval"][kind][arm]
                log(f"[s{seed} {kind} {arm:8s}] 精度 {e['precision']:.3f} 召回(≤5m) {e['recall5']:.3f} 误差中位(≤5m) {f3(e['err5_median'])} | "
                    + "，".join(f"{b} 米 {f3(x['median'])}" for b, x in e["by_range"].items()) + f" | 距离斜率 {e['range_slope']:.3f}")
        runs.append(row)
        (out / "results.json").write_text(json.dumps({"runs": runs, "args": vars(args) | {"out": str(args.out)}},
                                                     ensure_ascii=False, indent=1))
    v = judge(runs)
    log(f"[判定] 5 米内误差 {v['err5']:.3f}（≤ 0.09：{v['c1']}）；分档 " + "，".join(
        f"{b} {v['bins'][b]:.3f}/{v['base_bins'][b]:.3f}" for b in v["bins"]) + f"（≤ 0.55 倍：{v['c2']}）；召回 {v['recall']:.3f}/{v['base_recall']:.3f}，"
        f"精度 {v['precision']:.3f}/{v['base_precision']:.3f}（{v['c3']}）；全换误差 {v['shift_err5']:.3f}、召回 {v['shift_recall']:.3f}（{v['c4']}）；"
        f"距离斜率 " + "，".join(f"{k} {s:.3f}" for k, s in v["slopes"].items()) + f"（{v['c5']}） → {'成立' if v['pass'] else '不成立'}")
    (out / "results.json").write_text(json.dumps({"runs": runs, "verdict": v, "args": vars(args) | {"out": str(args.out)}},
                                                 ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
