"""T3（方向验证板，探索，不算证据）：潜空间预测目标对下游有没有用（方向 6），放在视觉前端上检验。

沿用 T5c 的数据（每个训练样本 4 套外观）与学生编码器（两帧小 ViT）。先无标签预训练，再用 10% 的标签微调占据读出：
  jepa  遮掉一半 token；可见 token 经编码器、再经两层小预测器，预测目标编码器（编码器的滑动平均）在被遮位置上的特征；
        编码器的平均特征上加 SIGReg
  mae   同样遮一半，预测被遮 token 的像素（按 patch 归一化）
  none  不预训练
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T3 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/t3.py --out reports/V9-DIRECTION-CHECK/T5/t3
"""
from __future__ import annotations

import argparse
import fcntl
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np  # noqa: E402

import t5  # noqa: E402
import t5c  # noqa: E402,F401  （模块顶层给 t5.appearance_for 打补丁，spawn 的工作进程同样生效）

N_VIEWS = 4
ARMS = ("none", "jepa", "mae")
MASK_FRAC = 0.5
SIGREG_W = 0.1
EMA = 0.996


def build_pretrainer(student, kind, seed):
    import mlx.core as mx
    import mlx.nn as nn
    from ainerzero.v9.experiments.s5.student import Student, TransformerBlock

    class Pre(nn.Module):
        def __init__(self):
            super().__init__()
            self.student = student
            self.mask_token = mx.zeros((1, 1, 192))
            self.pos = mx.random.normal((196, 192)) * 0.02
            self.blocks = [TransformerBlock(192, 3) for _ in range(2)]
            self.norm = nn.LayerNorm(192)
            self.head = nn.Linear(192, 192 if kind == "jepa" else 1536)

        def predict(self, patches, keep):
            ctx, _ = self.student(patches, keep=keep)
            k = keep[..., None]
            x = mx.where(k, ctx, mx.broadcast_to(self.mask_token, ctx.shape)) + self.pos
            for b in self.blocks:
                x = b(x)
            return ctx, self.head(self.norm(x))

    mx.random.seed(seed + 1000)
    pre = Pre()
    target = None
    if kind == "jepa":
        target = Student(d=192, depth=6, heads=3, num_tokens=196)
        target.update(student.parameters())
        target.freeze()
    mx.eval(pre.parameters())
    return pre, target


