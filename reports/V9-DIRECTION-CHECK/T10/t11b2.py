"""T11b-2（方向验证板，探索，不算证据）：自监督动力学标签的修复——速度平滑、用学到的模型重新跟踪。

在 t11b 上加两处：
  1. 时刻 t 的位置与速度用 t−5..t 的检测做最小二乘直线拟合（只用过去）；残差均方根 > 0.08 时窗口缩到 t−3..t；
  2. 用第一轮模型（self_smooth）的门控混合版当跟踪器的过程模型，重新跟踪、重新取样、重新训练，得 self_iter。
臂：sim、self（T11b 原法）、self_smooth、self_iter、prior。判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T11b-2 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/t11b2.py --out reports/V9-DIRECTION-CHECK/T10/t11b2
"""
from __future__ import annotations

import argparse
from collections import Counter
import fcntl
import json
from pathlib import Path
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

import t10  # noqa: E402
import t11b  # noqa: E402
from t10 import FL, G, L, Mo, W  # noqa: E402

WIN, WIN_SHORT, RES_MAX = 5, 3, 0.08


def raw_tracks(ep, model, rng):
    dets = [st.detections for st in ep.steps]
    ids, k = FL.track(dets, ep.pillars, model, rng)
    T = len(dets)
    P = np.full((T, k, 2), np.nan)
    owner = [dict() for _ in range(T)]
    for t, (z, tid) in enumerate(zip(dets, ids)):
        for r, j in enumerate(tid):
            P[t, j] = z[r]
            owner[t][j] = int(ep.steps[t].truth_ids[r])
    return P, owner


def fit_states(P):
    """逐轨迹、逐时刻的最小二乘直线拟合（只用过去的检测）。返回位置、速度 [T, K, 2]（拟合不了为 nan）。"""
    T, K, _ = P.shape
    Ps = np.full_like(P, np.nan); Vs = np.full_like(P, np.nan)
    for j in range(K):
        ok = ~np.isnan(P[:, j, 0])
        for t in range(T):
            for w in (WIN, WIN_SHORT):
                lo = max(0, t - w)
                idx = np.flatnonzero(ok[lo:t + 1]) + lo
                if len(idx) < 3 or idx[-1] < t - 1:
                    break
                tau = (idx - t).astype(float)
                A = np.stack([np.ones_like(tau), tau], 1)
                coef, *_ = np.linalg.lstsq(A, P[idx, j], rcond=None)
                res = P[idx, j] - A @ coef
                if np.sqrt((res ** 2).sum(-1).mean()) <= RES_MAX or w == WIN_SHORT:
                    Ps[t, j] = coef[0]; Vs[t, j] = coef[1] / W.DT
                    break
    return Ps, Vs


def pool_from(eps, model, rng, max_samples, smooth=True):
    rows = {}
    count = contacts = 0
    for ep in eps:
        P, _ = raw_tracks(ep, model, rng)
        if smooth:
            Ps, Vs = fit_states(P)
        else:
            Ps, _ = t11b.tracks_from_episode(ep, rng)
            Vs = t11b.velocities(Ps)
        T = Ps.shape[0]
        pil = np.array(ep.pillars, float)
        for t in range(1, T - max(t11b.K_LAB) - 1):
            ok = ~np.isnan(Ps[t, :, 0]) & ~np.isnan(Vs[t, :, 0])
            for k in t11b.K_LAB:
                ok &= ~np.isnan(Ps[t + k, :, 0]) & ~np.isnan(Vs[t + k, :, 0])
            sel = np.flatnonzero(ok)
            if len(sel) < 2:
                continue
            n = len(sel)
            d = rows.setdefault(n, {"p": [], "v": [], "pil": [], "contact": [], **{f"{x}{k}": [] for k in t11b.K_LAB for x in "pv"}})
            d["p"].append(Ps[t, sel]); d["v"].append(Vs[t, sel]); d["pil"].append(pil)
            p1, v1 = Ps[t + 1, sel], Vs[t + 1, sel]
            dist = np.linalg.norm(p1[:, None] - p1[None], axis=-1) + np.eye(n) * 99
            rel = ((v1[None] - v1[:, None]) * (p1[None] - p1[:, None])).sum(-1)
            c = ((dist < t11b.CONTACT_D) & (rel < 0)).astype(np.float32)
            d["contact"].append(c); contacts += int(c.sum() > 0)
            for k in t11b.K_LAB:
                d[f"p{k}"].append(Ps[t + k, sel]); d[f"v{k}"].append(Vs[t + k, sel])
            count += 1
    by_n = {n: {k: np.stack(v).astype(np.float32) for k, v in d.items()} for n, d in rows.items()}
    if count > max_samples:
        keep = max_samples / count
        for n, d in by_n.items():
            m = rng.random(len(d["p"])) < keep
            by_n[n] = {k: v[m] for k, v in d.items()}
    by_n = {n: d for n, d in by_n.items() if len(d["p"])}
    return L.Pool(dict(sorted(by_n.items()))), {"available": count, "contact_frac": contacts / max(count, 1)}


