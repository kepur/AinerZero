"""阶段 C1-e 修复（方向验证板，探索，不算证据）：在 6 个和 12 个盘混合的画面上续训连通块网络（T11c-1b-c1）。

C1-e 诊断（BOARD「阶段 C1-e 诊断」）查出种子 1 的检测链差在连通块网络这一段（同一个盘出两个块）。三个种子同一做法：
从各种子的 T11c-1b 权重（T5/t11c1b/ckpt/detb-s{seed}）接着训 18000 步，批 32，学习率 2e-4，前 1000 步线性预热，之后余弦退到 0；
损失同 T11c-1b（t11c1b.train 的损失，只加学习率日程）。数据：dirchk-t5-train（60 个世界，6 个盘）加 dirchk-c1-dettrain
（60 个世界，12 个盘），取样、标签与 4 套外观同 T11c-1b，两套拼在一起均匀抽。盘心回归网络仍是 T11g-c1，不动。
自带记录（不作门）：T11c-1b 自己的评测（dirchk-t5-eval，6 个盘，DEFAULT 与 SHIFT_ALL）上新旧权重的召回与精度。
确认在 c1_detb_confirm.py。输出写到 T5/t11c1b-c1。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/C1/c1_detb.py --out reports/V9-DIRECTION-CHECK/T5/t11c1b-c1
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
T5 = HERE.parent / "T5"
sys.path.insert(0, str(T5))

import numpy as np  # noqa: E402

import t5  # noqa: E402
import t5c  # noqa: E402
import t11c1  # noqa: E402
import t11c1b  # noqa: E402

FROM_DIR = "t11c1b"
TRAIN12_NS = "dirchk-c1-dettrain"
WARMUP = 1000
EV_KINDS = ("DEFAULT", "SHIFT_ALL")


def train_b(net, frames, lab, steps, batch, lr, seed, log):
    """t11c1b.train 的损失，学习率换成预热 + 余弦（同 t11gb.train_gb 的日程）。"""
    import mlx.core as mx
    import mlx.nn as nn
    import mlx.optimizers as optim

    def sched(step):
        s = mx.minimum(step, steps).astype(mx.float32)
        return lr * mx.minimum(1.0, (s + 1) / WARMUP) * 0.5 * (1 + mx.cos(math.pi * s / steps))

    opt = optim.AdamW(learning_rate=sched, weight_decay=0.01)
    rng = np.random.default_rng([seed, 1128])

    def loss_fn(model, x, y):                                       # 与 t11c1b.train 相同
        o = model(x)
        pos = y[..., 0]
        tot = mx.mean(t11c1b.POS_W * pos * nn.softplus(-o[..., 0]) + (1 - pos) * nn.softplus(o[..., 0]))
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
        if (s + 1) % 1000 == 0:
            log(f"      step {s + 1} loss {np.mean(losses[-500:]):.4f} ({time.time() - t0:.0f}s)")
    return {"train_sec": round(time.time() - t0, 1), "final_loss": float(np.mean(losses[-200:]))}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--steps", type=int, default=18000)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--smoke", action="store_true", help="冒烟：2 个世界、20 步，输出目录名要含 smoke")
    args = ap.parse_args()
    if args.smoke:
        if "smoke" not in str(args.out):
            raise RuntimeError("冒烟的输出目录名要含 smoke")
        args.steps = 20
    elif (args.seeds, args.steps, args.batch, args.lr) != ("0,1,2", 18000, 32, 2e-4):
        raise RuntimeError("按板上写的跑：种子 0,1,2，18000 步，批 32，学习率 2e-4")
    n_tr, n_ev = (2, 2) if args.smoke else (t5.N_TRAIN, t5.N_EVAL)
    fh = open(t5.LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("m0-worker.lock 忙，退出", flush=True)
        return 75
    out = args.out if args.out.is_absolute() else t5.ROOT / args.out
    if (out / "results.json").exists():
        raise RuntimeError(f"{out} 已有结果，不覆盖")
    (out / "ckpt").mkdir(parents=True, exist_ok=True)
    logf = open(out / "log.txt", "w")

    def log(msg):
        print(msg, flush=True)
        logf.write(msg + "\n")
        logf.flush()

    t0 = time.time()
    kinds = [f"augv{j}" for j in range(t11c1b.N_VIEWS)]
    a_fr, a_lab, _, _, _ = t11c1b.build("dirchk-t5-train", n_tr, t5.TRAIN_STRIDE, 1, kinds, args.workers)
    b_fr, b_lab, _, b_ps, b_vs = t11c1b.build(TRAIN12_NS, n_tr, t5.TRAIN_STRIDE, 1, kinds, args.workers, n_disks=12)
    if b_vs.shape[1] != 12 or b_ps.shape[1] != 12:
        raise RuntimeError("新训练集不是 12 个盘")
    views = [np.concatenate([a_fr[k], b_fr[k]]) for k in kinds]
    del a_fr, b_fr
    lab = np.concatenate([a_lab, b_lab])
    log(f"[data] 训练 {len(a_lab)}（6 个盘）+ {len(b_lab)}（12 个盘）× {len(kinds)} 套外观，正样本 patch 占 {lab[..., 0].mean():.4f}；"
        f"{time.time() - t0:.0f}s")
    ev_fr, _, ev_ag, ev_ps, ev_vs = t11c1b.build("dirchk-t5-eval", n_ev, t5.EVAL_STRIDE, 3, list(EV_KINDS), args.workers)
    log(f"[data] dirchk-t5-eval：{len(ev_ag)} 个样本；{time.time() - t0:.0f}s")
    t11c1.decode = t11c1b.decode_b                       # 评测沿用 t11c1.evaluate，只换解码（同 t11c1b.main）
    runs = []
    for seed in (int(s) for s in args.seeds.split(",")):
        ck0 = T5 / FROM_DIR / "ckpt" / f"detb-s{seed}.safetensors"
        net0 = t11c1b.make_net(seed); net0.load_weights(str(ck0))
        ev_old = {k: t11c1.evaluate(net0, ev_fr[k], ev_ag, ev_ps, ev_vs) for k in EV_KINDS}
        del net0
        net = t11c1b.make_net(seed); net.load_weights(str(ck0))
        tr = train_b(net, t5c.MultiView(views, np.random.default_rng([seed, 82])), lab, args.steps, args.batch, args.lr, seed, log)
        ck = out / "ckpt" / f"detb-s{seed}.safetensors"
        net.save_weights(str(ck))
        ev_new = {k: t11c1.evaluate(net, ev_fr[k], ev_ag, ev_ps, ev_vs) for k in EV_KINDS}
        row = {"seed": seed, "train": tr, "from": {"dir": FROM_DIR, "sha256": hashlib.sha256(ck0.read_bytes()).hexdigest()},
               "schedule": "warmup1000+cosine", "data": {"dirchk-t5-train": int(len(a_lab)), TRAIN12_NS: int(len(b_lab))},
               "bnet_sha256": hashlib.sha256(ck.read_bytes()).hexdigest(), "self_eval": {"old": ev_old, "new": ev_new}}
        f3 = lambda x: "—" if x is None else f"{x:.3f}"  # noqa: E731
        for k in EV_KINDS:
            o, n = ev_old[k], ev_new[k]
            log(f"[s{seed} {k:9s}] 6 个盘（T11c-1b 自己的评测）召回(≤5m) {f3(o['within5']['recall'])} → {f3(n['within5']['recall'])}，"
                f"精度 {f3(o['precision'])} → {f3(n['precision'])}")
        runs.append(row)
        (out / "results.json").write_text(json.dumps({"runs": runs, "args": vars(args) | {"out": str(args.out)}}, ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
