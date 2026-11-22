"""T11e-1（方向验证板，探索，不算证据）：检测器直接读出速度（离线）。

从各种子的 T11c-1b 检测器出发，输出头加 3 个通道：前帧可见、两帧间到相机的距离变化 Δr、方位变化 Δb（各帧相对各自的相机）。
原 4 个通道照搬并保留原损失，微调 6000 步。位置仍由原检测器 + T11c-1c 解码给出；读出网络只在原检测器连通块上读 Δr、Δb。
速度测量 v = [R(h_t)·p − R(h_{t−1})·polar(r − Δr, b − Δb) + 自己的位移] / DT，r 的系统偏差两项共用、一阶抵消。
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T11e-1 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/t11e1.py --out reports/V9-DIRECTION-CHECK/T5/t11e1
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

DR_SCALE, DB_SCALE = 0.05, 0.03
PV_THR = 0.5
NEAR = 3.0
V_BIN, V_MIN_PAIRS, V_FLOOR = 1.0, 20, 0.05
DT = t5.W4.DT


def wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def polar_of(agent, q):
    x0, y0, h = agent
    d = np.asarray(q, float) - np.array([x0, y0])
    return float(np.hypot(*d)), wrap(math.atan2(d[1], d[0]) - h)


def vel_labels(ids_prev, ids, agent_prev, agent, pos_prev, pos):
    """[14, 14, 3]：(前帧可见 0/1, Δr, Δb)；本 patch 没盘或前帧不可见时 Δ 为 nan。盘按 patch 内像素多数定。"""
    i = ids.reshape(14, 16, 14, 16).transpose(0, 2, 1, 3).reshape(14, 14, 256)
    counts = np.stack([(i == 100 + j).sum(-1) for j in range(6)], -1)
    maj = counts.argmax(-1)
    has = counts.sum(-1) >= t11c1b.MIN_PX
    pv = np.array([(ids_prev == 100 + j).sum() >= t11c1b.MIN_PX for j in range(6)])
    dr, db = np.zeros(6), np.zeros(6)
    for j in range(6):
        r0, b0 = polar_of(agent_prev, pos_prev[j]); r1, b1 = polar_of(agent, pos[j])
        dr[j], db[j] = r1 - r0, wrap(b1 - b0)
    out = np.full((14, 14, 3), np.nan, np.float32)
    out[..., 0] = np.where(has, pv[maj], 0.0)
    ok = has & pv[maj]
    out[..., 1] = np.where(ok, dr[maj], np.nan)
    out[..., 2] = np.where(ok, db[maj], np.nan)
    return out


def render_job(job):
    """与 t11c1b.render_det_b 相同的帧，另返回速度标签、前帧位姿与前帧盘位置。"""
    ns, ep_idx, stride, offset, kinds = job
    ep = t5.W4.generate_episode(ns, ep_idx, 6, steps=t5.STEPS)
    ts = list(range(offset, t5.STEPS, stride))
    out = {k: np.zeros((len(ts), 2, 224, 224, 3), np.uint8) for k in kinds}
    lab = np.zeros((len(ts), 14, 14, 5), np.float32)
    vlab = np.zeros((len(ts), 14, 14, 3), np.float32)
    agent = np.zeros((len(ts), 2, 3)); pos = np.zeros((len(ts), 2, 6, 2)); vis = np.zeros((len(ts), 6))
    for si, t in enumerate(ts):
        ids_prev = None
        for fi, tt in enumerate((t - 1, t)):
            st = ep.steps[tt]
            img, depth, ids = t5.render(st.agent, st.positions, ep.pillars, width=224, height=224, return_ids=True)
            agent[si, fi] = st.agent; pos[si, fi] = st.positions
            if fi == 0:
                ids_prev = ids
            else:
                lab[si] = t11c1b.patch_labels_b(depth, ids)
                vis[si] = [int((ids == 100 + j).sum()) for j in range(6)]
                vlab[si] = vel_labels(ids_prev, ids, agent[si, 0], agent[si, 1], pos[si, 0], pos[si, 1])
            for k in kinds:
                if k == "DEFAULT":
                    out[k][si, fi] = t5.to_uint8(img)
                else:
                    im, _ = t5.render(st.agent, st.positions, ep.pillars, width=224, height=224,
                                      appearance=t5.appearance_for(k, ep_idx, t))
                    out[k][si, fi] = t5.to_uint8(im)
    return ep_idx, out, lab, vlab, agent, pos, vis


def build(ns, n, stride, offset, kinds, workers):
    jobs = [(ns, i, stride, offset, tuple(kinds)) for i in range(n)]
    with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn")) as ex:
        res = sorted(ex.map(render_job, jobs), key=lambda r: r[0])
    frames = {k: np.concatenate([r[1][k] for r in res]) for k in kinds}
    return frames, *(np.concatenate([r[j] for r in res]) for j in (2, 3, 4, 5, 6))


def make_vnet(seed, ckpt):
    """原 4 通道照搬，新 3 通道从零开始。"""
    import mlx.core as mx
    import mlx.nn as nn
    base = t11c1b.make_net(seed)
    base.load_weights(str(ckpt))

    class VDet(nn.Module):
        def __init__(self):
            super().__init__()
            self.student = base.student
            self.norm = base.norm
            self.head = nn.Linear(192, 7)

        def __call__(self, patches):
            tok, _ = self.student(patches)
            return self.head(self.norm(tok)).reshape(-1, 14, 14, 7)

    net = VDet()
    net.head.weight = mx.concatenate([base.head.weight, mx.zeros((3, 192))], 0)
    net.head.bias = mx.concatenate([base.head.bias, mx.zeros((3,))], 0)
    mx.eval(net.parameters())
    return net


def train(net, frames, lab, vlab, steps, batch, lr, seed, log):
    import mlx.core as mx
    import mlx.nn as nn
    import mlx.optimizers as optim

    opt = optim.AdamW(learning_rate=lr, weight_decay=0.01)
    rng = np.random.default_rng([seed, 1101])

    def masked_l1(pred, y, m):
        return mx.sum(mx.abs(pred - mx.where(m > 0, y, 0.0)) * m) / (mx.sum(m) + 1e-6)

    def loss_fn(model, x, y, yv):
        o = model(x)
        pos = y[..., 0]
        tot = mx.mean(t11c1b.POS_W * pos * nn.softplus(-o[..., 0]) + (1 - pos) * nn.softplus(o[..., 0]))
        for ch, yc in ((1, 2), (2, 3), (3, 4)):
            tot = tot + masked_l1(o[..., ch], y[..., yc], pos * (~mx.isnan(y[..., yc])).astype(mx.float32))
        pv = yv[..., 0]
        tot = tot + mx.sum(pos * (pv * nn.softplus(-o[..., 4]) + (1 - pv) * nn.softplus(o[..., 4]))) / (mx.sum(pos) + 1e-6)
        mv = pos * (~mx.isnan(yv[..., 1])).astype(mx.float32)
        tot = tot + masked_l1(o[..., 5], yv[..., 1] / DR_SCALE, mv) + masked_l1(o[..., 6], yv[..., 2] / DB_SCALE, mv)
        return tot

    vg = nn.value_and_grad(net, loss_fn)
    t0 = time.time(); losses = []
    for s in range(steps):
        idx = rng.integers(0, len(lab), batch)
        loss, g = vg(net, mx.array(t5.to_patches(frames[idx])), mx.array(lab[idx]), mx.array(vlab[idx]))
        opt.update(net, g)
        mx.eval(net.parameters(), opt.state, loss)
        losses.append(float(loss))
        if (s + 1) % 1000 == 0:
            log(f"      step {s + 1} loss {np.mean(losses[-500:]):.4f} ({time.time() - t0:.0f}s)")
    return {"train_sec": round(time.time() - t0, 1), "final_loss": float(np.mean(losses[-200:]))}


def decode_with_comps(o4, centers, offs):
    """与 t11c1c.calibrated 相同的检测（同顺序），另返回连通块与权重。"""
    prob = 1 / (1 + np.exp(-o4[..., 0]))
    out = []
    for comp in D.components(prob > t11c1c.THR, 4):
        d = D.comp_to_det(o4, prob, comp)[0]
        r = math.hypot(*d)
        r2 = max(0.05, r + float(np.interp(r, centers, offs)))
        out.append((np.array([d[0] * r2 / r, d[1] * r2 / r]), comp, np.array([prob[a, b] for a, b in comp])))
    return out


def readout(o7, comp, w):
    """块内按原检测器概率加权读 Δr、Δb；前帧可见概率的加权均值 ≤ 0.5 时没有读数。"""
    pv = 1 / (1 + np.exp(-np.array([o7[a, b, 4] for a, b in comp])))
    if float((w * pv).sum() / w.sum()) <= PV_THR:
        return None
    dr = float((w * np.array([o7[a, b, 5] for a, b in comp])).sum() / w.sum()) * DR_SCALE
    db = float((w * np.array([o7[a, b, 6] for a, b in comp])).sum() / w.sum()) * DB_SCALE
    return dr, db


def velocity_from(p, h, h_prev, dr, db, ego_disp):
    """p：当前帧（前, 左）；h、h_prev：两帧朝向；ego_disp：自己在两帧间的世界位移。返回世界系速度。"""
    r, b = math.hypot(*p), math.atan2(p[1], p[0])
    r0, b0 = r - dr, b - db
    cur = np.array([r * math.cos(h + b), r * math.sin(h + b)])
    prev = np.array([r0 * math.cos(h_prev + b0), r0 * math.sin(h_prev + b0)])
    return (cur - prev + np.asarray(ego_disp, float)) / DT


def evaluate(o4_all, o7_all, calib, agent, pos, vis, vlab):
    """3 米内与真盘匹配的检测：单帧速度读出误差。"""
    rows = []
    n_match = 0
    for k in range(len(o4_all)):
        a0, a1 = agent[k, 0], agent[k, 1]
        ego, dist = D.ego_of(a1, pos[k, 1])
        ok = [j for j in range(6) if vis[k, j] >= t11c1.MIN_VIS]
        if not ok:
            continue
        for p, comp, w in decode_with_comps(o4_all[k], *calib):
            j = min(ok, key=lambda j: math.hypot(p[0] - ego[j, 0], p[1] - ego[j, 1]))
            if math.hypot(p[0] - ego[j, 0], p[1] - ego[j, 1]) > t11c1.MATCH or dist[j] > NEAR:
                continue
            n_match += 1
            ro = readout(o7_all[k], comp, w)
            r0, _ = polar_of(a0, pos[k, 0, j])
            pv_true = bool(np.any(vlab[k][..., 0][tuple(np.array(comp).T)] > 0.5))
            if ro is None:
                rows.append((float(dist[j]), None, None, None, pv_true))
                continue
            v = velocity_from(p, a1[2], a0[2], ro[0], ro[1], np.array(a1[:2]) - np.array(a0[:2]))
            vt = (pos[k, 1, j] - pos[k, 0, j]) / DT
            e = v - vt
            u = (pos[k, 1, j] - np.array(a1[:2])); u = u / max(np.linalg.norm(u), 1e-9)
            rows.append((float(dist[j]), float(np.linalg.norm(e)), float(abs(e @ u)),
                         float(abs(e @ np.array([-u[1], u[0]]))), pv_true))
    have = [x for x in rows if x[1] is not None]
    med = lambda x: float(np.median(x)) if len(x) else None  # noqa: E731
    out = {"n_match": n_match, "coverage": len(have) / max(n_match, 1),
           "vel_err_median": med([x[1] for x in have]), "radial_median": med([x[2] for x in have]),
           "tangential_median": med([x[3] for x in have]),
           "valid_pv_precision": float(np.mean([x[4] for x in have])) if have else None,
           "pv_recall": (sum(1 for x in have if x[4]) / max(sum(1 for x in rows if x[4]), 1)), "by_range": {}}
    for lo, hi in ((0, 1), (1, 2), (2, 3)):
        sel = [x[1] for x in have if lo <= x[0] < hi]
        out["by_range"][f"{lo}-{hi}"] = {"median": med(sel), "n": len(sel)}
    return out, have


def fit_sigma_v(have):
    """σ_v(r)：每轴 = 误差中位数 / 1.177，按真值距离 1 米分箱（≥ 20 对），下限 0.05。"""
    rs, es = np.array([x[0] for x in have]), np.array([x[1] for x in have])
    centers, sig = [], []
    for lo in np.arange(0, NEAR, V_BIN):
        m = (rs >= lo) & (rs < lo + V_BIN)
        if m.sum() >= V_MIN_PAIRS:
            centers.append(lo + V_BIN / 2); sig.append(max(V_FLOOR, float(np.median(es[m])) / 1.177))
    return centers, sig


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--steps", type=int, default=6000)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--lr", type=float, default=1e-4)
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
    tr_frames, tr_lab, tr_vlab, _, _, _ = build("dirchk-t5-train", args.n_train, t5.TRAIN_STRIDE, 1, kinds, args.workers)
    views = [tr_frames[k] for k in kinds]
    m = tr_lab[..., 0] > 0
    log(f"[data] 训练 {len(tr_lab)} × {len(kinds)} 套外观；正样本 patch 里前帧可见占 {tr_vlab[..., 0][m].mean():.3f}；"
        f"Δr 绝对值中位 {np.nanmedian(np.abs(tr_vlab[..., 1][m])):.3f}，Δb {np.nanmedian(np.abs(tr_vlab[..., 2][m])):.4f}；{time.time() - t0:.0f}s")
    sets = {}
    for ns, ks in ((t11c1c.CAL_NS, t11c1c.CAL_KINDS), (t11c1c.TEST_NS, ("DEFAULT", "SHIFT_ALL"))):
        sets[ns] = build(ns, args.n_eval, t5.EVAL_STRIDE, 3, list(ks), args.workers)
        log(f"[data] {ns}：{len(sets[ns][1])} 个样本；{time.time() - t0:.0f}s")
    cal_runs = json.loads((HERE / "t11c1c" / "results.json").read_text())["runs"]
    rows = []
    for seed in (int(s) for s in args.seeds.split(",")):
        ck = HERE / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"
        base = t11c1b.make_net(seed); base.load_weights(str(ck))
        cal = next(r["calibration"] for r in cal_runs if r["seed"] == seed)
        calib = (np.array(cal["centers"]), np.array(cal["offsets"]))
        net = make_vnet(seed, ck)
        tr = train(net, t5c.MultiView(views, np.random.default_rng([seed, 77])), tr_lab, tr_vlab,
                   args.steps, args.batch, args.lr, seed, log)
        vck = out / "ckpt" / f"detv-s{seed}.safetensors"
        net.save_weights(str(vck))
        row = {"seed": seed, "train": tr, "detector_sha256": hashlib.sha256(ck.read_bytes()).hexdigest(),
               "vnet_sha256": hashlib.sha256(vck.read_bytes()).hexdigest(), "eval": {}}
        fr, _, vl, ag, ps, vs = sets[t11c1c.CAL_NS]
        have_all = []
        for kind in t11c1c.CAL_KINDS:
            _, have = evaluate(t11c1c.infer(base, fr[kind]), t11c1c.infer(net, fr[kind]), calib, ag, ps, vs, vl)
            have_all += have
        c, s = fit_sigma_v(have_all)
        row["sigma_v"] = {"centers": c, "sigma": s, "n_pairs": len(have_all)}
        log(f"[s{seed}] σ_v(r)：{len(have_all)} 对；" + "，".join(f"{a:.1f} 米 {b:.3f}" for a, b in zip(c, s)))
        fr, _, vl, ag, ps, vs = sets[t11c1c.TEST_NS]
        for kind in ("DEFAULT", "SHIFT_ALL"):
            res, _ = evaluate(t11c1c.infer(base, fr[kind]), t11c1c.infer(net, fr[kind]), calib, ag, ps, vs, vl)
            row["eval"][kind] = res
            f3 = lambda x: "—" if x is None else f"{x:.3f}"  # noqa: E731
            log(f"[s{seed} {kind}] 3 米内 {res['n_match']} 个匹配，有读数 {res['coverage']:.3f}；速度误差中位 {f3(res['vel_err_median'])}"
                f"（径向 {f3(res['radial_median'])}、切向 {f3(res['tangential_median'])}）；"
                + "，".join(f"{k} 米 {f3(v['median'])}" for k, v in res["by_range"].items())
                + f"；有读数里前帧真可见 {f3(res['valid_pv_precision'])}，前帧可见的有读数 {res['pv_recall']:.3f}")
        rows.append(row)
        (out / "results.json").write_text(json.dumps({"runs": rows, "args": vars(args) | {"out": str(args.out)}},
                                                     ensure_ascii=False, indent=1))
    mean = lambda kind, key: float(np.mean([r["eval"][kind][key] for r in rows]))  # noqa: E731
    v = {"default_vel_err": mean("DEFAULT", "vel_err_median"), "shift_vel_err": mean("SHIFT_ALL", "vel_err_median"),
         "default_coverage": mean("DEFAULT", "coverage"), "shift_coverage": mean("SHIFT_ALL", "coverage")}
    v["pass"] = bool(v["default_vel_err"] <= 0.30 and v["shift_vel_err"] <= 0.35 and min(v["default_coverage"], v["shift_coverage"]) >= 0.6)
    log(f"[判定] DEFAULT 误差 {v['default_vel_err']:.3f}（有读数 {v['default_coverage']:.3f}），SHIFT_ALL {v['shift_vel_err']:.3f}"
        f"（有读数 {v['shift_coverage']:.3f}） → {'成立' if v['pass'] else '不成立'}")
    (out / "results.json").write_text(json.dumps({"runs": rows, "verdict": v, "args": vars(args) | {"out": str(args.out)}},
                                                 ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
