"""T7（方向验证板，探索，不算证据）：学习侧稀疏更新（架构式 12b、式 13）。

S4 圆盘物理，每个世界 16 个盘、3 根柱，开始时只有 2 个盘在动，每回合 120 步。
模型：S4 的 L-int，按滚动误差训练（权重 10、1、1）。两种用法：自由推演、几何门控混合（T4 的用法）。
更新集合只读模型自己的信念：
  full    每步更新所有盘
  sparse  种子 = 信念速度 > V_EPS 的盘；在「可能接触」图（距离 < 2R + (|v_i|+|v_j|)·dt + MARGIN）上取传递闭包；
          集合超过 F_MAX 时全量回退；不在集合里的盘位置、速度不变
  sparse0 同 sparse，但种子阈值为 0（任何非零信念速度都算种子；开跑前自检后加）
  seeds   只更新种子（消融），不取闭包
自检：真实物理下 sparse 应与 full 逐位相同。判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T7 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T7/t7.py --out reports/V9-DIRECTION-CHECK/T7/t7
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import fcntl
import json
from pathlib import Path
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from ainerzero.v9.experiments.s4 import gated as G  # noqa: E402
from ainerzero.v9.experiments.s4 import learned_mlx as L  # noqa: E402
from ainerzero.v9.experiments.s4 import models as Mo  # noqa: E402
from ainerzero.v9.experiments.s4 import world as W  # noqa: E402

LOCK = ROOT / "artifacts" / "locks" / "m0-worker.lock"
N_DISKS, N_MOVING, EP_STEPS = 16, 2, 120
K = 10
V_EPS, MARGIN, F_MAX = 0.05, 0.1, 0.5
MODES = ("full", "sparse", "sparse0", "seeds")
MODE_VEPS = {"sparse": V_EPS, "sparse0": 0.0, "seeds": V_EPS}
GROUPS = ("moving", "rest_hit", "rest_still")


@dataclass(frozen=True)
class Step:
    positions: np.ndarray
    velocities: np.ndarray
    contacts: tuple


@dataclass(frozen=True)
class Episode:
    pillars: tuple
    steps: tuple
    n_disks: int


def gen_episode(ns: str, i: int) -> Episode:
    rng = np.random.default_rng(W.derive_seed(ns, "world", i))
    pil = W._place_pillars(rng)
    p, v = W._place_disks(rng, N_DISKS, pil)
    v[N_MOVING:] = 0.0
    out = []
    for _ in range(EP_STEPS):
        pn, vn, c = W.physics(p[None], v[None], pil, log=True)
        out.append(Step(p.copy(), v.copy(), tuple(c)))
        p, v = pn[0], vn[0]
    return Episode(pil, tuple(out), N_DISKS)


# ------------------------------------------------------------------ 更新集合（只读信念 P、V）
def update_set(P: np.ndarray, V: np.ndarray, mode: str):
    """返回 (U [M,n] bool, 是否全量回退 [M] bool)。"""
    M, n = P.shape[:2]
    if mode == "full":
        return np.ones((M, n), bool), np.zeros(M, bool)
    speed = np.linalg.norm(V, axis=-1)
    U = speed > MODE_VEPS[mode]
    if mode in ("sparse", "sparse0"):
        d = np.linalg.norm(P[:, :, None] - P[:, None], axis=-1)
        reach = 2 * W.RADIUS + (speed[:, :, None] + speed[:, None]) * W.DT + MARGIN
        adj = (d < reach) & ~np.eye(n, dtype=bool)[None]
        for _ in range(n):
            new = U | (adj & U[:, :, None]).any(1)
            if (new == U).all():
                break
            U = new
    fb = U.mean(-1) > F_MAX
    U = U | fb[:, None]
    return U, fb


def sparse_step(f, mode, counter):
    def step(P, V, pil):
        U, fb = update_set(P, V, mode)
        Pf, Vf = f(P, V, pil)
        counter["upd"] += int(U.sum()); counter["all"] += int(U.size)
        counter["fb"] += int(fb.sum()); counter["steps"] += int(fb.size)
        return np.where(U[..., None], Pf, P), np.where(U[..., None], Vf, V)
    return step


# ------------------------------------------------------------------ 评测
def windows(eps):
    rows = []
    for ei, e in enumerate(eps):
        for t in range(0, EP_STEPS - K - 1, 10):
            v0 = np.linalg.norm(e.steps[t].velocities, axis=-1) > 0
            later = np.stack([np.linalg.norm(e.steps[t + k].velocities, axis=-1) > 0 for k in range(1, K + 1)]).any(0)
            rows.append({"ep": ei, "t": t, "moving": v0, "rest_hit": ~v0 & later, "rest_still": ~v0 & ~later})
    return rows


def rollout(model_fn, mode, eps, wins):
    """返回 (第 1..K 步误差 [W,K,n]，按窗口顺序；计数)。"""
    counter = {"upd": 0, "all": 0, "fb": 0, "steps": 0}
    step = sparse_step(model_fn, mode, counter)
    err = np.zeros((len(wins), K, N_DISKS))
    by_ep = {}
    for wi, w in enumerate(wins):
        by_ep.setdefault(w["ep"], []).append(wi)
    for ei, idx in by_ep.items():
        e = eps[ei]
        P = np.stack([e.steps[wins[i]["t"]].positions for i in idx]).astype(np.float64)
        V = np.stack([e.steps[wins[i]["t"]].velocities for i in idx]).astype(np.float64)
        for k in range(1, K + 1):
            P, V = step(P, V, e.pillars)
            truth = np.stack([e.steps[wins[i]["t"] + k].positions for i in idx])
            err[idx, k - 1] = np.linalg.norm(P - truth, axis=-1)
    return err, counter


def summarize(err, wins, counter):
    e10 = err[:, K - 1]
    out = {"k10_all": float(e10.mean()), "k1_all": float(err[:, 0].mean()), "k5_all": float(err[:, 4].mean())}
    for g in GROUPS:
        m = np.stack([w[g] for w in wins])
        out[f"k10_{g}"] = float(e10[m].mean()) if m.any() else None
    eps_ids = sorted({w["ep"] for w in wins})
    out["per_world_k10"] = [float(np.mean([e10[i].mean() for i, w in enumerate(wins) if w["ep"] == ei])) for ei in eps_ids]
    out["update_frac"] = counter["upd"] / max(counter["all"], 1)
    out["fallback_frac"] = counter["fb"] / max(counter["steps"], 1)
    return out


def noninferiority(full, sparse, seed=20261119, n_boot=4000):
    a, b = np.array(full["per_world_k10"]), np.array(sparse["per_world_k10"])
    d = b - a
    rng = np.random.default_rng(seed)
    boots = np.array([d[rng.integers(0, len(d), len(d))].mean() for _ in range(n_boot)])
    delta = 0.05 * float(a.mean())
    upper = float(np.quantile(boots, 0.975))
    return {"mean_diff": float(d.mean()), "upper": upper, "delta": delta, "pass": upper <= delta,
            "lower": float(np.quantile(boots, 0.025))}


def physics_fn(P, V, pil):
    p, v, _ = W.physics(P, V, pil)
    return p, v


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--samples", type=int, default=20000)
    ap.add_argument("--steps", type=int, default=1500)
    ap.add_argument("--batch", type=int, default=64)
    ap.add_argument("--n-train", type=int, default=40)
    ap.add_argument("--n-eval", type=int, default=30)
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
    train_eps = [gen_episode("dirchk-t7-train", i) for i in range(args.n_train)]
    eval_eps = [gen_episode("dirchk-t7-eval", i) for i in range(args.n_eval)]
    wins = windows(eval_eps)
    counts = {g: int(np.stack([w[g] for w in wins]).sum()) for g in GROUPS}
    log(f"[data] {len(wins)} 个评测窗口；盘数 {counts}；{time.time() - t0:.0f}s")

    # 自检：真实物理
    phys = {}
    ref_err, _ = rollout(physics_fn, "full", eval_eps, wins)
    for mode in MODES:
        err, cnt = rollout(physics_fn, mode, eval_eps, wins)
        phys[mode] = summarize(err, wins, cnt) | {"max_abs_diff_vs_full": float(np.abs(err - ref_err).max())}
        log(f"[physics {mode}] 与全量最大差 {phys[mode]['max_abs_diff_vs_full']:.3e}  k10 all={phys[mode]['k10_all']:.4f} "
            f"rest_hit={phys[mode]['k10_rest_hit']:.4f}  更新比例 {phys[mode]['update_frac']:.3f} 回退 {phys[mode]['fallback_frac']:.3f}")
    rows = []
    for seed in (int(x) for x in args.seeds.split(",")):
        ts = time.time()
        L.ROLLOUT_WEIGHTS = (10.0, 1.0, 1.0)
        pool = L.make_pool(train_eps, args.samples, np.random.default_rng(seed), W.physics)
        tp = time.time() - ts
        net, tlog = L.train("L-int", pool, steps=args.steps, batch=args.batch, seed=seed)
        row = {"seed": seed, "pool_sec": round(tp, 1), "train_sec": round(time.time() - ts - tp, 1), "train_log": tlog}
        for usage, fn in (("free", L.as_process_model(net)), ("gated", G.gated_model(net, "geo"))):
            res = {}
            for mode in MODES:
                err, cnt = rollout(fn, mode, eval_eps, wins)
                res[mode] = summarize(err, wins, cnt)
            res["ni_sparse"] = noninferiority(res["full"], res["sparse"])
            res["ni_sparse0"] = noninferiority(res["full"], res["sparse0"])
            res["ni_seeds"] = noninferiority(res["full"], res["seeds"])
            row[usage] = res
            log(f"[s{seed} {usage}] " + " | ".join(
                f"{m}: all={res[m]['k10_all']:.4f} mov={res[m]['k10_moving']:.4f} hit={res[m]['k10_rest_hit']:.4f} "
                f"still={res[m]['k10_rest_still']:.4f} upd={res[m]['update_frac']:.3f}" for m in MODES) +
                f" || sparse Δ={res['ni_sparse']['mean_diff']:+.4f} U={res['ni_sparse']['upper']:+.4f} δ={res['ni_sparse']['delta']:.4f}")
        log(f"[s{seed}] 训练 {row['train_sec']}s（样本池 {row['pool_sec']}s）")
        rows.append(row)
        (out / "results.json").write_text(json.dumps(
            {"config": {"n_disks": N_DISKS, "n_moving": N_MOVING, "ep_steps": EP_STEPS, "v_eps": V_EPS, "margin": MARGIN,
                        "f_max": F_MAX}, "n_windows": len(wins), "group_counts": counts, "physics": phys, "runs": rows,
             "args": vars(args) | {"out": str(args.out)}}, ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
