"""T11b（方向验证板，探索，不算证据）：动力学训练标签改成自己的检测与跟踪（集成 I2 第二步，方向 4）。

训练世界里 S4 智能体自己的结构化检测 → S4 EnKF（过程模型用手写规则）离线跟踪 → 拼轨迹（缺口 ≤ 3 步线性插值，
速度用中心差分）→ 取 t、t+1、t+5、t+10 都有定义的轨迹（≥ 2 条）成样本；接触标签按拼出的轨迹判断。
在 T10 的任务里比较 sim（模拟器标签）、self（自监督标签）、prior（只用手写规则），都按门控混合用。
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T11b 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/t11b.py --out reports/V9-DIRECTION-CHECK/T10/t11b
"""
from __future__ import annotations

import argparse
import fcntl
import json
from pathlib import Path
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

import t10  # noqa: E402
from t10 import FL, G, L, Mo, W  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "T4"))
import t4  # noqa: E402  （T4 的开环评测：从真实状态连推 10 步，按是否碰撞分组）

MAX_GAP = 3
K_LAB = (1, 5, 10)
CONTACT_D = 2 * W.RADIUS + 0.05


def tracks_from_episode(ep, rng):
    """返回 (轨迹位置 [T, K, 2]（nan 为缺）, 串号率)。"""
    dets = [st.detections for st in ep.steps]
    ids, k = FL.track(dets, ep.pillars, Mo.bounce, rng)
    T = len(dets)
    P = np.full((T, k, 2), np.nan)
    owner = {}
    swaps = total = 0
    for t, (z, tid) in enumerate(zip(dets, ids)):
        truth = ep.steps[t].truth_ids
        for r, j in enumerate(tid):
            P[t, j] = z[r]
            total += 1
            if j in owner and owner[j] != truth[r]:
                swaps += 1
            owner[j] = truth[r]
    for j in range(k):                                           # 缺口 ≤ MAX_GAP 线性插值
        obs = np.flatnonzero(~np.isnan(P[:, j, 0]))
        for a, b in zip(obs[:-1], obs[1:]):
            if 1 < b - a <= MAX_GAP + 1:
                for t in range(a + 1, b):
                    w = (t - a) / (b - a)
                    P[t, j] = (1 - w) * P[a, j] + w * P[b, j]
    return P, swaps / max(total, 1)


def velocities(P):
    V = np.full_like(P, np.nan)
    V[1:-1] = (P[2:] - P[:-2]) / (2 * W.DT)
    return V


def self_pool(train_eps, rng, max_samples=20000):
    rows: dict[int, dict[str, list]] = {}
    swap_rates = []
    count = 0
    for ep in train_eps:
        P, sw = tracks_from_episode(ep, rng)
        swap_rates.append(sw)
        V = velocities(P)
        T = P.shape[0]
        pil = np.array(ep.pillars, float)
        for t in range(1, T - max(K_LAB) - 1):
            ok = ~np.isnan(P[t, :, 0]) & ~np.isnan(V[t, :, 0])
            for k in K_LAB:
                ok &= ~np.isnan(P[t + k, :, 0]) & ~np.isnan(V[t + k, :, 0])
            sel = np.flatnonzero(ok)
            if len(sel) < 2:
                continue
            n = len(sel)
            d = rows.setdefault(n, {"p": [], "v": [], "pil": [], "contact": [], **{f"{x}{k}": [] for k in K_LAB for x in "pv"}})
            d["p"].append(P[t, sel]); d["v"].append(V[t, sel]); d["pil"].append(pil)
            p1, v1 = P[t + 1, sel], V[t + 1, sel]
            dist = np.linalg.norm(p1[:, None] - p1[None], axis=-1) + np.eye(n) * 99
            rel = ((v1[None] - v1[:, None]) * (p1[None] - p1[:, None])).sum(-1)
            d["contact"].append(((dist < CONTACT_D) & (rel < 0)).astype(np.float32))
            for k in K_LAB:
                d[f"p{k}"].append(P[t + k, sel]); d[f"v{k}"].append(V[t + k, sel])
            count += 1
    by_n = {n: {k: np.stack(v).astype(np.float32) for k, v in d.items()} for n, d in rows.items()}
    if count > max_samples:                                        # 按比例下采样到 max_samples
        keep = max_samples / count
        for n, d in by_n.items():
            m = rng.random(len(d["p"])) < keep
            by_n[n] = {k: v[m] for k, v in d.items()}
    by_n = {n: d for n, d in by_n.items() if len(d["p"])}
    return L.Pool(dict(sorted(by_n.items()))), float(np.mean(swap_rates)), count


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--episodes", type=int, default=100)
    ap.add_argument("--samples", type=int, default=20000)
    ap.add_argument("--steps", type=int, default=1500)
    ap.add_argument("--n-train", type=int, default=40)
    ap.add_argument("--n-train-self", type=int, default=400, help="自监督臂用的训练世界数（前 n-train 个与模拟器臂相同）")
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
    train_eps = self_eps[:args.n_train]
    open_wins = t4.windows([ep for ep, _, _ in episodes[:20]])
    log(f"[data] {len(episodes)} 个评测回合，开环评测窗口 {len(open_wins)} 个；{time.time() - t0:.0f}s")
    rows = []
    for seed in (int(x) for x in args.seeds.split(",")):
        ts = time.time()
        L.ROLLOUT_WEIGHTS = (10.0, 1.0, 1.0)
        sim_pool = L.make_pool(train_eps, args.samples, np.random.default_rng(seed), W.physics)
        sim_net, _ = L.train("L-int", sim_pool, steps=args.steps, batch=64, seed=seed)
        spool, swap, n_all = self_pool(self_eps[:args.n_train_self], np.random.default_rng([seed, 7]), args.samples)
        self_net, _ = L.train("L-int", spool, steps=args.steps, batch=64, seed=seed)
        row = {"seed": seed, "self_samples": spool.size(), "self_samples_all": n_all, "swap_rate": swap,
               "train_sec": round(time.time() - ts, 1)}
        log(f"[s{seed}] 自监督样本 {spool.size()}（可取 {n_all}），轨迹串号率 {swap:.3f}；{row['train_sec']}s")
        models = {"sim": G.gated_model(sim_net, "geo"), "self": G.gated_model(self_net, "geo"), "prior": None}
        for name, model in models.items():
            ts = time.time()
            arm = "prior" if name == "prior" else "learned"
            ol = t4.rollout_err(model if model is not None else Mo.bounce, open_wins)
            res = [t10.run_episode(arm, ep, s, g, model, np.random.default_rng([seed, i, 10]))
                   for i, (ep, s, g) in enumerate(episodes)]
            outc = [r["outcome"] for r in res]
            pe = [x for r in res for x in r["pred_err"]]
            row[name] = {"success": outc.count("success") / len(outc), "collision": outc.count("collision") / len(outc),
                         "timeout": outc.count("timeout") / len(outc), "pred_err_k10": float(np.mean(pe)) if pe else None,
                         "open_loop": ol, "outcomes": outc, "sec": round(time.time() - ts, 1)}
            log(f"[s{seed} {name}] 成功 {row[name]['success']:.2f} 撞上 {row[name]['collision']:.2f} | "
                f"回路内第 10 步预测误差 {row[name]['pred_err_k10']:.3f} | 开环第 10 步 碰撞 {ol[10]['coll']:.3f} 无碰撞 {ol[10]['free']:.3f} "
                f"({row[name]['sec']}s)")
        rows.append(row)
        (out / "results.json").write_text(json.dumps({"runs": rows, "args": vars(args) | {"out": str(args.out)}},
                                                     ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
