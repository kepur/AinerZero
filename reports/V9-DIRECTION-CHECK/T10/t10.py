"""T10（方向验证板，探索，不算证据）：小规模集成——预测接上行动（r6 I1 的缩小版）。

S4 圆盘世界（10×10、3 根柱、6 个运动的盘）里放一个智能体：半径 0.3，每步最多 0.15，全向移动，不参与圆盘物理。
起点与目标相距 ≥ 5；离目标 0.4 以内为到达；离任一盘中心 < 0.6 为撞上；最多 150 步。
观察：S4 的结构化检测（视野 180°、距离 7、被柱挡、噪声 0.05、漏检 5%）。
智能体：已知柱与墙，0.25 栅格 BFS 地图距离；每步从 33 个候选（16 方向 × 2 速度 + 不动，保持 12 步）里，
剔除撞柱、出界、离预测盘 < 0.7 的，取终点地图距离最小者；都不可行取离盘最远者。跟踪是 S4 的 EnKF 逐步在线版。
五个臂只换对盘的预测：oracle（真实未来）、learned（门控混合：L-int 滚动训练 + 几何门 + 手写墙柱规则）、
prior（只用手写规则）、static（盘停在当前估计位置）、blind（不管盘）。
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T10 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/t10.py --out reports/V9-DIRECTION-CHECK/T10/t10
"""
from __future__ import annotations

import argparse
from collections import deque
import fcntl
import json
import math
from pathlib import Path
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from ainerzero.v9.experiments.s4 import filter as FL  # noqa: E402
from ainerzero.v9.experiments.s4 import gated as G  # noqa: E402
from ainerzero.v9.experiments.s4 import learned_mlx as L  # noqa: E402
from ainerzero.v9.experiments.s4 import models as Mo  # noqa: E402
from ainerzero.v9.experiments.s4 import world as W  # noqa: E402

LOCK = ROOT / "artifacts" / "locks" / "m0-worker.lock"
A_R, A_STEP, MAX_STEPS, H = 0.3, 0.15, 150, 12
HIT, SAFE, REACH = 0.6, 0.7, 0.4
CELL = 0.25
ARMS = ("oracle", "learned", "prior", "static", "blind")
HEADINGS = np.linspace(0, 2 * np.pi, 16, endpoint=False)
CANDS = [(0.0, 0.0)] + [(h, s) for h in HEADINGS for s in (A_STEP / 2, A_STEP)]


# ------------------------------------------------------------------ 地图
def free_point(q, pillars, margin=0.0):
    if not (A_R <= q[0] <= W.ARENA - A_R and A_R <= q[1] <= W.ARENA - A_R):
        return False
    return all(math.hypot(q[0] - cx, q[1] - cy) >= r + A_R + margin for cx, cy, r in pillars)


def distance_field(goal, pillars):
    n = int(W.ARENA / CELL)
    centers = (np.arange(n) + 0.5) * CELL
    free = np.array([[free_point((x, y), pillars, 0.02) for x in centers] for y in centers])
    gi = (min(n - 1, int(goal[1] / CELL)), min(n - 1, int(goal[0] / CELL)))
    dist = np.full((n, n), np.inf)
    dist[gi] = 0.0
    q = deque([gi])
    while q:
        i, j = q.popleft()
        for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            a, b = i + di, j + dj
            if 0 <= a < n and 0 <= b < n and free[a, b] and dist[a, b] == np.inf:
                dist[a, b] = dist[i, j] + CELL
                q.append((a, b))
    return dist


def map_dist(field, q, goal):
    n = field.shape[0]
    i, j = min(n - 1, max(0, int(q[1] / CELL))), min(n - 1, max(0, int(q[0] / CELL)))
    d = field[i, j]
    if not np.isfinite(d):
        return 1e3 + math.hypot(q[0] - goal[0], q[1] - goal[1])
    return d + math.hypot(q[0] - (j + 0.5) * CELL, q[1] - (i + 0.5) * CELL)


# ------------------------------------------------------------------ 规划
def plan(a, goal, field, pillars, pred):
    """pred：未来 1..H 步的盘位置 [H, k, 2]（k 可为 0）。返回 (heading, speed)。"""
    best, best_score = None, math.inf
    fallback, fallback_clear = (0.0, 0.0), -math.inf
    for h, s in CANDS:
        step = np.array([math.cos(h), math.sin(h)]) * s
        traj = a[None] + np.arange(1, H + 1)[:, None] * step[None]
        ok = all(free_point(q, pillars) for q in traj)
        if pred.shape[1]:
            clear = float(np.linalg.norm(traj[:, None, :] - pred, axis=-1).min())
        else:
            clear = math.inf
        if ok and clear > fallback_clear:
            fallback, fallback_clear = (h, s), clear
        if not ok or clear < SAFE:
            continue
        reach = np.flatnonzero(np.linalg.norm(traj - goal, axis=-1) < REACH)
        score = -1e3 + reach[0] if len(reach) else map_dist(field, traj[-1], goal)
        if score < best_score:
            best, best_score = (h, s), score
    return best if best is not None else fallback


