"""T5c（方向验证板，探索，不算证据）：每个样本多套外观，none 与 aug4 训练到相同步数再比。

沿用 t5.py 的数据、模型、学习率、评测。两个臂都训练到 9000 步，在 3000、6000、9000 步评测：
  none  只用默认外观
  aug4  每个训练样本预先渲染 4 套随机外观（抽法同 T5 的 aug，随机数段 10–13，与 T5 不重复），每次取样随机挑一套
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T5c 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/t5c.py --out reports/V9-DIRECTION-CHECK/T5/t5c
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

N_VIEWS = 4
_orig_appearance_for = t5.appearance_for


def _appearance_for(kind: str, ep_idx: int, t: int):
    """aug4 的第 j 套外观：kind = "augv{j}"。其他照旧。模块顶层打补丁，spawn 的工作进程导入本文件时也会生效。"""
    if kind.startswith("augv"):
        rng = np.random.default_rng([20261119, 10 + int(kind[4:]), ep_idx, t])
        return t5.random_appearance(rng, hold=False)
    return _orig_appearance_for(kind, ep_idx, t)


t5.appearance_for = _appearance_for


class MultiView:
    """frames[idx]：每个样本随机挑一套外观。"""

    def __init__(self, views: list, rng: np.random.Generator):
        self.views, self.rng = views, rng

    def __len__(self):
        return len(self.views[0])

    def __getitem__(self, idx):
        idx = np.asarray(idx)
        pick = self.rng.integers(0, len(self.views), len(idx))
        out = np.empty((len(idx),) + self.views[0].shape[1:], self.views[0].dtype)
        for j, v in enumerate(self.views):
            m = pick == j
            if m.any():
                out[m] = v[idx[m]]
        return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--arms", default="none,aug4")
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--steps", type=int, default=9000)
    ap.add_argument("--eval-at", default="3000,6000")
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--n-train", type=int, default=t5.N_TRAIN)
    ap.add_argument("--n-eval", type=int, default=t5.N_EVAL)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    eval_at = {int(s) for s in args.eval_at.split(",") if s}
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

    arms = args.arms.split(",")
    t0 = time.time()
    kinds = ["DEFAULT"] + ([f"augv{j}" for j in range(N_VIEWS)] if "aug4" in arms else [])
    tr_frames, tr_occ, tr_logd, tr_sky = t5.build("dirchk-t5-train", args.n_train, t5.TRAIN_STRIDE, 1, kinds, args.workers)
    log(f"[data] 训练 {len(tr_occ)} 个样本 × {len(kinds)} 套外观，正例率 {tr_occ.mean():.4f}，{time.time() - t0:.0f}s")
    t1 = time.time()
    eval_kinds = ["DEFAULT", "SHIFT_BG", "SHIFT_ALL", "RAND"]
    ev_frames, ev_occ, _, _ = t5.build("dirchk-t5-eval", args.n_eval, t5.EVAL_STRIDE, 3, eval_kinds, args.workers)
    p = float(ev_occ.mean())
    log(f"[data] 评测 {len(ev_occ)} 个样本，正例率 p={p:.4f}，{time.time() - t1:.0f}s")

    rows = []
    for seed in (int(s) for s in args.seeds.split(",")):
        for arm in arms:
            log(f"[s{seed} {arm}] 训练")
            net = t5.make_model(seed)
            frames = tr_frames["DEFAULT"] if arm == "none" else \
                MultiView([tr_frames[f"augv{j}"] for j in range(N_VIEWS)], np.random.default_rng([seed, 77]))

            def evaluate(step=None):
                res = {k: t5.score(t5.predict(net, ev_frames[k]), ev_occ) for k in eval_kinds}
                base = res["DEFAULT"]["ap"]
                for k in eval_kinds:
                    res[k]["rho"] = (res[k]["ap"] - p) / (base - p) if base > p else None
                log(f"   {'' if step is None else f'@{step} '}AP " +
                    " | ".join(f"{k}={res[k]['ap']:.3f}" for k in eval_kinds) + "   ρ " +
                    " | ".join(f"{k}={res[k]['rho']:.2f}" for k in eval_kinds if k != "DEFAULT"))
                return res

            by_step = {}

            def on_eval(step, loss):
                by_step[str(step)] = {"eval": evaluate(step), "loss": loss}

            tr = t5.train(net, frames, tr_occ, tr_logd, tr_sky, args.steps, args.batch, args.lr, seed, log,
                          eval_at=eval_at - {args.steps}, on_eval=on_eval)
            res = evaluate(args.steps)
            by_step[str(args.steps)] = {"eval": res, "loss": tr["final_loss"]}
            rows.append({"seed": seed, "arm": arm, "train": tr, "by_step": by_step})
            (out / "results.json").write_text(json.dumps(
                {"p_eval": p, "n_train": int(len(tr_occ)), "n_views": N_VIEWS, "n_eval": int(len(ev_occ)), "runs": rows,
                 "args": vars(args) | {"out": str(args.out)}}, ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
