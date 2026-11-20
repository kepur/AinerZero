"""T3b（方向验证板，探索，不算证据）：潜空间预测预训练有没有用——换成更灵敏的两种测法（方向 6）。

用 t3 的预训练（同样的种子与设置，jepa / mae 各 4000 步），保存编码器，然后：
  A  冻结编码器，只用全部标签训练读出头 2000 步（线性探针）；对照 rand = 随机初始化、不训练的编码器
  B  全部标签微调 3000 步，同 T5c 的 aug4 设置；rand 臂即 none，应复现 T5c aug4 第 3000 步
另报编码器平均特征在样本间的标准差（看有没有塌缩）。判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T3b 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/t3b.py --out reports/V9-DIRECTION-CHECK/T5/t3b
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

import t3  # noqa: E402
import t5  # noqa: E402
import t5c  # noqa: E402,F401

ARMS = ("rand", "jepa", "mae")


def feature_std(net, frames):
    import mlx.core as mx
    feats = []
    for i in range(0, min(len(frames), 256), 64):
        tok, _ = net.student(mx.array(t5.to_patches(frames[i:i + 64])))
        feats.append(np.array(tok.mean(1)))
    f = np.concatenate(feats)
    return float(f.std(0).mean())


def evaluate(net, ev_frames, ev_occ, p, kinds):
    res = {k: t5.score(t5.predict(net, ev_frames[k]), ev_occ) for k in kinds}
    base = res["DEFAULT"]["ap"]
    for k in kinds:
        res[k]["rho"] = (res[k]["ap"] - p) / (base - p) if base > p else None
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--pre-steps", type=int, default=4000)
    ap.add_argument("--probe-steps", type=int, default=2000)
    ap.add_argument("--ft-steps", type=int, default=3000)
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
    kinds = [f"augv{j}" for j in range(t3.N_VIEWS)]
    tr_frames, tr_occ, tr_logd, tr_sky = t5.build("dirchk-t5-train", args.n_train, t5.TRAIN_STRIDE, 1, kinds, args.workers)
    views = [tr_frames[k] for k in kinds]
    eval_kinds = ["DEFAULT", "SHIFT_BG", "SHIFT_ALL", "RAND"]
    ev_frames, ev_occ, _, _ = t5.build("dirchk-t5-eval", args.n_eval, t5.EVAL_STRIDE, 3, eval_kinds, args.workers)
    p = float(ev_occ.mean())
    log(f"[data] 训练 {len(tr_occ)} × {t3.N_VIEWS} 套外观，评测 {len(ev_occ)}；{time.time() - t0:.0f}s")
    rows = []
    for seed in (int(s) for s in args.seeds.split(",")):
        for arm in args.arms.split(","):
            ts = time.time()
            net = t5.make_model(seed)
            pre = None
            if arm != "rand":
                pre = t3.pretrain(net, t5c.MultiView(views, np.random.default_rng([seed, 5])), arm, args.pre_steps,
                                  args.batch, args.lr, seed, log)
            ck = out / "ckpt" / f"{arm}-s{seed}.safetensors"
            net.student.save_weights(str(ck))
            fstd = feature_std(net, ev_frames["DEFAULT"])
            # A：冻结编码器，只训读出头
            na = t5.make_model(seed)
            na.student.load_weights(str(ck))
            na.student.freeze()
            pa = t5.train(na, t5c.MultiView(views, np.random.default_rng([seed, 88])), tr_occ, tr_logd, tr_sky,
                          args.probe_steps, args.batch, args.lr, seed, lambda *_: None)
            ra = evaluate(na, ev_frames, ev_occ, p, eval_kinds)
            # B：全部标签微调
            nb = t5.make_model(seed)
            nb.student.load_weights(str(ck))
            fb = t5.train(nb, t5c.MultiView(views, np.random.default_rng([seed, 77])), tr_occ, tr_logd, tr_sky,
                          args.ft_steps, args.batch, args.lr, seed, lambda *_: None)
            rb = evaluate(nb, ev_frames, ev_occ, p, eval_kinds)
            rows.append({"seed": seed, "arm": arm, "pretrain": pre, "feature_std": fstd,
                         "probe": {"train": pa, "eval": ra}, "finetune": {"train": fb, "eval": rb},
                         "sec": round(time.time() - ts, 1)})
            log(f"[s{seed} {arm}] 特征标准差 {fstd:.3f} | 探针 AP 默认 {ra['DEFAULT']['ap']:.3f} 全换 {ra['SHIFT_ALL']['ap']:.3f} | "
                f"微调 AP 默认 {rb['DEFAULT']['ap']:.3f} 全换 {rb['SHIFT_ALL']['ap']:.3f} ({rows[-1]['sec']}s)")
            (out / "results.json").write_text(json.dumps({"p_eval": p, "runs": rows, "args": vars(args) | {"out": str(args.out)}},
                                                         ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
