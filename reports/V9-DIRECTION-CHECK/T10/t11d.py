"""T11d（方向验证板，探索，不算证据）：集成 I2 合跑，把 T11a、T11b-2、T11c-2b 三项去真值放进同一个智能体。

部署时智能体不用：真值位姿、已知柱子地图、模拟器训练标签、结构化的盘检测。
  - 位姿与地图：T11a 的 slam（里程计 + 柱子第一次看到时入图 + 卡尔曼式位置修正；规划按 0.15 容差找目标）；
  - 动力学：T11b-2 的 self_iter（自己的检测与跟踪拼出的标签，速度平滑，用第一轮模型重新跟踪）；
  - 盘的检测：T11c-1b 检测器 + T11c-1c 解码，从真实相机位姿渲染、按估计位姿换到地图坐标系；
  - 跟踪：T11c-2b 的轨迹管理，σ 再加上位姿方差：σ_tot² = σ(r)² + P。
仍保留的真值依赖：柱子观测是结构化的（没有视觉柱子检测）；自监督标签的离线数据来自 S4 智能体的结构化检测；
朝向已知（指南针）；起点即地图原点；场地大小已知。
臂：struct90m、vism（= T11c-2b 两臂，复现核对）；slamvis_sim（slam + 视觉 + 模拟器标签）；
    full（全部去掉）；full_shift（full + 外观全换）；full_prior（full，但动力学换成手写规则）。
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T11d 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/t11d.py --out reports/V9-DIRECTION-CHECK/T10/t11d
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

ARMS = ("struct90m", "vism", "slamvis_sim", "full", "full_shift", "full_prior")


def vis_detect(det, a_true, a_est, heading, positions, pillars):
    """相机在真实位姿；检测换到地图坐标系时只能用估计位姿（朝向已知）。"""
    import mlx.core as mx
    cur = det.frame(a_true, heading, positions, pillars)
    prev = det.prev if det.prev is not None else cur
    det.prev = cur
    o = np.array(det.net(mx.array(t5.to_patches(np.stack([prev, cur])[None]))))[0]
    out = []
    for (fwd, left), _, _ in t11c1c.calibrated(o, det.centers, det.offs):
        out.append((a_est[0] + fwd * math.cos(heading) - left * math.sin(heading),
                    a_est[1] + fwd * math.sin(heading) + left * math.cos(heading)))
    return np.array(out).reshape(-1, 2)


def run_full(arm, ep, start, goal, model, det_net, rng, calib, sig_table):
    true_pil = ep.pillars
    a_true = start.copy()
    a_est, P = start.copy(), 0.0
    heading = math.atan2(goal[1] - start[1], goal[0] - start[0])
    est_map: list[list] = []
    sig_c, sig_s = sig_table
    pose_var = [0.0]
    sigma_fn = lambda r: float(math.sqrt(np.interp(r, sig_c, sig_s) ** 2 + pose_var[0]))  # noqa: E731
    tracker = t11c2b.ManagedTracker(model, t11a.pad_pillars(()), rng, sigma_fn, t11c2b.REGION["vism"])
    det = t11c2.VisualDetector(det_net, t5.SHIFT_ALL if arm == "full_shift" else None, calib)
    field, field_key = None, None
    pose_err, stuck = [], 0
    st = {"n_tracks": [], "near": 0, "near_tracked": 0, "vel_err": []}
    prev_near = {}
    for t in range(t10.MAX_STEPS):
        truth, vtrue = ep.steps[t].positions, ep.steps[t].velocities
        # ---- 柱子：入图与修正（同 t11a 的 slam）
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
        # ---- 盘：视觉检测 → 地图坐标系 → 轨迹管理
        z = vis_detect(det, a_true, a_est, heading, truth, true_pil)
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
                d = np.linalg.norm(mu[ks] - (q - a_true + a_est), axis=-1)     # 地图系里比，扣掉位姿误差
                i = int(np.argmin(d))
                if d[i] <= t11c2.COVER_D:
                    st["near_tracked"] += 1
                    ve = float(np.linalg.norm(vmu[ks[i]] - vtrue[j]))
                    st["vel_err"].append(ve); prev_near[j] = ve
        pred = tracker.predict(t10.H)
        # ---- 规划（同 t11a）
        key = (len(est_map), tuple(round(v, 1) for m in est_map for v in m[:2]))
        if key != field_key:
            field, field_key = t10.distance_field(goal, pillars), key
        h, s = t11a.plan(a_est, goal, field, pillars, pred)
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
        info = {"pose_err": pose_err, "stuck": stuck, "st": st}
        if dn.min() < t10.HIT:
            return "collision", info, int(np.argmin(dn)) in prev_near
        if np.linalg.norm(a_true - goal) < t10.REACH:
            return "success", info, None
    return "timeout", info, None


def summarize_full(res, sec):
    outc = [r[0] for r in res]
    coll = [r[2] for r in res if r[0] == "collision"]
    pe = [x for r in res for x in r[1]["pose_err"]]
    allv = sum((r[1]["st"]["vel_err"] for r in res), [])
    near = sum(r[1]["st"]["near"] for r in res); tr = sum(r[1]["st"]["near_tracked"] for r in res)
    return {"success": outc.count("success") / len(outc), "collision": outc.count("collision") / len(outc),
            "timeout": outc.count("timeout") / len(outc),
            "pose_err_mean": float(np.mean(pe)), "pose_err_max_mean": float(np.mean([max(r[1]["pose_err"]) for r in res])),
            "stuck_per_ep": float(np.mean([r[1]["stuck"] for r in res])),
            "tracks_per_step": float(np.mean(sum((r[1]["st"]["n_tracks"] for r in res), []))),
            "cover3": tr / max(near, 1),
            "near_vel_err_median": float(np.median(allv)) if allv else None,
            "collisions_tracked_frac": float(np.mean(coll)) if coll else None,
            "outcomes": outc, "sec": round(sec, 1)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--episodes", type=int, default=100)
    ap.add_argument("--samples", type=int, default=20000)
    ap.add_argument("--steps", type=int, default=1500)
    ap.add_argument("--n-train", type=int, default=40)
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
    arms = args.arms.split(",")
    episodes = [t10.setup_episode(i) for i in range(args.episodes)]
    train_eps = [W.generate_episode("dirchk-t10-train", i, 6) for i in range(max(args.n_train, args.n_train_self))]
    fr, _, ag, ps, vs = t11c1b.build(t11c1c.CAL_NS, args.n_cal, t5.EVAL_STRIDE, 3, list(t11c1c.CAL_KINDS), 8)
    cal_set = (fr, ag, ps, vs)
    cal_runs = json.loads((HERE.parent / "T5" / "t11c1c" / "results.json").read_text())["runs"]
    log(f"[data] {len(episodes)} 个评测回合，校准集 {len(ag)} 个样本；{time.time() - t0:.0f}s")
    rows = []
    for seed in (int(x) for x in args.seeds.split(",")):
        ts = time.time()
        L.ROLLOUT_WEIGHTS = (10.0, 1.0, 1.0)
        pool = L.make_pool(train_eps[:args.n_train], args.samples, np.random.default_rng(seed), W.physics)
        sim_net, _ = L.train("L-int", pool, steps=args.steps, batch=64, seed=seed)
        m_sim = G.gated_model(sim_net, "geo")
        row = {"seed": seed}
        if any(a in ("full", "full_shift") for a in arms):
            p_sm, i_sm = t11b2.pool_from(train_eps[:args.n_train_self], Mo.bounce, np.random.default_rng([seed, 8]), args.samples)
            sm_net, _ = L.train("L-int", p_sm, steps=args.steps, batch=64, seed=seed)
            p_it, i_it = t11b2.pool_from(train_eps[:args.n_train_self], G.gated_model(sm_net, "geo"),
                                         np.random.default_rng([seed, 9]), args.samples)
            it_net, _ = L.train("L-int", p_it, steps=args.steps, batch=64, seed=seed)
            m_self = G.gated_model(it_net, "geo")
            row["self_pool"] = {"smooth": i_sm, "iter": i_it}
            log(f"[s{seed}] 自监督池：平滑 {p_sm.size()}（接触占 {i_sm['contact_frac']:.3f}），迭代 {p_it.size()}（接触占 {i_it['contact_frac']:.3f}）")
        det = t11c1b.make_net(seed)
        ck = HERE.parent / "T5" / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"
        det.load_weights(str(ck))
        cal = next(r["calibration"] for r in cal_runs if r["seed"] == seed)
        calib = (np.array(cal["centers"]), np.array(cal["offsets"]))
        sc, ss, n_pairs = t11c2b.fit_sigma(det, calib, cal_set)
        row.update({"detector_sha256": hashlib.sha256(ck.read_bytes()).hexdigest(), "calibration": cal,
                    "sigma_table": {"centers": sc.tolist(), "sigma": ss.tolist(), "n_pairs": n_pairs}})
        log(f"[s{seed}] 模型与 σ(r) 就绪（{n_pairs} 对）；{time.time() - ts:.0f}s")
        for arm in arms:
            ta = time.time()
            if arm in ("struct90m", "vism"):
                res = [t11c2b.run_episode(arm, ep, s, g, m_sim, det, np.random.default_rng([seed, i, 12]), calib, (sc, ss))
                       for i, (ep, s, g) in enumerate(episodes)]
                row[arm] = t11c2b.summarize(res, time.time() - ta)
            else:
                model = {"slamvis_sim": m_sim, "full": m_self, "full_shift": m_self, "full_prior": Mo.bounce}[arm]
                res = [run_full(arm, ep, s, g, model, det, np.random.default_rng([seed, i, 13]), calib, (sc, ss))
                       for i, (ep, s, g) in enumerate(episodes)]
                row[arm] = summarize_full(res, time.time() - ta)
            v = row[arm]
            extra = f" 位姿误差 {v['pose_err_mean']:.3f} 卡住 {v['stuck_per_ep']:.2f}/回合" if "pose_err_mean" in v else ""
            log(f"[s{seed} {arm}] 成功 {v['success']:.2f} 撞上 {v['collision']:.2f} 超时 {v['timeout']:.2f} | 轨迹 {v['tracks_per_step']:.2f}"
                f" 3 米内覆盖 {v['cover3']:.3f} 近处速度误差 {v['near_vel_err_median']:.3f}{extra} ({v['sec']}s)")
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
