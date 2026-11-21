"""T11c-2（方向验证板，探索，不算证据）：视觉检测接进集成任务（集成 I2 第三步后半）。

沿用 t10 的世界、任务、规划器与门控动力学；位姿用真值（只换检测）。四个臂：
  struct180  结构化检测，视野 180°（= T10 learned）
  struct90   结构化检测，视野 90°（视野对照）
  vis        S5 渲染器从智能体位姿画两帧 → T11c-1b 的检测器（同种子检查点）按 T11c-1c 解码（阈值 p' > 10/11、
             该种子在校准集上拟合的距离校准）→ 检测换到地图坐标系；默认外观
  vis_shift  同 vis，外观全换（SHIFT_ALL）
视觉臂的跟踪器观测噪声改为 0.2。判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T11c-2 细化。
另报跟踪质量：每步 3 米内真盘中有活跃轨迹（5 步内更新过）落在 0.5 以内的比例，以及离所有真盘都超过 1.0 的活跃轨迹数。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/t11c2.py --out reports/V9-DIRECTION-CHECK/T10/t11c2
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
import hashlib  # noqa: E402
import t5  # noqa: E402
import t11c1b  # noqa: E402
import t11c1c  # noqa: E402

ARMS = ("struct180", "struct90", "vis", "vis_shift")
VIS_SIGMA = 0.2
ACTIVE, COVER_R, COVER_D, GHOST_D = 5, 3.0, 0.5, 1.0


def detect90(agent, heading, positions, pillars, rng):
    z = []
    for q in positions:
        d = q - agent
        rel = (math.atan2(d[1], d[0]) - heading + math.pi) % (2 * math.pi) - math.pi
        if (abs(rel) <= math.pi / 4 and W.in_view((float(agent[0]), float(agent[1]), heading), q, pillars)
                and rng.random() > W.P_MISS):
            z.append(q + rng.normal(0, W.SIGMA, 2))
    return np.array(z).reshape(-1, 2)


class VisualDetector:
    def __init__(self, net, appearance, calib):
        self.net, self.appearance, self.prev = net, appearance, None
        self.centers, self.offs = calib

    def frame(self, agent, heading, positions, pillars):
        kw = {} if self.appearance is None else {"appearance": self.appearance}
        img, _ = t5.render((float(agent[0]), float(agent[1]), heading), positions, pillars, width=224, height=224, **kw)
        return t5.to_uint8(img)

    def __call__(self, agent, heading, positions, pillars):
        import mlx.core as mx
        cur = self.frame(agent, heading, positions, pillars)
        prev = self.prev if self.prev is not None else cur
        self.prev = cur
        x = mx.array(t5.to_patches(np.stack([prev, cur])[None]))
        o = np.array(self.net(x))[0]
        out = []
        for (fwd, left), _, _ in t11c1c.calibrated(o, self.centers, self.offs):
            out.append((agent[0] + fwd * math.cos(heading) - left * math.sin(heading),
                        agent[1] + fwd * math.sin(heading) + left * math.cos(heading)))
        return np.array(out).reshape(-1, 2)


def track_quality(tracker, a, truth):
    if tracker.P.shape[1] == 0:
        act = np.zeros((0, 2))
    else:
        keep = [k for k in range(tracker.P.shape[1]) if tracker.t - 1 - tracker.last[k] < ACTIVE]
        act = tracker.P.mean(0)[keep]
    near = [q for q in truth if np.linalg.norm(q - a) <= COVER_R]
    cov = [bool(len(act) and np.linalg.norm(act - q, axis=-1).min() <= COVER_D) for q in near]
    ghosts = int(sum(np.linalg.norm(truth - x, axis=-1).min() > GHOST_D for x in act))
    return cov, ghosts


def run_episode(arm, ep, start, goal, model, det_net, rng, calib=None):
    pil = ep.pillars
    field = t10.distance_field(goal, pil)
    a = start.copy()
    heading = math.atan2(goal[1] - a[1], goal[0] - a[0])
    vis = arm.startswith("vis")
    cfg = FL.FilterConfig(obs_sigma=VIS_SIGMA) if vis else FL.FilterConfig()
    tracker = t10.OnlineTracker(model, pil, rng, cfg)
    detector = VisualDetector(det_net, t5.SHIFT_ALL if arm == "vis_shift" else None, calib) if vis else None
    n_det, cover, ghosts = [], [], []
    for t in range(t10.MAX_STEPS):
        truth = ep.steps[t].positions
        if arm == "struct180":
            z = t10.detect(a, heading, truth, pil, rng)
        elif arm == "struct90":
            z = detect90(a, heading, truth, pil, rng)
        else:
            z = detector(a, heading, truth, pil)
        n_det.append(len(z))
        tracker.step(z)
        c, g_ = track_quality(tracker, a, truth)
        cover += c; ghosts.append(g_)
        pred = tracker.predict(t10.H)
        h, s = t10.plan(a, goal, field, pil, pred)
        if s > 0:
            heading = h
            a = a + np.array([math.cos(h), math.sin(h)]) * s
        if np.linalg.norm(ep.steps[t + 1].positions - a, axis=-1).min() < t10.HIT:
            return {"outcome": "collision", "steps": t + 1, "dets_per_step": float(np.mean(n_det)), "cover": cover, "ghosts": float(np.mean(ghosts))}
        if np.linalg.norm(a - goal) < t10.REACH:
            return {"outcome": "success", "steps": t + 1, "dets_per_step": float(np.mean(n_det)), "cover": cover, "ghosts": float(np.mean(ghosts))}
    return {"outcome": "timeout", "steps": t10.MAX_STEPS, "dets_per_step": float(np.mean(n_det)), "cover": cover, "ghosts": float(np.mean(ghosts))}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--episodes", type=int, default=100)
    ap.add_argument("--samples", type=int, default=20000)
    ap.add_argument("--steps", type=int, default=1500)
    ap.add_argument("--n-train", type=int, default=40)
    ap.add_argument("--det-dir", type=Path, default=HERE.parent / "T5" / "t11c1b" / "ckpt")
    ap.add_argument("--calib", type=Path, default=HERE.parent / "T5" / "t11c1c" / "results.json")
    ap.add_argument("--allow-untrained-detector", action="store_true", help="只给冒烟用")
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
        det = t11c1b.make_net(seed)
        ck = args.det_dir / f"detb-s{seed}.safetensors"
        if ck.exists():
            det.load_weights(str(ck))
            ck_sha = hashlib.sha256(ck.read_bytes()).hexdigest()
        elif args.allow_untrained_detector:
            log(f"[s{seed}] 警告：找不到检测器 {ck}，视觉臂用未训练的网络（只应出现在冒烟里）")
            ck_sha = None
        else:
            raise FileNotFoundError(ck)
        cal = next(r["calibration"] for r in json.loads(args.calib.read_text())["runs"] if r["seed"] == seed)
        calib = (np.array(cal["centers"]), np.array(cal["offsets"]))
        row = {"seed": seed, "detector": str(ck), "detector_sha256": ck_sha, "calibration": cal}
        for arm in args.arms.split(","):
            ts = time.time()
            res = [run_episode(arm, ep, s, g, model, det, np.random.default_rng([seed, i, 12]), calib) for i, (ep, s, g) in enumerate(episodes)]
            outc = [r["outcome"] for r in res]
            row[arm] = {"success": outc.count("success") / len(outc), "collision": outc.count("collision") / len(outc),
                        "timeout": outc.count("timeout") / len(outc), "dets_per_step": float(np.mean([r["dets_per_step"] for r in res])),
                        "cover3": float(np.mean(sum((r["cover"] for r in res), []) or [0.0])),
                        "ghosts_per_step": float(np.mean([r["ghosts"] for r in res])),
                        "outcomes": outc, "sec": round(time.time() - ts, 1)}
            v = row[arm]
            log(f"[s{seed} {arm}] 成功 {v['success']:.2f} 撞上 {v['collision']:.2f} 超时 {v['timeout']:.2f} | 每步检测 {v['dets_per_step']:.2f}"
                f" 3 米内覆盖 {v['cover3']:.3f} 幽灵轨迹 {v['ghosts_per_step']:.2f} ({v['sec']}s)")
        rows.append(row)
        (out / "results.json").write_text(json.dumps({"runs": rows, "args": {k: str(v) for k, v in vars(args).items()}},
                                                     ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
