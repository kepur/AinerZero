"""T11c-1b（方向验证板，探索，不算证据）：视觉检测读出的修复。

在 t11c1 上改四处：
  1. 存在性损失正样本加权 10；标签改为 patch 内 ≥ 4 个圆盘像素；
  2. 每个 patch 多输出圆盘最下沿像素在 patch 内的行偏移；解码时取连通块最靠下的行，按平地几何测距
     z = 相机高 0.5 × 焦距 112 /（该行 − 地平线）；离地平线不到 2 像素时退回回归的深度；
  3. 概率超过阈值的 patch 在网格上取 4 连通块，一块一个盘；横向位置取块内按概率加权的列重心；
  4. 训练 1.8 万步。
评测同 t11c1。判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T11c-1b 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/t11c1b.py --out reports/V9-DIRECTION-CHECK/T5/t11c1b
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
import t5c  # noqa: E402,F401
import t11c1  # noqa: E402

MIN_PX = 4
POS_W = 10.0
CAM_H = 0.5
GEO_MIN = 2.0
N_VIEWS = 4


def patch_labels_b(depth, ids):
    """[14, 14, 5]：(存在 0/1, 圆盘像素数, log 深度中位, 列重心偏移, 最下沿行偏移)；无圆盘的量为 nan。"""
    d = depth.reshape(14, 16, 14, 16).transpose(0, 2, 1, 3).reshape(14, 14, 256)
    i = ids.reshape(14, 16, 14, 16).transpose(0, 2, 1, 3).reshape(14, 14, 256)
    k = np.arange(256)
    col = np.broadcast_to(k % 16, (14, 14, 256)); row = np.broadcast_to(k // 16, (14, 14, 256))
    m = i >= 100
    n = m.sum(-1)
    with np.errstate(invalid="ignore", divide="ignore"):
        logz = np.nanmedian(np.where(m, np.log(np.maximum(d, 1e-3)), np.nan), axis=-1)
        du = np.where(n > 0, ((col * m).sum(-1) / np.maximum(n, 1) - 7.5) / 16.0, np.nan)
        dv = np.where(n > 0, (np.where(m, row, -1).max(-1) + 0.5) / 16.0, np.nan)
    return np.stack([(n >= MIN_PX).astype(np.float32), n.astype(np.float32), logz, du, dv], -1).astype(np.float32)


def render_det_b(job):
    ns, ep_idx, stride, offset, kinds, *rest = job
    nd = rest[0] if rest else 6                           # 阶段 C1：盘数，缺省 6
    ep = t5.W4.generate_episode(ns, ep_idx, nd, steps=t5.STEPS)
    ts = list(range(offset, t5.STEPS, stride))
    out = {k: np.zeros((len(ts), 2, 224, 224, 3), np.uint8) for k in kinds}
    lab = np.zeros((len(ts), 14, 14, 5), np.float32)
    agent = np.zeros((len(ts), 3)); pos = np.zeros((len(ts), nd, 2)); vis = np.zeros((len(ts), nd))
    for si, t in enumerate(ts):
        for fi, tt in enumerate((t - 1, t)):
            st = ep.steps[tt]
            img, depth, ids = t5.render(st.agent, st.positions, ep.pillars, width=224, height=224, return_ids=True)
            if fi == 1:
                lab[si] = patch_labels_b(depth, ids)
                agent[si] = st.agent; pos[si] = st.positions
                vis[si] = [int((ids == 100 + j).sum()) for j in range(nd)]
            for k in kinds:
                if k == "DEFAULT":
                    out[k][si, fi] = t5.to_uint8(img)
                else:
                    im, _ = t5.render(st.agent, st.positions, ep.pillars, width=224, height=224,
                                      appearance=t5.appearance_for(k, ep_idx, t))
                    out[k][si, fi] = t5.to_uint8(im)
    return ep_idx, out, lab, agent, pos, vis


def build(ns, n, stride, offset, kinds, workers, n_disks=6):
    jobs = [(ns, i, stride, offset, tuple(kinds)) + ((n_disks,) if n_disks != 6 else ()) for i in range(n)]
    with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn")) as ex:
        res = sorted(ex.map(render_det_b, jobs), key=lambda r: r[0])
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
            self.head = nn.Linear(192, 4)

        def __call__(self, patches):
            tok, _ = self.student(patches)
            return self.head(self.norm(tok)).reshape(-1, 14, 14, 4)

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
        pos = y[..., 0]
        l_p = mx.mean(POS_W * pos * nn.softplus(-o[..., 0]) + (1 - pos) * nn.softplus(o[..., 0]))
        tot = l_p
        for ch, yc in ((1, 2), (2, 3), (3, 4)):
            m = pos * (~mx.isnan(y[..., yc])).astype(mx.float32)
            tot = tot + mx.sum(mx.abs(o[..., ch] - mx.where(m > 0, y[..., yc], 0.0)) * m) / (mx.sum(m) + 1e-6)
        return tot

    vg = nn.value_and_grad(net, loss_fn)
    t0 = time.time(); losses = []
    for s in range(steps):
        idx = rng.integers(0, len(lab), batch)
        loss, g = vg(net, mx.array(t5.to_patches(frames[idx])), mx.array(lab[idx]))
        opt.update(net, g)
        mx.eval(net.parameters(), opt.state, loss)
        losses.append(float(loss))
        if (s + 1) % 2000 == 0:
            log(f"      step {s + 1} loss {np.mean(losses[-500:]):.4f} ({time.time() - t0:.0f}s)")
    return {"train_sec": round(time.time() - t0, 1), "final_loss": float(np.mean(losses[-200:]))}


def components(mask):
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
            for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                a, b = r + dr, c + dc
                if 0 <= a < 14 and 0 <= b < 14 and mask[a, b] and not seen[a, b]:
                    seen[a, b] = True
                    stack.append((a, b))
        comps.append(comp)
    return comps


def decode_b(o, thr=0.5):
    """o: [14, 14, 4]（存在 logit、log 深度、列偏移、最下沿行偏移）→ 相对智能体的检测 [(前, 左)]。"""
    prob = 1 / (1 + np.exp(-o[..., 0]))
    out = []
    for comp in components(prob > thr):
        w = np.array([prob[r, c] for r, c in comp])
        u = float(np.sum(w * np.array([c * 16 + 8 + o[r, c, 2] * 16 for r, c in comp])) / w.sum())
        rb = max(r * 16 + float(np.clip(o[r, c, 3], 0, 1)) * 16 for r, c in comp)
        y = rb - 112.0
        if y >= GEO_MIN:
            z = CAM_H * t11c1.F_PIX / y
        else:
            z = float(np.exp(np.sum(w * np.array([o[r, c, 1] for r, c in comp])) / w.sum()))
        fwd, left = z, z * (112.0 - u) / t11c1.F_PIX
        n = math.hypot(fwd, left)
        out.append((fwd + 0.3 * fwd / n, left + 0.3 * left / n))
    return out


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
    kinds = [f"augv{j}" for j in range(N_VIEWS)]
    tr_frames, tr_lab, _, _, _ = build("dirchk-t5-train", args.n_train, t5.TRAIN_STRIDE, 1, kinds, args.workers)
    views = [tr_frames[k] for k in kinds]
    ev_kinds = ["DEFAULT", "SHIFT_ALL", "RAND"]
    ev_frames, ev_lab, ev_agent, ev_pos, ev_vis = build("dirchk-t5-eval", args.n_eval, t5.EVAL_STRIDE, 3, ev_kinds, args.workers)
    log(f"[data] 训练 {len(tr_lab)} × {N_VIEWS} 套外观，正样本 patch 占 {tr_lab[..., 0].mean():.4f}；评测 {len(ev_agent)}；{time.time() - t0:.0f}s")
    t11c1.decode = decode_b                      # 评测沿用 t11c1.evaluate，只换解码
    rows = []
    for seed in (int(s) for s in args.seeds.split(",")):
        net = make_net(seed)
        tr = train(net, t5c.MultiView(views, np.random.default_rng([seed, 77])), tr_lab, args.steps, args.batch, args.lr, seed, log)
        net.save_weights(str(out / "ckpt" / f"detb-s{seed}.safetensors"))
        res = {k: t11c1.evaluate(net, ev_frames[k], ev_agent, ev_pos, ev_vis) for k in ev_kinds}
        import mlx.core as mx
        o = np.concatenate([np.array(net(mx.array(t5.to_patches(ev_frames["DEFAULT"][i:i + 64])))) for i in range(0, len(ev_lab), 64)])
        p = (1 / (1 + np.exp(-o[..., 0]))).ravel(); yv = ev_lab[..., 0].ravel() > 0
        order = np.argsort(-p); yy = yv[order]; prec = np.cumsum(yy) / np.arange(1, len(yy) + 1)
        res["patch_ap_default"] = float((prec * yy).sum() / max(yy.sum(), 1))
        rows.append({"seed": seed, "train": tr, "eval": res})
        f3 = lambda x: "—" if x is None else f"{x:.3f}"
        log(f"[s{seed}] patch AP {res['patch_ap_default']:.3f} | " + " | ".join(
            f"{k}: 召回(≤5m) {f3(res[k]['within5']['recall'])} 精度 {f3(res[k]['precision'])} 误差中位(≤5m) {f3(res[k]['within5']['err_median'])}"
            for k in ev_kinds))
        (out / "results.json").write_text(json.dumps({"runs": rows, "args": vars(args) | {"out": str(args.out)}},
                                                     ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