def label_error(eps, model, rng, smooth):
    """诊断：拼出的速度与真值的误差（用真值身份对齐，只作诊断）。"""
    ev = []
    for ep in eps:
        P, owner = raw_tracks(ep, model, rng)
        if smooth:
            _, V = fit_states(P)
        else:                                   # 原法：同一次跟踪的结果做线性插值 + 中心差分（不重新跟踪，免得轨迹编号对不上）
            Pi = P.copy()
            for j in range(Pi.shape[1]):
                obs = np.flatnonzero(~np.isnan(Pi[:, j, 0]))
                for a, b in zip(obs[:-1], obs[1:]):
                    if 1 < b - a <= t11b.MAX_GAP + 1:
                        for t in range(a + 1, b):
                            w = (t - a) / (b - a)
                            Pi[t, j] = (1 - w) * Pi[a, j] + w * Pi[b, j]
            V = t11b.velocities(Pi)
        maj = {}
        for t in range(len(owner)):
            for j, g in owner[t].items():
                maj.setdefault(j, Counter())[g] += 1
        for j, cnt in maj.items():
            g = cnt.most_common(1)[0][0]
            for t in range(V.shape[0]):
                if not np.isnan(V[t, j, 0]):
                    ev.append(float(np.linalg.norm(V[t, j] - ep.steps[t].velocities[g])))
    return float(np.median(ev)) if ev else None


def evaluate(models, episodes, open_wins, seed, log):
    out = {}
    for name, model in models.items():
        ts = time.time()
        arm = "prior" if model is None else "learned"
        ol = t11b.t4.rollout_err(model if model is not None else Mo.bounce, open_wins)
        res = [t10.run_episode(arm, ep, s, g, model, np.random.default_rng([seed, i, 10])) for i, (ep, s, g) in enumerate(episodes)]
        outc = [r["outcome"] for r in res]
        out[name] = {"success": outc.count("success") / len(outc), "collision": outc.count("collision") / len(outc),
                     "open_loop": ol, "outcomes": outc, "sec": round(time.time() - ts, 1)}
        log(f"[s{seed} {name}] 成功 {out[name]['success']:.2f} 撞上 {out[name]['collision']:.2f} | "
            f"开环第 10 步 碰撞 {ol[10]['coll']:.3f} 无碰撞 {ol[10]['free']:.4f} ({out[name]['sec']}s)")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--episodes", type=int, default=100)
    ap.add_argument("--samples", type=int, default=20000)
    ap.add_argument("--steps", type=int, default=1500)
    ap.add_argument("--n-train", type=int, default=40)
    ap.add_argument("--n-train-self", type=int, default=400)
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
    self_eps = [W.generate_episode("dirchk-t10-train", i, 6) for i in range(max(args.n_train, args.n_train_self))]
    open_wins = t11b.t4.windows([ep for ep, _, _ in episodes[:20]])
    log(f"[data] {len(episodes)} 个评测回合；{time.time() - t0:.0f}s")
    rows = []
    for seed in (int(x) for x in args.seeds.split(",")):
        ts = time.time()
        L.ROLLOUT_WEIGHTS = (10.0, 1.0, 1.0)
        sim_net, _ = L.train("L-int", L.make_pool(self_eps[:args.n_train], args.samples, np.random.default_rng(seed), W.physics),
                             steps=args.steps, batch=64, seed=seed)
        p_self, _, _ = t11b.self_pool(self_eps[:args.n_train_self], np.random.default_rng([seed, 7]), args.samples)
        self_net, _ = L.train("L-int", p_self, steps=args.steps, batch=64, seed=seed)
        p_sm, i_sm = pool_from(self_eps[:args.n_train_self], Mo.bounce, np.random.default_rng([seed, 8]), args.samples)
        sm_net, _ = L.train("L-int", p_sm, steps=args.steps, batch=64, seed=seed)
        g_sm = G.gated_model(sm_net, "geo")
        p_it, i_it = pool_from(self_eps[:args.n_train_self], g_sm, np.random.default_rng([seed, 9]), args.samples)
        it_net, _ = L.train("L-int", p_it, steps=args.steps, batch=64, seed=seed)
        diag = {"smooth_pool": i_sm, "iter_pool": i_it,
                "vel_err_median": {"self": label_error(self_eps[:10], Mo.bounce, np.random.default_rng(1), False),
                                   "self_smooth": label_error(self_eps[:10], Mo.bounce, np.random.default_rng(1), True),
                                   "self_iter": label_error(self_eps[:10], g_sm, np.random.default_rng(1), True)}}
        log(f"[s{seed}] 池：平滑 {p_sm.size()}（接触占 {i_sm['contact_frac']:.3f}），迭代 {p_it.size()}（接触占 {i_it['contact_frac']:.3f}）；"
            f"速度标签误差中位 原法 {diag['vel_err_median']['self']:.3f} 平滑 {diag['vel_err_median']['self_smooth']:.3f} "
            f"迭代 {diag['vel_err_median']['self_iter']:.3f}；{time.time() - ts:.0f}s")
        models = {"sim": G.gated_model(sim_net, "geo"), "self": G.gated_model(self_net, "geo"), "self_smooth": g_sm,
                  "self_iter": G.gated_model(it_net, "geo"), "prior": None}
        row = {"seed": seed, "diag": diag, **evaluate(models, episodes, open_wins, seed, log)}
        rows.append(row)
        (out / "results.json").write_text(json.dumps({"runs": rows, "args": vars(args) | {"out": str(args.out)}},
                                                     ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
