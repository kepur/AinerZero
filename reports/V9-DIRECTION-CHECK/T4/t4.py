"""T4（方向验证板，探索，不算证据）：学习动力学按滚动误差训练，是否比按一步误差训练好；门控与不门控各如何。

复用 S4 已复核的代码（learned_mlx 的 L-int、make_pool、train；gated 的几何接触门；models.bounce 作先验），
只换损失权重：一步 (10, 0, 0)，滚动 (10, 1, 1)（S4 原设置）。
数据：新的探索命名空间 dirchk-t4-train（40 个世界）、dirchk-t4-eval（20 个世界），6 个盘、300 步；不碰登记分区。
评测：从真实状态起连推 10 步，第 1、5、10 步的位置误差；每个盘按「10 步内是否与别的盘碰撞」分开。
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T4 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T4/t4.py --out reports/V9-DIRECTION-CHECK/T4/t4
"""
from __future__ import annotations

import argparse
import fcntl
import json
from pathlib import Path
import sys
import time

import mlx.core as mx
import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from ainerzero.v9.experiments.s4 import gated as G  # noqa: E402
from ainerzero.v9.experiments.s4 import learned_mlx as L  # noqa: E402
from ainerzero.v9.experiments.s4 import models as Mo  # noqa: E402
from ainerzero.v9.experiments.s4 import world as W  # noqa: E402

LOCK = ROOT / "artifacts" / "locks" / "m0-worker.lock"
K = 10
WEIGHTS = {"onestep": (10.0, 0.0, 0.0), "rollout": (10.0, 1.0, 1.0)}


def episodes(ns: str, n: int, disks: int = 6):
    return [W.generate_episode(ns, i, disks) for i in range(n)]


def windows(eps, stride: int = 10):
    """(episode, start t) 起点；每个窗口记录每个盘 10 步内是否与别的盘碰撞（读生成器日志，真值只作分组）。"""
    out = []
    for e in eps:
        for t in range(0, len(e.steps) - K - 1, stride):
            hit = np.zeros(e.n_disks, bool)
            for s in e.steps[t:t + K]:
                for kind, i, j in s.contacts:
                    if kind == "disk":
                        hit[i] = hit[j] = True
            out.append((e, t, hit))
    return out


def rollout_err(model, wins) -> dict:
    """model: (P, V [M, n, 2], pillars) -> (P', V')。返回第 1、5、10 步的位置误差（碰撞盘 / 无碰撞盘）。"""
    acc = {k: {"coll": [], "free": []} for k in (1, 5, 10)}
    for e, t, hit in wins:
        s0 = e.steps[t]
        P, V = s0.positions[None].astype(np.float64), s0.velocities[None].astype(np.float64)
        for k in range(1, K + 1):
            P, V = model(P, V, e.pillars)
            if k in acc:
                err = np.linalg.norm(P[0] - e.steps[t + k].positions, axis=-1)
                acc[k]["coll"].extend(err[hit].tolist())
                acc[k]["free"].extend(err[~hit].tolist())
    return {k: {g: float(np.mean(v)) if v else None for g, v in d.items()} | {"n_coll": len(d["coll"]), "n_free": len(d["free"])}
            for k, d in acc.items()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--samples", type=int, default=20000)
    ap.add_argument("--steps", type=int, default=1500)
    ap.add_argument("--batch", type=int, default=64)
    args = ap.parse_args()
    fh = open(LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("m0-worker.lock 忙，退出", flush=True)
        return 75
    out = args.out if args.out.is_absolute() else ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    logf = open(out / "log.txt", "w")

    def log(msg):
        print(msg, flush=True)
        logf.write(msg + "\n")
        logf.flush()

    t0 = time.time()
    train_eps = episodes("dirchk-t4-train", 40)
    eval_wins = windows(episodes("dirchk-t4-eval", 20))
    log(f"[data] {len(eval_wins)} 个评测窗口，{time.time() - t0:.0f}s")
    base = {"prior_EB": rollout_err(Mo.bounce, eval_wins), "true_physics": rollout_err(Mo.true_physics, eval_wins)}
    log(f"[prior] E-B k10 coll={base['prior_EB'][10]['coll']:.4f} free={base['prior_EB'][10]['free']:.4f} | "
        f"true k10 coll={base['true_physics'][10]['coll']:.4f}")
    rows = []
    for seed in (int(s) for s in args.seeds.split(",")):
        pool = L.make_pool(train_eps, args.samples, np.random.default_rng(seed), W.physics)
        row = {"seed": seed}
        for name, w in WEIGHTS.items():
            L.ROLLOUT_WEIGHTS = w
            ts = time.time()
            net, _ = L.train("L-int", pool, steps=args.steps, batch=args.batch, seed=seed)
            free = rollout_err(L.as_process_model(net), eval_wins)
            gated = rollout_err(G.gated_model(net, "geo"), eval_wins)
            row[name] = {"free": free, "gated": gated, "train_sec": round(time.time() - ts, 1)}
            log(f"[s{seed} {name}] free k10 coll={free[10]['coll']:.4f} free={free[10]['free']:.4f} | "
                f"gated k10 coll={gated[10]['coll']:.4f} free={gated[10]['free']:.4f}  ({row[name]['train_sec']}s)")
        L.ROLLOUT_WEIGHTS = (10.0, 1.0, 1.0)
        rows.append(row)
        (out / "results.json").write_text(json.dumps({"base": base, "runs": rows, "args": vars(args) | {"out": str(args.out)}},
                                                     ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