def pretrain(net, frames, kind, steps, batch, lr, seed, log):
    import mlx.core as mx
    import mlx.nn as nn
    import mlx.optimizers as optim
    from mlx.utils import tree_flatten, tree_unflatten

    from ainerzero.v9.mini.model import random_directions, sigreg

    pre, target = build_pretrainer(net.student, kind, seed)
    opt = optim.AdamW(learning_rate=lr, weight_decay=0.05)
    rng = np.random.default_rng([seed, 31])
    n = len(frames)

    def loss_fn(model, x, keep, tgt, dirs):
        ctx, pred = model.predict(x, keep)
        m = (~keep).astype(mx.float32)[..., None]
        if kind == "jepa":
            err = ((pred - tgt) ** 2) * m
            pooled = (ctx * (1 - m)).sum(1) / mx.maximum((1 - m).sum(1), 1.0)
            return err.sum() / (m.sum() * 192) + SIGREG_W * sigreg(pooled, dirs)
        err = ((pred - tgt) ** 2) * m
        return err.sum() / (m.sum() * 1536)

    vg = nn.value_and_grad(pre, loss_fn)
    t0 = time.time()
    losses = []
    for s in range(steps):
        idx = rng.integers(0, n, batch)
        xp = t5.to_patches(frames[idx])
        keep_np = np.zeros((batch, 196), bool)
        for b in range(batch):
            keep_np[b, rng.permutation(196)[: int(196 * (1 - MASK_FRAC))]] = True
        x, keep = mx.array(xp), mx.array(keep_np)
        if kind == "jepa":
            tok, _ = target(x)
            tgt = mx.stop_gradient(mx.fast.layer_norm(tok, None, None, 1e-6))
        else:
            mu = xp.mean(-1, keepdims=True); sd = xp.std(-1, keepdims=True) + 1e-6
            tgt = mx.array((xp - mu) / sd)
        dirs = random_directions(rng, 64, 192)
        loss, g = vg(pre, x, keep, tgt, dirs)
        opt.update(pre, g)
        mx.eval(pre.parameters(), opt.state, loss)
        if kind == "jepa":
            a, b = dict(tree_flatten(net.student.parameters())), dict(tree_flatten(target.parameters()))
            target.update(tree_unflatten([(k, EMA * b[k] + (1 - EMA) * a[k]) for k in a]))
            mx.eval(target.parameters())
        losses.append(float(loss))
        if not np.isfinite(losses[-1]):
            raise FloatingPointError(f"{kind} seed {seed}: non-finite pretrain loss at {s}")
        if (s + 1) % 1000 == 0:
            log(f"      pretrain {kind} step {s + 1} loss {np.mean(losses[-200:]):.4f} ({time.time() - t0:.0f}s)")
    return {"pretrain_sec": round(time.time() - t0, 1), "final_loss": float(np.mean(losses[-200:]))}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--pre-steps", type=int, default=4000)
    ap.add_argument("--ft-steps", type=int, default=3000)
    ap.add_argument("--label-frac", type=float, default=0.1)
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
    out.mkdir(parents=True, exist_ok=True)
    logf = open(out / "log.txt", "w")

    def log(msg):
        print(msg, flush=True)
        logf.write(msg + "\n")
        logf.flush()

    t0 = time.time()
    kinds = [f"augv{j}" for j in range(N_VIEWS)]
    tr_frames, tr_occ, tr_logd, tr_sky = t5.build("dirchk-t5-train", args.n_train, t5.TRAIN_STRIDE, 1, kinds, args.workers)
    views = [tr_frames[k] for k in kinds]
    log(f"[data] 训练 {len(tr_occ)} 个样本 × {N_VIEWS} 套外观，{time.time() - t0:.0f}s")
    eval_kinds = ["DEFAULT", "SHIFT_BG", "SHIFT_ALL", "RAND"]
    ev_frames, ev_occ, _, _ = t5.build("dirchk-t5-eval", args.n_eval, t5.EVAL_STRIDE, 3, eval_kinds, args.workers)
    p = float(ev_occ.mean())
    rows = []
    for seed in (int(s) for s in args.seeds.split(",")):
        sub = np.sort(np.random.default_rng([seed, 41]).permutation(len(tr_occ))[: int(round(args.label_frac * len(tr_occ)))])
        for arm in args.arms.split(","):
            log(f"[s{seed} {arm}] 标签 {len(sub)} 个")
            net = t5.make_model(seed)
            pre = None
            if arm != "none":
                pre = pretrain(net, t5c.MultiView(views, np.random.default_rng([seed, 5])), arm, args.pre_steps,
                               args.batch, args.lr, seed, log)
            ft = t5.train(net, t5c.MultiView([v[sub] for v in views], np.random.default_rng([seed, 77])),
                          tr_occ[sub], tr_logd[sub], tr_sky[sub], args.ft_steps, args.batch, args.lr, seed, log)
            res = {k: t5.score(t5.predict(net, ev_frames[k]), ev_occ) for k in eval_kinds}
            base = res["DEFAULT"]["ap"]
            for k in eval_kinds:
                res[k]["rho"] = (res[k]["ap"] - p) / (base - p) if base > p else None
            log(f"   AP " + " | ".join(f"{k}={res[k]['ap']:.3f}" for k in eval_kinds) +
                f"   ρ SHIFT_ALL={res['SHIFT_ALL']['rho']:.2f}")
            rows.append({"seed": seed, "arm": arm, "n_labels": int(len(sub)), "pretrain": pre, "finetune": ft, "eval": res})
            (out / "results.json").write_text(json.dumps({"p_eval": p, "runs": rows, "args": vars(args) | {"out": str(args.out)}},
                                                         ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
