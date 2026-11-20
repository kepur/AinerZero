"""T11a（方向验证板，探索，不算证据）：去掉真值位姿和已知地图（集成 I2 的第一步）。

沿用 t10.py 的世界、任务、规划器与学到的门控动力学（同种子，模型与 T10 逐位相同）。
  truth  真值位姿、已知柱子地图（= T10 的 learned 臂）
  slam   里程计推位姿；柱子第一次看到时按估计位姿入图，之后每次看到已入图的柱子就做卡尔曼式位置修正；
         盘的检测用估计位姿换到地图坐标系
  odom   只用里程计，不修正（柱子同样按估计位姿入图）
运动噪声：实际位移 = 指令位移 + N(0, 0.02²)（每分量）；撞柱或出界时原地不动。朝向已知（指南针），起点位姿已知（地图原点）。
学到的模型柱子槽位固定为 3，跟踪与预测用 pad_pillars 补齐（开跑后修的崩溃）；规划只用看到的柱子。
观察：柱子与盘都给相对位置（世界轴向，噪声 0.05，漏检 5%，视野与遮挡同 T10）；场地大小已知。
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T11a 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/t11a.py --out reports/V9-DIRECTION-CHECK/T10/t11a
"""
from __future__ import annotations

import argparse
import fcntl
import json
import math
from pathlib import Path
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

import t10  # noqa: E402
from t10 import G, L, W  # noqa: E402

MOTION_SIGMA = 0.02
OBS_SIGMA = W.SIGMA
ASSOC = 1.0
ARMS = ("truth", "slam", "odom")


PLAN_REACH = 0.15     # 位姿是估计的：规划时按更紧的容差找目标，让真实位置落进 0.4 以内


def plan(a, goal, field, pillars, pred):
    """同 t10.plan，只把「到达」的判断换成 PLAN_REACH。"""
    best, best_score = None, math.inf
    fallback, fallback_clear = (0.0, 0.0), -math.inf
    for h, s in t10.CANDS:
        step = np.array([math.cos(h), math.sin(h)]) * s
        traj = a[None] + np.arange(1, t10.H + 1)[:, None] * step[None]
        ok = all(t10.free_point(q, pillars) for q in traj)
        clear = float(np.linalg.norm(traj[:, None, :] - pred, axis=-1).min()) if pred.shape[1] else math.inf
        if ok and clear > fallback_clear:
            fallback, fallback_clear = (h, s), clear
        if not ok or clear < t10.SAFE:
            continue
        reach = np.flatnonzero(np.linalg.norm(traj - goal, axis=-1) < PLAN_REACH)
        score = -1e3 + reach[0] if len(reach) else t10.map_dist(field, traj[-1], goal) + 0.01 * float(np.linalg.norm(traj[-1] - goal))
        if score < best_score:
            best, best_score = (h, s), score
    return best if best is not None else fallback


def pad_pillars(pillars):
    """学到的模型的柱子槽位固定为 3。先合并相距 0.5 以内的重复条目（同一根柱子关联失败会重复入图），
    超过 3 根保留最早入图的 3 根；不足 3 根循环填满；一根都没看到时放一根远在场外的假柱子。规划不用这个。"""
    known = []
    for c in pillars:
        if all(np.hypot(c[0] - k[0], c[1] - k[1]) > 0.5 for k in known):
            known.append(c)
    if not known:
        return ((60.0, 60.0, 0.4),) * W.N_PILLARS
    known = known[:W.N_PILLARS]
    return tuple(known[i % len(known)] for i in range(W.N_PILLARS))


def visible_pillars(agent, heading, pillars):
    """柱心在视野内且没被别的柱子挡住的柱子下标。"""
    out = []
    for k, (cx, cy, r) in enumerate(pillars):
        others = [p for j, p in enumerate(pillars) if j != k]
        if W.in_view((float(agent[0]), float(agent[1]), heading), np.array([cx, cy]), others):
            out.append(k)
    return out


