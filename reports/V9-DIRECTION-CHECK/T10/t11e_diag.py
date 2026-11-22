"""T11e 诊断（方向验证板，探索，不算证据）：学到的动力学在合跑里为什么没用，先确定速度准了能多出多少。

在 T11d-2 的回合（dirchk-t11d2-eval）上做，模型、检测器、σ(r)、随机数流与 T11d-2 逐位相同，SAFE = 0.85，只推理。
回合循环逐行照抄 t11c2b.run_episode（结构化 90°）与 t11d.run_full（合跑），只多两样，都不消耗随机数：
  - 速度给真值（臂名带 _vo）：每步跟踪更新后，离某个真盘 0.5 以内的轨迹，集成速度均值换成真速度，离散度保留；
  - 诊断记录：3 米内被跟踪的盘的速度误差（按轨迹年龄、离上次接触的步数分箱），以及用真值身份连起来的检测序列
    （多帧最小二乘速度、相邻帧误差相关）。
做法与怎么读见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T11e 诊断细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/t11e_diag.py --out reports/V9-DIRECTION-CHECK/T10/t11e-diag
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
from t10 import G, L, Mo, W  # noqa: E402
import t5  # noqa: E402
import t11a  # noqa: E402
import t11b2  # noqa: E402
import t11c1b  # noqa: E402
import t11c1c  # noqa: E402
import t11c2  # noqa: E402
import t11c2b  # noqa: E402
import t11d2  # noqa: E402

ARMS = ("struct90m", "struct90m_prior", "full", "full_prior", "full_sim", "full_vo", "full_prior_vo", "full_sim_vo")
SAFE_DIAG = 0.85
CONTACT_DV = 1e-3
AGE_EDGES = (0, 3, 6, 11, 21)
LS_WINDOWS = (3, 5, 10)
NEVER = 10 ** 6


def since_contact(ep, n):
    """since[t, j]：盘 j 在 t 时离上次速度突变（接触）的步数；回合里还没接触过记 NEVER。"""
    V = np.stack([ep.steps[t].velocities for t in range(n)])
    last = np.full(V.shape[1], -NEVER)
    out = np.zeros((n, V.shape[1]), int)
    for t in range(n):
        if t > 0:
            last[np.linalg.norm(V[t] - V[t - 1], axis=-1) > CONTACT_DV] = t
        out[t] = np.minimum(t - last, NEVER)
    return out


def apply_oracle_velocity(tracker, truth_map, vtrue):
    if not tracker.P.shape[1]:
        return
    mu = tracker.P.mean(0)
    for k in range(mu.shape[0]):
        d = np.linalg.norm(truth_map - mu[k], axis=-1)
        j = int(np.argmin(d))
        if d[j] <= t11c2.COVER_D:
            tracker.V[:, k] += vtrue[j] - tracker.V[:, k].mean(0)


def record(tracker, rec, t, truth_map, vtrue, rng_dist, since, z):
    ks = [k for k in tracker.confirmed() if tracker.t - 1 - tracker.last[k] < t11c2.ACTIVE]
    mu, vmu = (tracker.P.mean(0), tracker.V.mean(0)) if tracker.P.shape[1] else (np.zeros((0, 2)), np.zeros((0, 2)))
    prev_near = {}
    for j, q in enumerate(truth_map):
        if rng_dist[j] > t11c2.COVER_R:
            continue
        rec["near"] += 1
        if ks:
            d = np.linalg.norm(mu[ks] - q, axis=-1)
            i = int(np.argmin(d))
            if d[i] <= t11c2.COVER_D:
                ve = float(np.linalg.norm(vmu[ks[i]] - vtrue[j]))
                rec["trk"].append((tracker.t - 1 - tracker.born[ks[i]], int(since[t, j]), ve))
                prev_near[j] = ve
    best = {}
    for zz in z:
        d = np.linalg.norm(truth_map - zz, axis=-1)
        j = int(np.argmin(d))
        if d[j] <= t11c2.COVER_D and (j not in best or d[j] < best[j][0]):
            best[j] = (float(d[j]), zz - truth_map[j], zz)
    for j, (_, e, zz) in best.items():
        rec["det"].append((t, j, float(zz[0]), float(zz[1]), float(e[0]), float(e[1]), float(rng_dist[j])))
    return prev_near


def run(arm, ep, start, goal, model, det_net, rng, calib, sig_table):
    vo = arm.endswith("_vo")
    since = since_contact(ep, t10.MAX_STEPS + 1)
    rec = {"near": 0, "trk": [], "det": []}
    prev_near = {}
    if arm.startswith("struct"):
        # ---- 照抄 t11c2b.run_episode 的 struct90m
        pil = ep.pillars
        field = t10.distance_field(goal, pil)
        a = start.copy()
        heading = math.atan2(goal[1] - a[1], goal[0] - a[0])
        tracker = t11c2b.ManagedTracker(model, pil, rng, lambda r: W.SIGMA, t11c2b.REGION["struct90m"])
        for t in range(t10.MAX_STEPS):
            truth, vtrue = ep.steps[t].positions, ep.steps[t].velocities
            z = t11c2.detect90(a, heading, truth, pil, rng)
            tracker.step(z, a, heading)
            if vo:
                apply_oracle_velocity(tracker, truth, vtrue)
            prev_near = record(tracker, rec, t, truth, vtrue, np.linalg.norm(truth - a, axis=-1), since, z)
            pred = tracker.predict(t10.H)
            h, s = t10.plan(a, goal, field, pil, pred)
            if s > 0:
                heading = h
                a = a + np.array([math.cos(h), math.sin(h)]) * s
            dn = np.linalg.norm(ep.steps[t + 1].positions - a, axis=-1)
            if dn.min() < t10.HIT:
                return "collision", rec, int(np.argmin(dn)) in prev_near, ep, since
            if np.linalg.norm(a - goal) < t10.REACH:
                return "success", rec, None, ep, since
        return "timeout", rec, None, ep, since
    # ---- 照抄 t11d.run_full（det 不换外观）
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
    rec["pose_err"] = []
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
        z = t11d_vis_detect(det, a_true, a_est, heading, truth, true_pil)
        tracker.step(z, a_est, heading)
        truth_map = truth - a_true + a_est
        if vo:
            apply_oracle_velocity(tracker, truth_map, vtrue)
        prev_near = record(tracker, rec, t, truth_map, vtrue, np.linalg.norm(truth - a_true, axis=-1), since, z)
        pred = tracker.predict(t10.H)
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
        rec["pose_err"].append(float(np.linalg.norm(a_est - a_true)))
        dn = np.linalg.norm(ep.steps[t + 1].positions - a_true, axis=-1)
        if dn.min() < t10.HIT:
            return "collision", rec, int(np.argmin(dn)) in prev_near, ep, since
        if np.linalg.norm(a_true - goal) < t10.REACH:
            return "success", rec, None, ep, since
    return "timeout", rec, None, ep, since


def t11d_vis_detect(det, a_true, a_est, heading, positions, pillars):
    import t11d
    return t11d.vis_detect(det, a_true, a_est, heading, positions, pillars)


def bin_label(x):
    for lo, hi in zip(AGE_EDGES, AGE_EDGES[1:] + (None,)):
        if hi is None or x < hi:
            return f"{lo}+" if hi is None else f"{lo}-{hi - 1}"


def det_stats(res):
    """检测序列：多帧最小二乘速度误差（窗口内无接触、t 时 3 米内）与相邻帧误差。"""
    ls = {w: [] for w in LS_WINDOWS}
    e_abs, de_abs, num, den1, den2 = [], [], 0.0, 0.0, 0.0
    for _, rec, _, ep, since in res:
        by = {}
        for t, j, zx, zy, ex, ey, r in rec["det"]:
            by.setdefault(j, {})[t] = (np.array([zx, zy]), np.array([ex, ey]), r)
        for j, seq in by.items():
            for t, (_, e, r) in seq.items():
                e_abs.append(float(np.linalg.norm(e)))
                if t + 1 in seq and since[t + 1, j] > 0:
                    e2 = seq[t + 1][1]
                    de_abs.append(float(np.linalg.norm(e2 - e)))
                    num += float(e @ e2); den1 += float(e @ e); den2 += float(e2 @ e2)
                if r > t11c2.COVER_R:
                    continue
                for w in LS_WINDOWS:
                    ts = [s for s in range(t - w + 1, t + 1) if s in seq]
                    if len(ts) < max(2, w - 1) or since[t, j] < w:
                        continue
                    tt = np.array(ts, float) * W.DT
                    Z = np.stack([seq[s][0] for s in ts])
                    tc = tt - tt.mean()
                    v = (tc[:, None] * (Z - Z.mean(0))).sum(0) / (tc @ tc)
                    ls[w].append(float(np.linalg.norm(v - ep.steps[t].velocities[j])))
    med = lambda x: float(np.median(x)) if x else None  # noqa: E731
    return {"det_err_median": med(e_abs), "det_step_diff_median": med(de_abs),
            "lag1_corr": num / math.sqrt(max(den1 * den2, 1e-12)),
            "diff_ratio_vs_indep": (med(de_abs) / (math.sqrt(2) * med(e_abs))) if e_abs and de_abs else None,
            "ls_vel_err_median": {str(w): med(ls[w]) for w in LS_WINDOWS},
            "ls_n": {str(w): len(ls[w]) for w in LS_WINDOWS}}


def trk_stats(res):
    trk = [x for r in res for x in r[1]["trk"]]
    out = {"near_vel_err_median": float(np.median([x[2] for x in trk])) if trk else None, "n": len(trk),
           "cover3": len(trk) / max(sum(r[1]["near"] for r in res), 1), "by_age": {}, "by_since_contact": {},
           "clean": {}}
    for key, idx in (("by_age", 0), ("by_since_contact", 1)):
        groups = {}
        for x in trk:
            groups.setdefault(bin_label(x[idx]), []).append(x[2])
        out[key] = {k: {"median": float(np.median(v)), "n": len(v), "frac": len(v) / len(trk)} for k, v in groups.items()}
    for w in LS_WINDOWS:          # 与最小二乘对照：年龄 ≥ w 且离上次接触 ≥ w
        sel = [x[2] for x in trk if x[0] >= w and x[1] >= w]
        out["clean"][str(w)] = {"median": float(np.median(sel)) if sel else None, "n": len(sel)}
    sel = [x[2] for x in trk if x[0] > 10 and x[1] > 10]
    out["clean"]["age>10,since>10"] = {"median": float(np.median(sel)) if sel else None, "n": len(sel)}
    return out


def summarize(res, sec):
    outc = [r[0] for r in res]
    coll = [r[2] for r in res if r[0] == "collision"]
    v = {"success": outc.count("success") / len(outc), "collision": outc.count("collision") / len(outc),
         "timeout": outc.count("timeout") / len(outc),
         "collisions_tracked_frac": float(np.mean(coll)) if coll else None, "outcomes": outc, "sec": round(sec, 1)}
    if "pose_err" in res[0][1]:
        v["pose_err_mean"] = float(np.mean([x for r in res for x in r[1]["pose_err"]]))
    v["track"] = trk_stats(res)
    v["detections"] = det_stats(res)
    return v


def paired(rows, a, b):
    w = l = 0
    for r in rows:
        for x, y in zip(r[a]["outcomes"], r[b]["outcomes"]):
            w += x == "success" and y != "success"; l += x != "success" and y == "success"
    return w, l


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
    ref = {r["seed"]: r for r in json.loads((HERE / "t11d2" / "results.json").read_text())["runs"]}
    episodes = [t11d2.setup_episode(i) for i in range(args.episodes)]
    train_eps = [W.generate_episode("dirchk-t10-train", i, 6) for i in range(max(40, args.n_train_self))]
    fr, _, ag, ps, vs = t11c1b.build(t11c1c.CAL_NS, args.n_cal, t5.EVAL_STRIDE, 3, list(t11c1c.CAL_KINDS), 8)
    cal_runs = json.loads((HERE.parent / "T5" / "t11c1c" / "results.json").read_text())["runs"]
    nc = [int((since_contact(ep, t10.MAX_STEPS + 1)[1:] == 0).sum()) for ep, _, _ in episodes]
    log(f"[data] {t11d2.EVAL_NS} {len(episodes)} 个回合（与 T11d-2 相同），每回合前 150 步接触 {np.mean(nc):.1f} 次；"
        f"{time.time() - t0:.0f}s")
    rows = []
    for seed in (int(x) for x in args.seeds.split(",")):
        ts = time.time()
        L.ROLLOUT_WEIGHTS = (10.0, 1.0, 1.0)          # 与 t11d2.main 相同的建模顺序，模型逐位相同
        sim_net, _ = L.train("L-int", L.make_pool(train_eps[:40], args.samples, np.random.default_rng(seed), W.physics),
                             steps=args.steps, batch=64, seed=seed)
        m_sim = G.gated_model(sim_net, "geo")
        p_sm, _ = t11b2.pool_from(train_eps[:args.n_train_self], Mo.bounce, np.random.default_rng([seed, 8]), args.samples)
        sm_net, _ = L.train("L-int", p_sm, steps=args.steps, batch=64, seed=seed)
        p_it, _ = t11b2.pool_from(train_eps[:args.n_train_self], G.gated_model(sm_net, "geo"), np.random.default_rng([seed, 9]), args.samples)
        it_net, _ = L.train("L-int", p_it, steps=args.steps, batch=64, seed=seed)
        m_self = G.gated_model(it_net, "geo")
        det = t11c1b.make_net(seed)
        det.load_weights(str(HERE.parent / "T5" / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"))
        cal = next(r["calibration"] for r in cal_runs if r["seed"] == seed)
        calib = (np.array(cal["centers"]), np.array(cal["offsets"]))
        sc, ss, _ = t11c2b.fit_sigma(det, calib, (fr, ag, ps, vs))
        log(f"[s{seed}] 模型与 σ(r) 就绪；{time.time() - ts:.0f}s")
        models = {"struct90m": m_sim, "struct90m_prior": Mo.bounce, "full": m_self, "full_prior": Mo.bounce,
                  "full_sim": m_sim, "full_vo": m_self, "full_prior_vo": Mo.bounce, "full_sim_vo": m_sim}
        row = {"seed": seed}
        for arm in arms:
            ta = time.time()
            t10.SAFE = SAFE_DIAG
            try:
                tag = 12 if arm.startswith("struct") else 13
                res = [run(arm, ep, s, g, models[arm], det, np.random.default_rng([seed, i, tag]), calib, (sc, ss))
                       for i, (ep, s, g) in enumerate(episodes)]
            finally:
                t10.SAFE = safe0
            v = summarize(res, time.time() - ta)
            row[arm] = v
            rp = ""
            if arm in ref.get(seed, {}):
                same = v["outcomes"] == ref[seed][arm]["outcomes"]
                v["repro_t11d2"] = same
                rp = f" | 与 T11d-2 逐回合{'相同' if same else '不同'}"
            tr, dd = v["track"], v["detections"]
            log(f"[s{seed} {arm}] 成功 {v['success']:.2f} 撞上 {v['collision']:.2f} 超时 {v['timeout']:.2f} | 近处速度误差 "
                f"{tr['near_vel_err_median']:.3f}（年龄>10 且接触后>10：{tr['clean']['age>10,since>10']['median']}）"
                f" 检测 10 帧最小二乘 {dd['ls_vel_err_median']['10']} 相邻帧相关 {dd['lag1_corr']:.2f}{rp} ({v['sec']}s)")
        rows.append(row)
        (out / "diag.json").write_text(json.dumps({"runs": rows, "args": {k: str(v) for k, v in vars(args).items()}},
                                                  ensure_ascii=False, indent=1))
    s = lambda a: float(np.mean([r[a]["success"] for r in rows]))  # noqa: E731
    summary = {"mean_success": {a: s(a) for a in arms}, "paired": {}}
    for a, b in (("struct90m", "struct90m_prior"), ("full", "full_prior"), ("full_sim", "full_prior"),
                 ("full_vo", "full_prior_vo"), ("full_sim_vo", "full_prior_vo"), ("full_vo", "full"),
                 ("full_sim_vo", "full_sim"), ("full_prior_vo", "full_prior")):
        if a in arms and b in arms:
            w, l = paired(rows, a, b)
            summary["paired"][f"{a} vs {b}"] = {"diff": s(a) - s(b), "wins": w, "losses": l}
            log(f"[对比] {a} − {b} = {s(a) - s(b):+.3f}（配对 {w} 比 {l}）")
    (out / "diag.json").write_text(json.dumps({"runs": rows, "summary": summary,
                                              "args": {k: str(v) for k, v in vars(args).items()}}, ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
