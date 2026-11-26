"""T11c-2b（方向验证板，探索，不算证据）：跟踪器改用适配噪声传感器的轨迹管理，所有臂同一套。

T11c-2 的诊断：视觉检测在近处覆盖够，但跟踪器是给噪声 0.05 的传感器配的（固定门限 0.6、各向同性 0.2、
不确认新轨迹、不删除旧轨迹），视觉误差随距离变大、带 1–2.5 的离群点，于是重复/幽灵轨迹多、速度被污染。
本脚本的轨迹管理（判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T11c-2b 细化）：
  1. 按距离的观测噪声 σ(r)：结构化 0.05；视觉每个种子在校准集 dirchk-t11c1c-cal 上按 T11c-1c 解码的残差拟合
     （按检测距离 1 米分箱，σ = 残差中位数 / 1.177，每箱 ≥ 20 对，箱中心之间插值，两端取常数，下限 0.05）；
  2. 门限 max(0.6, 3σ(r)) + 1.5·DT·(t − last)；
  3. 确认：新轨迹在建起后的 3 步内（含当步）被关联到 2 次才确认，否则删除；规划器只用确认过的轨迹；
  4. 删除：确认过的轨迹，预测落在传感器可靠区（struct180 为 180°、7 米；struct90 为 90°、7 米；视觉为 90°、5 米；
     不被柱子挡住）里却连续 3 步没关联到检测，就删除。
世界、回合、动力学模型、检测器与 T11c-2 相同。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/t11c2b.py --out reports/V9-DIRECTION-CHECK/T10/t11c2b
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
from t10 import FL, G, L, W  # noqa: E402
import t5  # noqa: E402
import t11c1  # noqa: E402
import t11c1b  # noqa: E402
import t11c1c  # noqa: E402
import t11c2  # noqa: E402
from ainerzero.v9.experiments.s4.assign import hungarian  # noqa: E402

ARMS = ("struct180m", "struct90m", "vism", "vis_shiftm")
REGION = {"struct180m": (math.pi / 2, 7.0), "struct90m": (math.pi / 4, 7.0),
          "vism": (math.pi / 4, 5.0), "vis_shiftm": (math.pi / 4, 5.0)}
CONFIRM_HITS, CONFIRM_WINDOW, DELETE_MISSES = 2, 3, 3
SIG_BIN, SIG_MIN_PAIRS, SIG_FLOOR = 1.0, 20, 0.05


class ManagedTracker:
    def __init__(self, model, pillars, rng, sigma_fn, region, cfg=FL.FilterConfig()):
        self.model, self.pillars, self.rng, self.cfg = model, pillars, rng, cfg
        self.sigma_fn, (self.half_fov, self.rmax) = sigma_fn, region
        M = cfg.members
        self.P = np.zeros((M, 0, 2)); self.V = np.zeros((M, 0, 2))
        self.last, self.born, self.hits, self.conf, self.miss = [], [], [], [], []
        self.t = 0

    def _update(self, k, q, sig):
        M = self.P.shape[0]
        X = np.concatenate([self.P[:, k], self.V[:, k]], 1)
        A = X - X.mean(0)
        Hx = self.P[:, k]
        Pxz = A.T @ (Hx - Hx.mean(0)) / (M - 1)
        Pzz = np.cov(Hx.T) + np.eye(2) * sig ** 2
        K = Pxz @ np.linalg.inv(Pzz)
        zp = q + self.rng.normal(0.0, sig, (M, 2))
        X = X + (zp - Hx) @ K.T
        self.P[:, k], self.V[:, k] = X[:, :2], X[:, 2:]

    def _in_region(self, q, a, heading):
        d = q - a
        if math.hypot(d[0], d[1]) > self.rmax:
            return False
        rel = (math.atan2(d[1], d[0]) - heading + math.pi) % (2 * math.pi) - math.pi
        return abs(rel) <= self.half_fov and not W.line_blocked(np.asarray(a, float), q, self.pillars)

    def step(self, z, a, heading):
        z = np.asarray(z, float).reshape(-1, 2)
        cfg = self.cfg
        if self.P.shape[1]:
            self.P, self.V = FL._predict(self.P, self.V, self.model, self.pillars, cfg, self.rng)
        sig = [self.sigma_fn(float(np.linalg.norm(q - a))) for q in z]
        assign = {}
        if self.P.shape[1] and len(z):
            mu = self.P.mean(0)
            dist = np.linalg.norm(z[:, None, :] - mu[None], axis=-1)
            for r, c in hungarian(dist):
                if dist[r, c] <= max(cfg.gate_base, 3 * sig[r]) + cfg.gate_grow * W.DT * (self.t - self.last[c]):
                    assign[r] = c
        hit = set(assign.values())
        for r in range(len(z)):
            if r in assign:
                k = assign[r]
                self._update(k, z[r], sig[r])
                self.last[k] = self.t; self.hits[k] += 1; self.miss[k] = 0
            else:
                M = cfg.members
                newP = z[r] + self.rng.normal(0.0, sig[r], (M, 1, 2))
                ang = self.rng.uniform(0.0, 2 * math.pi, M)
                spd = self.rng.uniform(*cfg.speed, M)
                newV = np.stack([np.cos(ang) * spd, np.sin(ang) * spd], 1)[:, None, :]
                self.P = np.concatenate([self.P, newP], 1); self.V = np.concatenate([self.V, newV], 1)
                self.last.append(self.t); self.born.append(self.t); self.hits.append(1)
                self.conf.append(False); self.miss.append(0)
        mu = self.P.mean(0) if self.P.shape[1] else np.zeros((0, 2))
        keep = []
        for k in range(self.P.shape[1]):
            if not self.conf[k]:
                if self.hits[k] >= CONFIRM_HITS:
                    self.conf[k] = True
                elif self.t - self.born[k] >= CONFIRM_WINDOW - 1:
                    continue
            elif k not in hit and self._in_region(mu[k], a, heading):
                self.miss[k] += 1
                if self.miss[k] >= DELETE_MISSES:
                    continue
            keep.append(k)
        if len(keep) != self.P.shape[1]:
            self.P, self.V = self.P[:, keep], self.V[:, keep]
            for name in ("last", "born", "hits", "conf", "miss"):
                setattr(self, name, [getattr(self, name)[k] for k in keep])
        self.t += 1

    def confirmed(self):
        return [k for k in range(self.P.shape[1]) if self.conf[k]]

    def predict(self, steps):
        ks = self.confirmed()
        if not ks:
            return np.zeros((steps, 0, 2))
        p, v = self.P[:, ks].mean(0, keepdims=True), self.V[:, ks].mean(0, keepdims=True)
        out = []
        for _ in range(steps):
            p, v = self.model(p, v, self.pillars)[:2]
            out.append(p[0])
        return np.stack(out)


def fit_sigma(net, calib, cal):
    """视觉 σ(r)：校准集上 T11c-1c 解码（含距离校准）的残差，按检测距离分箱。"""
    fr, ag, ps, vs = cal
    rs, es = [], []
    for kind in t11c1c.CAL_KINDS:
        o = t11c1c.infer(net, fr[kind])
        for k in range(len(o)):
            ego, dist = t11c1c.D.ego_of(ag[k], ps[k])
            ok = [j for j in range(vs.shape[1]) if vs[k, j] >= t11c1.MIN_VIS and dist[j] <= 7.5]
            if not ok:
                continue
            for d, _, _ in t11c1c.calibrated(o[k], *calib):
                j = min(ok, key=lambda j: math.hypot(d[0] - ego[j, 0], d[1] - ego[j, 1]))
                e = math.hypot(d[0] - ego[j, 0], d[1] - ego[j, 1])
                if e <= t11c1c.PAIR_MAX:
                    rs.append(math.hypot(*d)); es.append(e)
    rs, es = np.array(rs), np.array(es)
    centers, sig = [], []
    for lo in np.arange(0, 8.0, SIG_BIN):
        m = (rs >= lo) & (rs < lo + SIG_BIN)
        if m.sum() >= SIG_MIN_PAIRS:
            centers.append(lo + SIG_BIN / 2); sig.append(max(SIG_FLOOR, float(np.median(es[m])) / 1.177))
    return np.array(centers), np.array(sig), len(rs)


def run_episode(arm, ep, start, goal, model, det_net, rng, calib, sig_table):
    pil = ep.pillars
    field = t10.distance_field(goal, pil)
    a = start.copy()
    heading = math.atan2(goal[1] - a[1], goal[0] - a[0])
    vis = arm.startswith("vis")
    if vis:
        sig_c, sig_s = sig_table
        if len(sig_c) == 0:
            raise ValueError("σ(r) 表为空")
        sigma_fn = lambda r: float(np.interp(r, sig_c, sig_s))  # noqa: E731
    else:
        sigma_fn = lambda r: W.SIGMA  # noqa: E731
    tracker = ManagedTracker(model, pil, rng, sigma_fn, REGION[arm])
    detector = t11c2.VisualDetector(det_net, t5.SHIFT_ALL if arm == "vis_shiftm" else None, calib) if vis else None
    st = {"n_det": [], "n_tracks": [], "near": 0, "near_tracked": 0, "vel_err": [], "ghosts": []}
    prev_near = {}
    for t in range(t10.MAX_STEPS):
        truth, vtrue = ep.steps[t].positions, ep.steps[t].velocities
        if arm == "struct180m":
            z = t10.detect(a, heading, truth, pil, rng)
        elif arm == "struct90m":
            z = t11c2.detect90(a, heading, truth, pil, rng)
        else:
            z = detector(a, heading, truth, pil)
        st["n_det"].append(len(z))
        tracker.step(z, a, heading)
        ks = [k for k in tracker.confirmed() if tracker.t - 1 - tracker.last[k] < t11c2.ACTIVE]
        st["n_tracks"].append(len(tracker.confirmed()))
        mu, vmu = (tracker.P.mean(0), tracker.V.mean(0)) if tracker.P.shape[1] else (np.zeros((0, 2)), np.zeros((0, 2)))
        st["ghosts"].append(int(sum(np.linalg.norm(truth - mu[k], axis=-1).min() > t11c2.GHOST_D for k in ks)))
        prev_near = {}
        for j, q in enumerate(truth):
            if np.linalg.norm(q - a) > t11c2.COVER_R:
                continue
            st["near"] += 1
            if ks:
                d = np.linalg.norm(mu[ks] - q, axis=-1)
                i = int(np.argmin(d))
                if d[i] <= t11c2.COVER_D:
                    st["near_tracked"] += 1
                    ve = float(np.linalg.norm(vmu[ks[i]] - vtrue[j]))
                    st["vel_err"].append(ve); prev_near[j] = ve
        pred = tracker.predict(t10.H)
        h, s = t10.plan(a, goal, field, pil, pred)
        if s > 0:
            heading = h
            a = a + np.array([math.cos(h), math.sin(h)]) * s
        dn = np.linalg.norm(ep.steps[t + 1].positions - a, axis=-1)
        if dn.min() < t10.HIT:
            return "collision", st, int(np.argmin(dn)) in prev_near
        if np.linalg.norm(a - goal) < t10.REACH:
            return "success", st, None
    return "timeout", st, None


def summarize(rows, sec):
    outc = [r[0] for r in rows]
    coll = [r[2] for r in rows if r[0] == "collision"]
    allv = sum((r[1]["vel_err"] for r in rows), [])
    near = sum(r[1]["near"] for r in rows); tr = sum(r[1]["near_tracked"] for r in rows)
    return {"success": outc.count("success") / len(outc), "collision": outc.count("collision") / len(outc),
            "timeout": outc.count("timeout") / len(outc),
            "dets_per_step": float(np.mean(sum((r[1]["n_det"] for r in rows), []))),
            "tracks_per_step": float(np.mean(sum((r[1]["n_tracks"] for r in rows), []))),
            "ghosts_per_step": float(np.mean(sum((r[1]["ghosts"] for r in rows), []))),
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
    episodes = [t10.setup_episode(i) for i in range(args.episodes)]
    train_eps = [W.generate_episode("dirchk-t10-train", i, 6) for i in range(args.n_train)]
    fr, _, ag, ps, vs = t11c1b.build(t11c1c.CAL_NS, args.n_cal, t5.EVAL_STRIDE, 3, list(t11c1c.CAL_KINDS), 8)
    cal_set = (fr, ag, ps, vs)
    cal_runs = json.loads((HERE.parent / "T5" / "t11c1c" / "results.json").read_text())["runs"]
    log(f"[data] {len(episodes)} 个评测回合，校准集 {len(ag)} 个样本；{time.time() - t0:.0f}s")
    rows = []
    for seed in (int(x) for x in args.seeds.split(",")):
        L.ROLLOUT_WEIGHTS = (10.0, 1.0, 1.0)
        pool = L.make_pool(train_eps, args.samples, np.random.default_rng(seed), W.physics)
        net, _ = L.train("L-int", pool, steps=args.steps, batch=64, seed=seed)
        model = G.gated_model(net, "geo")
        det = t11c1b.make_net(seed)
        ck = HERE.parent / "T5" / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"
        det.load_weights(str(ck))
        cal = next(r["calibration"] for r in cal_runs if r["seed"] == seed)
        calib = (np.array(cal["centers"]), np.array(cal["offsets"]))
        sc, ss, n_pairs = fit_sigma(det, calib, cal_set)
        log(f"[s{seed}] σ(r)：{n_pairs} 对；" + "，".join(f"{c:.1f} 米 {s:.3f}" for c, s in zip(sc, ss)))
        row = {"seed": seed, "detector_sha256": hashlib.sha256(ck.read_bytes()).hexdigest(), "calibration": cal,
               "sigma_table": {"centers": sc.tolist(), "sigma": ss.tolist(), "n_pairs": n_pairs}}
        for arm in args.arms.split(","):
            ts = time.time()
            res = [run_episode(arm, ep, s, g, model, det, np.random.default_rng([seed, i, 12]), calib, (sc, ss))
                   for i, (ep, s, g) in enumerate(episodes)]
            row[arm] = summarize(res, time.time() - ts)
            v = row[arm]
            ctf = "—" if v["collisions_tracked_frac"] is None else f"{v['collisions_tracked_frac']:.2f}"
            log(f"[s{seed} {arm}] 成功 {v['success']:.2f} 撞上 {v['collision']:.2f} 超时 {v['timeout']:.2f} | 每步检测 {v['dets_per_step']:.2f}"
                f" 轨迹 {v['tracks_per_step']:.2f} 幽灵 {v['ghosts_per_step']:.2f} 3 米内覆盖 {v['cover3']:.3f}"
                f" 近处速度误差 {v['near_vel_err_median']:.3f} 撞上的盘有轨迹 {ctf} ({v['sec']}s)")
        rows.append(row)
        (out / "results.json").write_text(json.dumps({"runs": rows, "args": {k: str(v) for k, v in vars(args).items()}},
                                                     ensure_ascii=False, indent=1))
    s = lambda arm: float(np.mean([r[arm]["success"] for r in rows]))  # noqa: E731
    if all(a in rows[0] for a in ("struct90m", "vism", "vis_shiftm")):
        r1, r2 = s("vism") / max(s("struct90m"), 1e-9), s("vis_shiftm") / max(s("vism"), 1e-9)
        verdict = {"vism": s("vism"), "struct90m": s("struct90m"), "vis_shiftm": s("vis_shiftm"),
                   "ratio_vis_struct90": r1, "ratio_shift_vis": r2, "pass": bool(r1 >= 0.9 and r2 >= 0.95)}
        log(f"[判定] vism {s('vism'):.3f} / struct90m {s('struct90m'):.3f} = {r1:.3f}；vis_shiftm / vism = {r2:.3f} → "
            f"{'成立' if verdict['pass'] else '不成立'}")
        (out / "results.json").write_text(json.dumps({"runs": rows, "verdict": verdict,
                                                     "args": {k: str(v) for k, v in vars(args).items()}},
                                                    ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