def run_episode(arm, ep, start, goal, model, rng):
    true_pil = ep.pillars
    a_true = start.copy()
    a_est, P = start.copy(), 0.0                     # 位置估计与（各向同性）方差
    heading = math.atan2(goal[1] - start[1], goal[0] - start[0])
    est_map: list[list] = []                         # [cx, cy, r, var]
    tracker = t10.OnlineTracker(model, (), rng)
    field, field_key = None, None
    pose_err, stuck = [], 0
    for t in range(t10.MAX_STEPS):
        truth = ep.steps[t].positions
        # ---- 柱子：入图与修正
        for k in visible_pillars(a_true, heading, true_pil):
            if rng.random() < W.P_MISS:
                continue
            cx, cy, r = true_pil[k]
            rel = np.array([cx, cy]) - a_true + rng.normal(0, OBS_SIGMA, 2)
            guess = a_est + rel
            j = min(range(len(est_map)), key=lambda i: np.hypot(*(np.array(est_map[i][:2]) - guess)), default=None)
            if j is not None and np.hypot(*(np.array(est_map[j][:2]) - guess)) < ASSOC:
                if arm == "slam":
                    a_obs = np.array(est_map[j][:2]) - rel
                    Rv = OBS_SIGMA ** 2 + est_map[j][3]
                    a_est = (a_est * Rv + a_obs * P) / (P + Rv) if P + Rv > 0 else a_est
                    P = P * Rv / (P + Rv)
            else:
                est_map.append([guess[0], guess[1], r, P + OBS_SIGMA ** 2])
        pillars = tuple((m[0], m[1], m[2]) for m in est_map)
        tracker.pillars = pad_pillars(pillars)
        # ---- 盘：检测换到地图坐标系，跟踪
        z = []
        for q in truth:
            if W.in_view((float(a_true[0]), float(a_true[1]), heading), q, true_pil) and rng.random() > W.P_MISS:
                z.append(a_est + (q - a_true) + rng.normal(0, OBS_SIGMA, 2))
        tracker.step(np.array(z).reshape(-1, 2))
        pred = tracker.predict(t10.H)
        # ---- 规划（地图距离场按当前地图重算）
        key = (len(est_map), tuple(round(v, 1) for m in est_map for v in m[:2]))
        if key != field_key:
            field, field_key = t10.distance_field(goal, pillars), key
        h, s = plan(a_est, goal, field, pillars, pred)
        if s > 0:
            heading = h
            cmd = np.array([math.cos(h), math.sin(h)]) * s
            a_est = a_est + cmd
            P += MOTION_SIGMA ** 2                           # 每分量方差 σ²
            new_true = a_true + cmd + rng.normal(0, MOTION_SIGMA, 2)
            if t10.free_point(new_true, true_pil):
                a_true = new_true
            else:
                stuck += 1
        pose_err.append(float(np.linalg.norm(a_est - a_true)))
        if np.linalg.norm(ep.steps[t + 1].positions - a_true, axis=-1).min() < t10.HIT:
            return {"outcome": "collision", "steps": t + 1, "pose_err": pose_err, "stuck": stuck}
        if np.linalg.norm(a_true - goal) < t10.REACH:
            return {"outcome": "success", "steps": t + 1, "pose_err": pose_err, "stuck": stuck}
    return {"outcome": "timeout", "steps": t10.MAX_STEPS, "pose_err": pose_err, "stuck": stuck}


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
    fh = open(t10.LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("m0-worker.lock 忙，退出", flush=True)
        return 75
    out = args.out if args.out.is_absolute() else t10.ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    logf = open(out / "log.txt", "w")

    def log(msg):
        print(msg, flush=True)
        logf.write(msg + "\n")
        logf.flush()

    t0 = time.time()
    episodes = [t10.setup_episode(i) for i in range(args.episodes)]
    train_eps = [W.generate_episode("dirchk-t10-train", i, 6) for i in range(args.n_train)]
    log(f"[data] {len(episodes)} 个评测回合；{time.time() - t0:.0f}s")
    rows = []
    for seed in (int(x) for x in args.seeds.split(",")):
        L.ROLLOUT_WEIGHTS = (10.0, 1.0, 1.0)
        pool = L.make_pool(train_eps, args.samples, np.random.default_rng(seed), W.physics)
        net, _ = L.train("L-int", pool, steps=args.steps, batch=64, seed=seed)
        model = G.gated_model(net, "geo")
        row = {"seed": seed}
        for arm in args.arms.split(","):
            ts = time.time()
            if arm == "truth":
                res = [t10.run_episode("learned", ep, s, g, model, np.random.default_rng([seed, i, 10]))
                       for i, (ep, s, g) in enumerate(episodes)]
            else:
                res = [run_episode(arm, ep, s, g, model, np.random.default_rng([seed, i, 11]))
                       for i, (ep, s, g) in enumerate(episodes)]
            outc = [r["outcome"] for r in res]
            pe = [x for r in res for x in r.get("pose_err", [])]
            row[arm] = {"success": outc.count("success") / len(outc), "collision": outc.count("collision") / len(outc),
                        "timeout": outc.count("timeout") / len(outc),
                        "pose_err_mean": float(np.mean(pe)) if pe else 0.0,
                        "pose_err_max_mean": float(np.mean([max(r["pose_err"]) for r in res if r.get("pose_err")])) if pe else 0.0,
                        "stuck_per_ep": float(np.mean([r.get("stuck", 0) for r in res])),
                        "outcomes": outc, "sec": round(time.time() - ts, 1)}
            v = row[arm]
            log(f"[s{seed} {arm}] 成功 {v['success']:.2f} 撞上 {v['collision']:.2f} 超时 {v['timeout']:.2f} | "
                f"位姿误差 均值 {v['pose_err_mean']:.3f} 每回合最大 {v['pose_err_max_mean']:.3f} | 卡住 {v['stuck_per_ep']:.2f}/回合 ({v['sec']}s)")
        rows.append(row)
        (out / "results.json").write_text(json.dumps({"runs": rows, "args": vars(args) | {"out": str(args.out)}},
                                                     ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
