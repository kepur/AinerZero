"""T11c-1（方向验证板，探索，不算证据）：视觉前端给出可定位的检测（集成 I2 第三步前半）。

沿用 T5c 的数据与学生（两帧小 ViT，每个训练样本 4 套随机外观，9000 步），读出头换成逐 patch 检测头：
  有没有圆盘（圆盘像素占比 ≥ 0.2）、圆盘像素的光轴深度（取对数）、圆盘像素重心在 patch 内的横向偏移。
解码：概率 > 0.5 的 patch 按焦距换成相对智能体的平面坐标，沿视线加盘半径 0.3，相距 0.6 以内聚成一个检测。
评测：与可见像素 ≥ 20、7 米以内的真盘做匈牙利匹配（1.0 以内算匹配），报召回、精度、定位误差（分 0–3、3–5、5–7 米）。
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T11c-1 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/t11c1.py --out reports/V9-DIRECTION-CHECK/T5/t11c1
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

sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np  # noqa: E402

import t5  # noqa: E402
import t5c  # noqa: E402  （给 t5.appearance_for 打补丁，spawn 的工作进程同样生效）

N_VIEWS = 4
F_PIX = 112.0                 # 224 宽、水平视场 90°
PRES = 0.2
MIN_VIS = 20
MATCH = 1.0
CLUSTER = 0.6
BANDS = ((0, 3), (3, 5), (5, 7))


def patch_labels(depth, ids):
    """逐 patch：[14, 14, 3] = (圆盘像素占比, 圆盘像素深度的对数（无则 nan）, 重心横向偏移（patch 宽为 1）)。"""
    d = depth.reshape(14, 16, 14, 16).transpose(0, 2, 1, 3).reshape(14, 14, 256)
    i = ids.reshape(14, 16, 14, 16).transpose(0, 2, 1, 3).reshape(14, 14, 256)
    col = np.broadcast_to(np.tile(np.arange(16), 16), (14, 14, 256))
    m = i >= 100
    n = m.sum(-1)
    frac = n / 256.0
    with np.errstate(invalid="ignore", divide="ignore"):
        logz = np.nanmedian(np.where(m, np.log(np.maximum(d, 1e-3)), np.nan), axis=-1)
        du = np.where(n > 0, ((col * m).sum(-1) / np.maximum(n, 1) - 7.5) / 16.0, np.nan)
    return np.stack([frac, logz, du], -1).astype(np.float32)


def render_det(job):
    ns, ep_idx, stride, offset, kinds = job
    ep = t5.W4.generate_episode(ns, ep_idx, 6, steps=t5.STEPS)
    ts = list(range(offset, t5.STEPS, stride))
    out = {k: np.zeros((len(ts), 2, 224, 224, 3), np.uint8) for k in kinds}
    lab = np.zeros((len(ts), 14, 14, 3), np.float32)
    agent = np.zeros((len(ts), 3)); pos = np.zeros((len(ts), 6, 2)); vis = np.zeros((len(ts), 6))
    for si, t in enumerate(ts):
        for fi, tt in enumerate((t - 1, t)):
            st = ep.steps[tt]
            img, depth, ids = t5.render(st.agent, st.positions, ep.pillars, width=224, height=224, return_ids=True)
            if fi == 1:
                lab[si] = patch_labels(depth, ids)
                agent[si] = st.agent; pos[si] = st.positions
                vis[si] = [int((ids == 100 + j).sum()) for j in range(6)]
            for k in kinds:
                if k == "DEFAULT":
                    out[k][si, fi] = t5.to_uint8(img)
                else:
                    im, _ = t5.render(st.agent, st.positions, ep.pillars, width=224, height=224,
                                      appearance=t5.appearance_for(k, ep_idx, t))
                    out[k][si, fi] = t5.to_uint8(im)
    return ep_idx, out, lab, agent, pos, vis


def build(ns, n, stride, offset, kinds, workers):
    jobs = [(ns, i, stride, offset, tuple(kinds)) for i in range(n)]
    with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn")) as ex:
        res = sorted(ex.map(render_det, jobs), key=lambda r: r[0])
    frames = {k: np.concatenate([r[1][k] for r in res]) for k in kinds}
    return frames, *(np.concatenate([r[j] for r in res]) for j in (2, 3, 4, 5))


def make_net(seed):
    import mlx.core as mx
    import mlx.nn as nn
    from ainerzero.v9.experiments.s5.student import Student

    class Det(nn.Module):
        def __init__(self):
            super().__init__()
            self.student = Student(d=192, depth=6, heads=3, num_tokens=196)
            self.norm = nn.LayerNorm(192)
            self.head = nn.Linear(192, 3)

        def __call__(self, patches):
            tok, _ = self.student(patches)
            return self.head(self.norm(tok)).reshape(-1, 14, 14, 3)

    mx.random.seed(seed)
    net = Det()
    mx.eval(net.parameters())
    return net


def train(net, frames, lab, steps, batch, lr, seed, log):
    import mlx.core as mx
    import mlx.nn as nn
    import mlx.optimizers as optim

    opt = optim.AdamW(learning_rate=lr, weight_decay=0.01)
    rng = np.random.default_rng(seed)

    def loss_fn(model, x, y):
        o = model(x)
        pres = (y[..., 0] >= PRES).astype(mx.float32)
        l_p = nn.losses.binary_cross_entropy(o[..., 0], pres, with_logits=True, reduction="mean")
        m = pres * (~mx.isnan(y[..., 1])).astype(mx.float32)
        l_z = mx.sum(mx.abs(o[..., 1] - mx.where(m > 0, y[..., 1], 0.0)) * m) / (mx.sum(m) + 1e-6)
        l_u = mx.sum(mx.abs(o[..., 2] - mx.where(m > 0, y[..., 2], 0.0)) * m) / (mx.sum(m) + 1e-6)
        return l_p + l_z + l_u

    vg = nn.value_and_grad(net, loss_fn)
    t0 = time.time(); losses = []
    for s in range(steps):
        idx = rng.integers(0, len(lab), batch)
        loss, g = vg(net, mx.array(t5.to_patches(frames[idx])), mx.array(lab[idx]))
        opt.update(net, g)
        mx.eval(net.parameters(), opt.state, loss)
        losses.append(float(loss))
        if (s + 1) % 1000 == 0:
            log(f"      step {s + 1} loss {np.mean(losses[-500:]):.4f} ({time.time() - t0:.0f}s)")
    return {"train_sec": round(time.time() - t0, 1), "final_loss": float(np.mean(losses[-200:]))}


def decode(o):
    """o: [14, 14, 3] 网络输出 → 相对智能体的检测 [(前, 左)]。"""
    prob = 1 / (1 + np.exp(-o[..., 0]))
    pts = []
    for r, c in zip(*np.nonzero(prob > 0.5)):
        z = float(np.exp(o[r, c, 1]))
        u = c * 16 + 8 + float(o[r, c, 2]) * 16
        fwd, left = z, z * (112.0 - u) / F_PIX
        n = math.hypot(fwd, left)
        pts.append((prob[r, c], fwd + 0.3 * fwd / n, left + 0.3 * left / n))
    pts.sort(reverse=True)
    clusters = []
    for _, x, y in pts:
        for cl in clusters:
            mx_, my_ = np.mean(cl, 0)
            if math.hypot(x - mx_, y - my_) < CLUSTER:
                cl.append((x, y)); break
        else:
            clusters.append([(x, y)])
    return [tuple(np.mean(cl, 0)) for cl in clusters]


def evaluate(net, frames, agent, pos, vis):
    import mlx.core as mx
    from ainerzero.v9.experiments.s4.assign import hungarian
    outs = []
    for i in range(0, len(frames), 64):
        outs.append(np.array(net(mx.array(t5.to_patches(frames[i:i + 64])))))
    out = np.concatenate(outs)
    stats = {b: {"tp": 0, "n_true": 0, "err": []} for b in BANDS}
    n_det = n_tp_all = 0
    for k in range(len(out)):
        x0, y0, h = agent[k]
        rel = pos[k] - np.array([x0, y0])
        ang = np.arctan2(rel[:, 1], rel[:, 0]) - h
        dist = np.linalg.norm(rel, axis=-1)
        ego = np.stack([dist * np.cos(ang), dist * np.sin(ang)], -1)
        true_idx = [j for j in range(6) if vis[k, j] >= MIN_VIS and dist[j] <= 7]
        dets = [d for d in decode(out[k]) if math.hypot(*d) <= 7.5]
        n_det += len(dets)
        matched = {}
        if dets and true_idx:
            cost = np.array([[math.hypot(d[0] - ego[j, 0], d[1] - ego[j, 1]) for j in true_idx] for d in dets])
            for r, c in hungarian(cost):
                if cost[r, c] <= MATCH:
                    matched[true_idx[c]] = cost[r, c]
        n_tp_all += len(matched)
        for j in true_idx:
            for b in BANDS:
                if b[0] <= dist[j] < b[1] or (b == BANDS[-1] and dist[j] == b[1]):
                    stats[b]["n_true"] += 1
                    if j in matched:
                        stats[b]["tp"] += 1
                        stats[b]["err"].append(matched[j])
    res = {"precision": n_tp_all / max(n_det, 1), "n_det": n_det}
    for b in BANDS:
        s = stats[b]
        res[f"{b[0]}-{b[1]}"] = {"recall": s["tp"] / max(s["n_true"], 1), "n_true": s["n_true"],
                                 "err_median": float(np.median(s["err"])) if s["err"] else None,
                                 "err_mean": float(np.mean(s["err"])) if s["err"] else None}
    tp5 = sum(stats[b]["tp"] for b in BANDS[:2]); nt5 = sum(stats[b]["n_true"] for b in BANDS[:2])
    e5 = stats[BANDS[0]]["err"] + stats[BANDS[1]]["err"]
    res["within5"] = {"recall": tp5 / max(nt5, 1), "err_median": float(np.median(e5)) if e5 else None}
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--steps", type=int, default=9000)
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
    kinds = [f"augv{j}" for j in range(N_VIEWS)]
    tr_frames, tr_lab, _, _, _ = build("dirchk-t5-train", args.n_train, t5.TRAIN_STRIDE, 1, kinds, args.workers)
    views = [tr_frames[k] for k in kinds]
    ev_kinds = ["DEFAULT", "SHIFT_ALL", "RAND"]
    ev_frames, _, ev_agent, ev_pos, ev_vis = build("dirchk-t5-eval", args.n_eval, t5.EVAL_STRIDE, 3, ev_kinds, args.workers)
    log(f"[data] 训练 {len(tr_lab)} × {N_VIEWS} 套外观，有圆盘的 patch 占 {(tr_lab[..., 0] >= PRES).mean():.4f}；"
        f"评测 {len(ev_agent)}，可见盘 {(ev_vis >= MIN_VIS).sum()}；{time.time() - t0:.0f}s")
    rows = []
    for seed in (int(s) for s in args.seeds.split(",")):
        net = make_net(seed)
        tr = train(net, t5c.MultiView(views, np.random.default_rng([seed, 77])), tr_lab, args.steps, args.batch, args.lr, seed, log)
        net.save_weights(str(out / "ckpt" / f"det-s{seed}.safetensors"))
        res = {k: evaluate(net, ev_frames[k], ev_agent, ev_pos, ev_vis) for k in ev_kinds}
        rows.append({"seed": seed, "train": tr, "eval": res})
        f3 = lambda x: "—" if x is None else f"{x:.3f}"
        log(f"[s{seed}] " + " | ".join(
            f"{k}: 召回(≤5m) {f3(res[k]['within5']['recall'])} 精度 {f3(res[k]['precision'])} 误差中位(≤5m) {f3(res[k]['within5']['err_median'])}"
            for k in ev_kinds))
        (out / "results.json").write_text(json.dumps({"runs": rows, "args": vars(args) | {"out": str(args.out)}},
                                                     ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
