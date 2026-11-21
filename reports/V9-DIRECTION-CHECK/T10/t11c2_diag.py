"""T11c-2 事后诊断（方向验证板，探索，不算证据）：视觉臂为什么多撞了 0.19。

不改 T11c-2 的任何做法，只在回合里多记几样（同世界、同回合、同随机数流，臂 struct90 与 vis）：
  - 每步新建的轨迹数，规划器每步用到的轨迹总数（含很久没更新的）；
  - 3 米内每个真盘：有没有活跃轨迹（5 步内更新过）在 0.5 以内，有的话该轨迹的速度误差和年龄（建起后的步数）；
  - 撞上时：撞到的盘在前一步有没有活跃轨迹，轨迹年龄与速度误差。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/t11c2_diag.py --out reports/V9-DIRECTION-CHECK/T10/t11c2-diag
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

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "T5"))

import t10  # noqa: E402
from t10 import FL, G, L, W  # noqa: E402
import t5  # noqa: E402
import t11c1b  # noqa: E402
import t11c2  # noqa: E402


def run_episode(arm, ep, start, goal, model, det_net, rng, calib):
    pil = ep.pillars
    field = t10.distance_field(goal, pil)
    a = start.copy()
    heading = math.atan2(goal[1] - a[1], goal[0] - a[0])
    vis = arm.startswith("vis")
    cfg = FL.FilterConfig(obs_sigma=t11c2.VIS_SIGMA) if vis else FL.FilterConfig()
    tracker = t10.OnlineTracker(model, pil, rng, cfg)
    detector = t11c2.VisualDetector(det_net, t5.SHIFT_ALL if arm == "vis_shift" else None, calib) if vis else None
    birth: list[int] = []
    st = {"births": [], "n_tracks": [], "near": 0, "near_tracked": 0, "vel_err": [], "age": []}
    prev_near = {}
    for t in range(t10.MAX_STEPS):
        truth, vtrue = ep.steps[t].positions, ep.steps[t].velocities
        if arm == "struct90":
            z = t11c2.detect90(a, heading, truth, pil, rng)
        else:
            z = detector(a, heading, truth, pil)
        n0 = tracker.P.shape[1]
        tracker.step(z)
        nb = tracker.P.shape[1] - n0
        birth += [t] * nb
        st["births"].append(nb); st["n_tracks"].append(tracker.P.shape[1])
        mu, vmu = tracker.P.mean(0), tracker.V.mean(0)
        active = [k for k in range(tracker.P.shape[1]) if tracker.t - 1 - tracker.last[k] < t11c2.ACTIVE]
        prev_near = {}
        for j, q in enumerate(truth):
            if np.linalg.norm(q - a) > t11c2.COVER_R:
                continue
            st["near"] += 1
            if active:
                d = np.linalg.norm(mu[active] - q, axis=-1)
                i = int(np.argmin(d))
                if d[i] <= t11c2.COVER_D:
                    k = active[i]
                    st["near_tracked"] += 1
                    ve = float(np.linalg.norm(vmu[k] - vtrue[j]))
                    st["vel_err"].append(ve); st["age"].append(t - birth[k])
                    prev_near[j] = (t - birth[k], ve)
        pred = tracker.predict(t10.H)
        h, s = t10.plan(a, goal, field, pil, pred)
        if s > 0:
            heading = h
            a = a + np.array([math.cos(h), math.sin(h)]) * s
        dn = np.linalg.norm(ep.steps[t + 1].positions - a, axis=-1)
        if dn.min() < t10.HIT:
            j = int(np.argmin(dn))
            hit = prev_near.get(j)
            return "collision", st, {"tracked": hit is not None, "age": hit[0] if hit else None,
                                     "vel_err": hit[1] if hit else None, "t": t + 1}
        if np.linalg.norm(a - goal) < t10.REACH:
            return "success", st, None
    return "timeout", st, None


def summarize(rows):
    allv = sum((r[1]["vel_err"] for r in rows), []); alla = sum((r[1]["age"] for r in rows), [])
    near = sum(r[1]["near"] for r in rows); tr = sum(r[1]["near_tracked"] for r in rows)
    coll = [r[2] for r in rows if r[0] == "collision"]
    young = [v for v, g in zip(allv, alla) if g < 10]; old = [v for v, g in zip(allv, alla) if g >= 10]
    return {
        "success": float(np.mean([r[0] == "success" for r in rows])),
        "collision": len(coll) / len(rows),
        "births_per_step": float(np.mean(sum((r[1]["births"] for r in rows), []))),
        "tracks_per_step": float(np.mean(sum((r[1]["n_tracks"] for r in rows), []))),
        "near_tracked_frac": tr / max(near, 1),
        "near_vel_err_median": float(np.median(allv)) if allv else None,
        "near_age_median": float(np.median(alla)) if alla else None,
        "near_vel_err_median_age_lt10": float(np.median(young)) if young else None,
        "near_vel_err_median_age_ge10": float(np.median(old)) if old else None,
        "near_frac_age_lt10": len(young) / max(len(allv), 1),
        "collisions_tracked_frac": float(np.mean([c["tracked"] for c in coll])) if coll else None,
        "collisions_age_median": float(np.median([c["age"] for c in coll if c["tracked"]])) if any(c["tracked"] for c in coll) else None,
        "collisions_vel_err_median": float(np.median([c["vel_err"] for c in coll if c["tracked"]])) if any(c["tracked"] for c in coll) else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--arms", default="struct90,vis")
    ap.add_argument("--episodes", type=int, default=100)
    args = ap.parse_args()
    fh = open(t10.LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("m0-worker.lock 忙，退出", flush=True)
        return 75
    out = args.out if args.out.is_absolute() else t10.ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    episodes = [t10.setup_episode(i) for i in range(args.episodes)]
    train_eps = [W.generate_episode("dirchk-t10-train", i, 6) for i in range(40)]
    cal_runs = json.loads((HERE.parent / "T5" / "t11c1c" / "results.json").read_text())["runs"]
    res = []
    for seed in (int(x) for x in args.seeds.split(",")):
        L.ROLLOUT_WEIGHTS = (10.0, 1.0, 1.0)
        pool = L.make_pool(train_eps, 20000, np.random.default_rng(seed), W.physics)
        net, _ = L.train("L-int", pool, steps=1500, batch=64, seed=seed)
        model = G.gated_model(net, "geo")
        det = t11c1b.make_net(seed)
        det.load_weights(str(HERE.parent / "T5" / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"))
        cal = next(r["calibration"] for r in cal_runs if r["seed"] == seed)
        calib = (np.array(cal["centers"]), np.array(cal["offsets"]))
        row = {"seed": seed}
        for arm in args.arms.split(","):
            rows = [run_episode(arm, ep, s, g, model, det, np.random.default_rng([seed, i, 12]), calib)
                    for i, (ep, s, g) in enumerate(episodes)]
            row[arm] = summarize(rows)
            print(f"[s{seed} {arm}] " + "，".join(f"{k} {v:.3f}" if isinstance(v, float) else f"{k} {v}" for k, v in row[arm].items()), flush=True)
        res.append(row)
        (out / "diag.json").write_text(json.dumps({"runs": res, "args": {k: str(v) for k, v in vars(args).items()}},
                                                  ensure_ascii=False, indent=1))
    print(f"[done] {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