# ------------------------------------------------------------------ 在线跟踪（S4 EnKF 的逐步版）
class OnlineTracker:
    def __init__(self, model, pillars, rng, cfg=FL.FilterConfig()):
        self.model, self.pillars, self.rng, self.cfg = model, pillars, rng, cfg
        self.P = np.zeros((cfg.members, 0, 2)); self.V = np.zeros((cfg.members, 0, 2))
        self.last: list[int] = []
        self.t = 0

    def step(self, z):
        z = np.asarray(z, float).reshape(-1, 2)
        if self.P.shape[1]:
            self.P, self.V = FL._predict(self.P, self.V, self.model, self.pillars, self.cfg, self.rng)
        assign = FL._associate(self.P, z, self.last, self.t, self.cfg)
        for r in range(len(z)):
            if r in assign:
                k = assign[r]
                FL._update(self.P, self.V, k, z[r], self.cfg, self.rng)
                self.last[k] = self.t
            else:
                self.P, self.V = FL._new_track(self.P, self.V, z[r], self.cfg, self.rng)
                self.last.append(self.t)
        self.t += 1

    def predict(self, steps):
        if self.P.shape[1] == 0:
            return np.zeros((steps, 0, 2))
        p, v = self.P.mean(0, keepdims=True), self.V.mean(0, keepdims=True)
        out = []
        for _ in range(steps):
            p, v = self.model(p, v, self.pillars)[:2]
            out.append(p[0])
        return np.stack(out)


# ------------------------------------------------------------------ 回合
def setup_episode(i):
    ep = W.generate_episode("dirchk-t10-eval", i, 6)
    rng = np.random.default_rng([20261120, i])
    pil = ep.pillars
    while True:
        s = rng.uniform(1, 9, 2); g = rng.uniform(1, 9, 2)
        if (free_point(s, pil, 0.2) and free_point(g, pil, 0.2) and np.linalg.norm(s - g) >= 5
                and np.linalg.norm(ep.steps[0].positions - s, axis=-1).min() > 1.0):
            return ep, s, g


def detect(agent, heading, positions, pillars, rng):
    z = []
    for q in positions:
        if W.in_view((float(agent[0]), float(agent[1]), heading), q, pillars) and rng.random() > W.P_MISS:
            z.append(q + rng.normal(0, W.SIGMA, 2))
    return np.array(z).reshape(-1, 2)


def run_episode(arm, ep, start, goal, model, rng):
    pil = ep.pillars
    field = distance_field(goal, pil)
    a = start.copy()
    heading = math.atan2(goal[1] - a[1], goal[0] - a[0])
    tracker = None
    if arm in ("learned", "prior", "static"):
        tracker = OnlineTracker(model if arm == "learned" else Mo.bounce, pil, rng)
    pred_err = []
    for t in range(MAX_STEPS):
        truth = ep.steps[t].positions
        if tracker is not None:
            tracker.step(detect(a, heading, truth, pil, rng))
        if arm == "oracle":
            pred = np.stack([ep.steps[t + h].positions for h in range(1, H + 1)])
        elif arm == "blind":
            pred = np.zeros((H, 0, 2))
        elif arm == "static":
            mu = tracker.P.mean(0) if tracker.P.shape[1] else np.zeros((0, 2))
            pred = np.broadcast_to(mu, (H,) + mu.shape)
        else:
            pred = tracker.predict(H)
            if pred.shape[1] and t % 5 == 0:
                fut = ep.steps[t + 10].positions
                pred_err.append(float(np.linalg.norm(pred[9][:, None] - fut[None], axis=-1).min(1).mean()))
        h, s = plan(a, goal, field, pil, pred)
        if s > 0:
            heading = h
            a = a + np.array([math.cos(h), math.sin(h)]) * s
        if np.linalg.norm(ep.steps[t + 1].positions - a, axis=-1).min() < HIT:
            return {"outcome": "collision", "steps": t + 1, "pred_err": pred_err}
        if np.linalg.norm(a - goal) < REACH:
            return {"outcome": "success", "steps": t + 1, "pred_err": pred_err}
    return {"outcome": "timeout", "steps": MAX_STEPS, "pred_err": pred_err}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--episodes", type=int, default=100)
    ap.add_argument("--samples", type=int, default=20000)
    ap.add_argument("--steps", type=int, default=1500)
    ap.add_argument("--n-train", type=int, default=40)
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
    episodes = [setup_episode(i) for i in range(args.episodes)]
    train_eps = [W.generate_episode("dirchk-t10-train", i, 6) for i in range(args.n_train)]
    log(f"[data] {len(episodes)} 个评测回合，{len(train_eps)} 个训练世界；{time.time() - t0:.0f}s")
    rows = []
    for seed in (int(x) for x in args.seeds.split(",")):
        ts = time.time()
        L.ROLLOUT_WEIGHTS = (10.0, 1.0, 1.0)
        pool = L.make_pool(train_eps, args.samples, np.random.default_rng(seed), W.physics)
        net, _ = L.train("L-int", pool, steps=args.steps, batch=64, seed=seed)
        model = G.gated_model(net, "geo")
        row = {"seed": seed, "train_sec": round(time.time() - ts, 1)}
        for arm in args.arms.split(","):
            ts = time.time()
            res = [run_episode(arm, ep, s, g, model, np.random.default_rng([seed, i, 10]))
                   for i, (ep, s, g) in enumerate(episodes)]
            outc = [r["outcome"] for r in res]
            pe = [x for r in res for x in r["pred_err"]]
            row[arm] = {"success": outc.count("success") / len(outc), "collision": outc.count("collision") / len(outc),
                        "timeout": outc.count("timeout") / len(outc),
                        "steps_success": float(np.mean([r["steps"] for r in res if r["outcome"] == "success"] or [np.nan])),
                        "pred_err_k10": float(np.mean(pe)) if pe else None, "sec": round(time.time() - ts, 1),
                        "outcomes": outc}
            log(f"[s{seed} {arm}] 成功 {row[arm]['success']:.2f} 撞上 {row[arm]['collision']:.2f} 超时 {row[arm]['timeout']:.2f}"
                f" | 回路内第 10 步预测误差 {row[arm]['pred_err_k10'] if pe else float('nan'):.3f} ({row[arm]['sec']}s)")
        rows.append(row)
        (out / "results.json").write_text(json.dumps({"runs": rows, "args": vars(args) | {"out": str(args.out)}},
                                                     ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
