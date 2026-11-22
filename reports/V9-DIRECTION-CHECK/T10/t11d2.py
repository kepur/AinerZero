"""T11d-2（方向验证板，探索，不算证据）：合跑加大安全余量，在新回合上验证。

T11d 不成立（full / struct90m = 0.798）。诊断（t11d_diag.py，同一批回合）：规划间隔 SAFE 从 0.7 加到 0.85，
struct90m 不变（0.873 → 0.877），full 涨 0.06（0.697 → 0.757），比值到 0.863。诊断是在 T11d 的评测回合上做的，
所以这里换一批从没用过的回合（命名空间 dirchk-t11d2-eval，起终点随机数 [20261122, i]）再验。
  主做法：所有臂 SAFE = 0.85（撞上判定仍是 0.6）。
  另报 full_unc：SAFE 仍为 0.7，每条确认过的轨迹另加按不确定性的余量 min(0.3, 2·sqrt(P + σ_k²))，
             P 是位姿方差，σ_k 是该轨迹集成位置的标准差。
臂：struct90m、vism、full、full_shift、full_prior（以上 SAFE = 0.85），full_unc。
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T11d-2 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/t11d2.py --out reports/V9-DIRECTION-CHECK/T10/t11d2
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

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "T5"))

import t10  # noqa: E402
from t10 import G, L, Mo, W  # noqa: E402
import t5  # noqa: E402
import t11a  # noqa: E402
import t11b2  # noqa: E402
import t11c1b  # noqa: E402
import t11c1c  # noqa: E402
import t11c2  # noqa: E402
import t11c2b  # noqa: E402
import t11d  # noqa: E402

ARMS = ("struct90m", "vism", "full", "full_shift", "full_prior", "full_unc")
SAFE_MAIN = 0.85
UNC_K, UNC_CAP = 2.0, 0.3
EVAL_NS = "dirchk-t11d2-eval"


def setup_episode(i):
    """同 t10.setup_episode，只换命名空间与起终点随机数。"""
    ep = W.generate_episode(EVAL_NS, i, 6)
    rng = np.random.default_rng([20261122, i])
    pil = ep.pillars
    while True:
        s = rng.uniform(1, 9, 2); g = rng.uniform(1, 9, 2)
        if (t10.free_point(s, pil, 0.2) and t10.free_point(g, pil, 0.2) and np.linalg.norm(s - g) >= 5
                and np.linalg.norm(ep.steps[0].positions - s, axis=-1).min() > 1.0):
            return ep, s, g


def plan_unc(a, goal, field, pillars, pred, extra):
    """同 t11a.plan，但每条轨迹的间隔要求是 SAFE + extra[k]。"""
    best, best_score = None, math.inf
    fallback, fallback_clear = (0.0, 0.0), -math.inf
    for h, s in t10.CANDS:
        step = np.array([math.cos(h), math.sin(h)]) * s
        traj = a[None] + np.arange(1, t10.H + 1)[:, None] * step[None]
        ok = all(t10.free_point(q, pillars) for q in traj)
        if pred.shape[1]:
            dk = np.linalg.norm(traj[:, None, :] - pred, axis=-1).min(0)        # [k]
            clear = float((dk - extra).min())
        else:
            clear = math.inf
        if ok and clear > fallback_clear:
            fallback, fallback_clear = (h, s), clear
        if not ok or clear < t10.SAFE:
            continue
        reach = np.flatnonzero(np.linalg.norm(traj - goal, axis=-1) < t11a.PLAN_REACH)
        score = -1e3 + reach[0] if len(reach) else t10.map_dist(field, traj[-1], goal) + 0.01 * float(np.linalg.norm(traj[-1] - goal))
        if score < best_score:
            best, best_score = (h, s), score
    return best if best is not None else fallback


def run_full_unc(ep, start, goal, model, det_net, rng, calib, sig_table):
    """t11d.run_full 的 full 臂，规划换成 plan_unc；其余逐行相同。"""
    true_pil = ep.pillars
    a_true = start.copy()
    a_est, P = start.copy(), 0.0
    heading = math.atan2(goal[1] - start[1], goal[0] - start[0])
    est_map: list[list] = []
    sig_c, sig_s = sig_table
    pose_var = [0.0]
    sigma_fn = lambda r: float(math.sqrt(np.interp(r, sig_c, sig_s) ** 2 + pose_var[0]))  # noqa: E731
    tracker = t11c2b.ManagedTracker(model, t11a.pad_pillars(()), rng, sigma_fn, t11c2b.REGION["vism"])
    det = t11c2.VisualDetector(det_net, None, calib)
    field, field_key = None, None
    pose_err, stuck, extras = [], 0, []
    st = {"n_tracks": [], "near": 0, "near_tracked": 0, "vel_err": []}
    prev_near = {}
    for t in range(t10.MAX_STEPS):
        truth, vtrue = ep.steps[t].positions, ep.steps[t].velocities
        for k in t11a.visible_pillars(a_true, heading, true_pil):
            if rng.random() < W.P_MISS:
                continue
            cx, cy, r = true_pil[k]
            rel = np.array([cx, cy]) - a_true + rng.normal(0, t11a.OBS_SIGMA, 2)
            guess = a_est + rel
            j = min(range(len(est_map)), key=lambda i: np.hypot(*(np.array(est_map[i][:2]) - guess)), default=None)
            if j is not None and np.hypot(*(np.array(est_map[j][:2]) - guess)) < t11a.ASSOC:
                a_obs = np.array(est_map[j][:2]) - rel
                Rv = t11a.OBS_SIGMA ** 2 + est_map[j][3]
                a_est = (a_est * Rv + a_obs * P) / (P + Rv) if P + Rv > 0 else a_est
                P = P * Rv / (P + Rv)
            else:
                est_map.append([guess[0], guess[1], r, P + t11a.OBS_SIGMA ** 2])
        pillars = tuple((m[0], m[1], m[2]) for m in est_map)
        tracker.pillars = t11a.pad_pillars(pillars)
        pose_var[0] = P
        z = t11d.vis_detect(det, a_true, a_est, heading, truth, true_pil)
        tracker.step(z, a_est, heading)
        ks = [k for k in tracker.confirmed() if tracker.t - 1 - tracker.last[k] < t11c2.ACTIVE]
        st["n_tracks"].append(len(tracker.confirmed()))
        mu, vmu = (tracker.P.mean(0), tracker.V.mean(0)) if tracker.P.shape[1] else (np.zeros((0, 2)), np.zeros((0, 2)))
        prev_near = {}
        for j, q in enumerate(truth):
            if np.linalg.norm(q - a_true) > t11c2.COVER_R:
                continue
            st["near"] += 1
            if ks:
                d = np.linalg.norm(mu[ks] - (q - a_true + a_est), axis=-1)
                i = int(np.argmin(d))
                if d[i] <= t11c2.COVER_D:
                    st["near_tracked"] += 1
                    ve = float(np.linalg.norm(vmu[ks[i]] - vtrue[j]))
                    st["vel_err"].append(ve); prev_near[j] = ve
        pred = tracker.predict(t10.H)
        conf = tracker.confirmed()
        sk = np.array([float(np.sqrt(tracker.P[:, k].var(0).mean())) for k in conf]) if conf else np.zeros(0)
        extra = np.minimum(UNC_CAP, UNC_K * np.sqrt(P + sk ** 2))
        extras += extra.tolist()
        key = (len(est_map), tuple(round(v, 1) for m in est_map for v in m[:2]))
        if key != field_key:
            field, field_key = t10.distance_field(goal, pillars), key
        h, s = plan_unc(a_est, goal, field, pillars, pred, extra)
        if s > 0:
            heading = h
            cmd = np.array([math.cos(h), math.sin(h)]) * s
            a_est = a_est + cmd
            P += t11a.MOTION_SIGMA ** 2
            new_true = a_true + cmd + rng.normal(0, t11a.MOTION_SIGMA, 2)
            if t10.free_point(new_true, true_pil):
                a_true = new_true
            else:
                stuck += 1
        pose_err.append(float(np.linalg.norm(a_est - a_true)))
        dn = np.linalg.norm(ep.steps[t + 1].positions - a_true, axis=-1)
        info = {"pose_err": pose_err, "stuck": stuck, "st": st, "extras": extras}
        if dn.min() < t10.HIT:
            return "collision", info, int(np.argmin(dn)) in prev_near
        if np.linalg.norm(a_true - goal) < t10.REACH:
            return "success", info, None
    return "timeout", info, None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--episodes", type=int, default=100)
    ap.add_argument("--samples", type=int, default=20000)
    ap.add_argument("--steps", type=int, default=1500)
    ap.add_argument("--n-train-self", type=int, default=400)
    ap.add_argument("--n-cal", type=int, default=t5.N_EVAL)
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
    safe0 = t10.SAFE
    arms = args.arms.split(",")
    episodes = [setup_episode(i) for i in range(args.episodes)]
    train_eps = [W.generate_episode("dirchk-t10-train", i, 6) for i in range(max(40, args.n_train_self))]
    fr, _, ag, ps, vs = t11c1b.build(t11c1c.CAL_NS, args.n_cal, t5.EVAL_STRIDE, 3, list(t11c1c.CAL_KINDS), 8)
    cal_runs = json.loads((HERE.parent / "T5" / "t11c1c" / "results.json").read_text())["runs"]
    log(f"[data] {EVAL_NS} {len(episodes)} 个新回合，校准集 {len(ag)} 个样本；{time.time() - t0:.0f}s")
    rows = []
    for seed in (int(x) for x in args.seeds.split(",")):
        ts = time.time()
        L.ROLLOUT_WEIGHTS = (10.0, 1.0, 1.0)          # 与 t11d.main 相同的建模顺序
        sim_net, _ = L.train("L-int", L.make_pool(train_eps[:40], args.samples, np.random.default_rng(seed), W.physics),
                             steps=args.steps, batch=64, seed=seed)
        m_sim = G.gated_model(sim_net, "geo")
        p_sm, _ = t11b2.pool_from(train_eps[:args.n_train_self], Mo.bounce, np.random.default_rng([seed, 8]), args.samples)
        sm_net, _ = L.train("L-int", p_sm, steps=args.steps, batch=64, seed=seed)
        p_it, _ = t11b2.pool_from(train_eps[:args.n_train_self], G.gated_model(sm_net, "geo"), np.random.default_rng([seed, 9]), args.samples)
        it_net, _ = L.train("L-int", p_it, steps=args.steps, batch=64, seed=seed)
        m_self = G.gated_model(it_net, "geo")
        det = t11c1b.make_net(seed)
        ck = HERE.parent / "T5" / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"
        det.load_weights(str(ck))
        cal = next(r["calibration"] for r in cal_runs if r["seed"] == seed)
        calib = (np.array(cal["centers"]), np.array(cal["offsets"]))
        sc, ss, n_pairs = t11c2b.fit_sigma(det, calib, (fr, ag, ps, vs))
        row = {"seed": seed, "detector_sha256": hashlib.sha256(ck.read_bytes()).hexdigest(),
               "sigma_table": {"centers": sc.tolist(), "sigma": ss.tolist(), "n_pairs": n_pairs}}
        log(f"[s{seed}] 模型与 σ(r) 就绪；{time.time() - ts:.0f}s")
        for arm in arms:
            ta = time.time()
            t10.SAFE = safe0 if arm == "full_unc" else SAFE_MAIN
            try:
                if arm in ("struct90m", "vism"):
                    res = [t11c2b.run_episode(arm, ep, s, g, m_sim, det, np.random.default_rng([seed, i, 12]), calib, (sc, ss))
                           for i, (ep, s, g) in enumerate(episodes)]
                    v = t11c2b.summarize(res, time.time() - ta)
                elif arm == "full_unc":
                    res = [run_full_unc(ep, s, g, m_self, det, np.random.default_rng([seed, i, 13]), calib, (sc, ss))
                           for i, (ep, s, g) in enumerate(episodes)]
                    v = t11d.summarize_full(res, time.time() - ta)
                    ex = [x for r in res for x in r[1]["extras"]]
                    v["extra_mean"] = float(np.mean(ex)) if ex else 0.0
                    v["extra_capped_frac"] = float(np.mean(np.array(ex) >= UNC_CAP - 1e-12)) if ex else 0.0
                else:
                    model = m_self if arm in ("full", "full_shift") else Mo.bounce
                    res = [t11d.run_full(arm, ep, s, g, model, det, np.random.default_rng([seed, i, 13]), calib, (sc, ss))
                           for i, (ep, s, g) in enumerate(episodes)]
                    v = t11d.summarize_full(res, time.time() - ta)
            finally:
                t10.SAFE = safe0
            row[arm] = v
            extra = f" 位姿误差 {v['pose_err_mean']:.3f} 卡住 {v['stuck_per_ep']:.2f}/回合" if "pose_err_mean" in v else ""
            if "extra_mean" in v:
                extra += f" 附加余量均值 {v['extra_mean']:.3f}（封顶占 {v['extra_capped_frac']:.2f}）"
            log(f"[s{seed} {arm}] 成功 {v['success']:.2f} 撞上 {v['collision']:.2f} 超时 {v['timeout']:.2f} | 轨迹 {v['tracks_per_step']:.2f}"
                f" 近处速度误差 {v['near_vel_err_median']:.3f}{extra} ({v['sec']}s)")
        rows.append(row)
        (out / "results.json").write_text(json.dumps({"runs": rows, "args": {k: str(v) for k, v in vars(args).items()}},
                                                     ensure_ascii=False, indent=1))
    s = lambda a: float(np.mean([r[a]["success"] for r in rows]))  # noqa: E731
    if all(a in arms for a in ("struct90m", "full", "full_shift")):
        r1, r2 = s("full") / max(s("struct90m"), 1e-9), s("full_shift") / max(s("full"), 1e-9)
        verdict = {"full": s("full"), "struct90m": s("struct90m"), "full_shift": s("full_shift"),
                   "ratio_full_struct90m": r1, "ratio_shift_full": r2, "pass": bool(r1 >= 0.85 and r2 >= 0.95)}
        log(f"[判定] full {s('full'):.3f} / struct90m {s('struct90m'):.3f} = {r1:.3f}；full_shift / full = {r2:.3f} → "
            f"{'成立' if verdict['pass'] else '不成立'}")
        (out / "results.json").write_text(json.dumps({"runs": rows, "verdict": verdict,
                                                     "args": {k: str(v) for k, v in vars(args).items()}},
                                                    ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
