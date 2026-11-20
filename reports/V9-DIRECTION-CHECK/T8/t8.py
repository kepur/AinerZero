"""T8（方向验证板，探索，不算证据）：网格编码探针（方向 11），纯诊断。

V9-mini m1 世界，quick 档训练世界模型与 GRU 信念；在 12 张留出图（前 6 张拟合、后 6 张测试）上探测三种表示：
  z  编码器输出（只看当前视野）
  s  可达性代价头的对称嵌入
  b  GRU 信念隐状态（读视野和动作序列）
探针：
  线性读出（岭回归）：绝对位置 (x, y)、相对游走起点的位移 (dx, dy)、朝向（四分类）
  周期性：每单元每张图的位置响应图 → 二维功率谱在图间平均 → 周期分数 = 至少 2 个周期的频率上的最大功率 / 非直流总功率；
          只看至少 3 个周期的频率（波长 ≤ 6.3 格）；波长 < 5 格的周期单元记为类网格，5–7.5 格记为房间周期。
          空分布 = 每条游走内把特征在时间上循环平移（≥20 步，20 次；保留占据形状与时间平滑），超过 99 分位为周期单元；
          记录主波长。响应图在去过的格上去均值。（冒烟后从「图内打乱格子位置」改来，原空分布太弱）
对照：正对照（真实位置的合成周期编码，波长 3–6 格）、负对照（与位置无关的随机特征）。
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T8 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T8/t8.py --out reports/V9-DIRECTION-CHECK/T8/t8
"""
from __future__ import annotations

import argparse
import fcntl
import json
from pathlib import Path
import sys
import time

import mlx.core as mx
import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from ainerzero.v9.mini import data as D  # noqa: E402
from ainerzero.v9.mini import world as W  # noqa: E402
from ainerzero.v9.mini.belief import NONE_ACTION, train_belief  # noqa: E402
from ainerzero.v9.mini.run import PRESETS, WORLDS  # noqa: E402
from ainerzero.v9.mini.train import TrainConfig, train  # noqa: E402

LOCK = ROOT / "artifacts" / "locks" / "m0-worker.lock"
N_PROBE_LAYOUTS, FIT_LAYOUTS = 12, 6
N_SHUFFLE = 20
ROOM_PERIOD = (5.0, 7.5)
K_MIN = 3.0          # 至少 3 个周期（波长 ≤ 6.3 格）才算周期；2 个周期（9.5 格）是大尺度位置调谐，另报


# ------------------------------------------------------------------ 线性探针
def ridge_fit_predict(Xf, Yf, Xt, alpha=10.0):
    mu, sd = Xf.mean(0), Xf.std(0) + 1e-6
    A, B = (Xf - mu) / sd, (Xt - mu) / sd
    A1 = np.hstack([A, np.ones((len(A), 1))])
    B1 = np.hstack([B, np.ones((len(B), 1))])
    reg = alpha * np.eye(A1.shape[1]); reg[-1, -1] = 0
    Wt = np.linalg.solve(A1.T @ A1 + reg, A1.T @ Yf)
    return B1 @ Wt


def r2(y, yhat):
    return float(1 - ((y - yhat) ** 2).sum() / (((y - y.mean()) ** 2).sum() + 1e-12))


def linear_probes(F, pose, lid):
    """F (N, T+1, d)，pose (N, T+1, 3)，lid (N,)。按图划分：lid < FIT_LAYOUTS 拟合，其余测试。"""
    fit, test = lid < FIT_LAYOUTS, lid >= FIT_LAYOUTS
    X = F.reshape(len(F), -1, F.shape[-1])
    xy = pose[..., :2].astype(np.float64)
    disp = xy - xy[:, :1]
    head = pose[..., 2].astype(np.int64)
    out = {}
    for name, Y in (("abs", xy), ("disp", disp)):
        yh = ridge_fit_predict(X[fit].reshape(-1, X.shape[-1]), Y[fit].reshape(-1, 2), X[test].reshape(-1, X.shape[-1]))
        yt = Y[test].reshape(-1, 2)
        out[f"r2_{name}"] = float(np.mean([r2(yt[:, i], yh[:, i]) for i in range(2)]))
    oh = np.eye(4)[head]
    yh = ridge_fit_predict(X[fit].reshape(-1, X.shape[-1]), oh[fit].reshape(-1, 4), X[test].reshape(-1, X.shape[-1]))
    out["head_acc"] = float((yh.argmax(-1) == head[test].reshape(-1)).mean())
    return out


# ------------------------------------------------------------------ 周期性探针
def time_shift(F, rng, min_shift=20):
    """每条游走内把特征在时间上循环平移（空分布）。"""
    T = F.shape[1]
    out = np.empty_like(F)
    for i in range(len(F)):
        out[i] = np.roll(F[i], int(rng.integers(min_shift, T - min_shift)), axis=0)
    return out


def rate_maps(F, pose, lid, n):
    """返回 (L, d, n, n)：每张图、每个单元的按格平均响应（在去过的格上去均值，没去过的格为 0）。"""
    layouts = sorted(set(lid.tolist()))
    d = F.shape[-1]
    maps = np.zeros((len(layouts), d, n, n))
    for li, l in enumerate(layouts):
        m = lid == l
        f = F[m].reshape(-1, d)
        p = pose[m].reshape(-1, 3)
        f = f - f.mean(0)
        cell = p[:, 1].astype(np.int64) * n + p[:, 0].astype(np.int64)
        cnt = np.bincount(cell, minlength=n * n).astype(np.float64)
        sums = np.stack([np.bincount(cell, weights=f[:, j], minlength=n * n) for j in range(d)])   # (d, n*n)
        vis = cnt > 0
        mean = np.zeros_like(sums)
        mean[:, vis] = sums[:, vis] / cnt[vis]
        mean[:, vis] -= mean[:, vis].mean(1, keepdims=True)
        maps[li] = mean.reshape(d, n, n)
    return maps


def periodicity(maps, n):
    """maps (L, d, n, n) → 分数 (d,)、主波长 (d,)。"""
    P = (np.abs(np.fft.fft2(maps)) ** 2).mean(0)                    # (d, n, n)
    k = np.fft.fftfreq(n) * n
    K = np.sqrt(k[:, None] ** 2 + k[None, :] ** 2)
    nondc = P.reshape(len(P), -1).sum(-1) - P[:, 0, 0]
    hi = (K >= K_MIN - 1e-9)
    Ph = np.where(hi[None], P, -1.0).reshape(len(P), -1)
    j = Ph.argmax(-1)
    score = Ph.max(-1) / np.maximum(nondc, 1e-12)
    lam = n / K.reshape(-1)[j]
    return score, lam


def periodic_probe(F, pose, lid, n, seed=0):
    maps = rate_maps(F, pose, lid, n)
    score, lam = periodicity(maps, n)
    rng = np.random.default_rng(seed)
    null = np.concatenate([periodicity(rate_maps(time_shift(F, rng), pose, lid, n), n)[0] for _ in range(N_SHUFFLE)])
    thr = float(np.quantile(null, 0.99))
    flag = score > thr
    room = (lam >= ROOM_PERIOD[0]) & (lam <= ROOM_PERIOD[1])
    gridlike = flag & (lam < ROOM_PERIOD[0])
    return {"frac_periodic": float(flag.mean()), "threshold": thr, "n_units": int(len(score)),
            "frac_periodic_room_lambda": float((flag & room).sum() / max(flag.sum(), 1)),
            "frac_gridlike": float(gridlike.mean()),
            "lambda_of_periodic": [round(float(x), 2) for x in lam[flag]],
            "score_median": float(np.median(score))}, score, lam, flag


# ------------------------------------------------------------------ 对照
def controls(pose, rng, d=64, noise=0.3):
    xy = pose[..., :2].astype(np.float64)
    lam = rng.choice([3.0, 4.0, 5.0, 6.0], d)
    ang = rng.choice([0.0, 90.0, 45.0, 135.0], d) * np.pi / 180
    dirs = np.stack([np.cos(ang), np.sin(ang)], -1)
    phase = rng.uniform(0, 2 * np.pi, d)
    pos = np.cos(2 * np.pi * (xy @ dirs.T) / lam + phase) + noise * rng.normal(size=xy.shape[:-1] + (d,))
    neg = rng.normal(size=xy.shape[:-1] + (d,))
    return pos, neg, lam


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--world", default="m1")
    ap.add_argument("--steps", type=int)
    ap.add_argument("--belief-steps", type=int)
    ap.add_argument("--layouts", type=int)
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

    preset = dict(PRESETS["quick"])
    for k, v in (("steps", args.steps), ("belief_steps", args.belief_steps), ("layouts", args.layouts)):
        if v:
            preset[k] = v
    cfg = W.Config(**WORLDS[args.world])
    n = cfg.size
    t0 = time.time()
    hd = D.generate(N_PROBE_LAYOUTS, preset["tpl"], preset["horizon"], cfg, seed0=D.EVAL_SEED0)
    pose, lid = hd.pose.astype(np.int64), hd.layout_id
    log(f"[probe-data] {hd.n_traj} 条游走 × {hd.horizon + 1} 步，地图 {n}×{n}")

    pos, neg, lam_true = controls(pose, np.random.default_rng(20261120))
    ctrl = {}
    for name, F in (("pos_control", pos), ("neg_control", neg)):
        res, score, lam, flag = periodic_probe(F, pose, lid, n)
        res |= linear_probes(F, pose, lid)
        if name == "pos_control":
            rel = np.abs(lam - lam_true) / lam_true
            res["lambda_recovered_frac"] = float((rel <= 0.2).mean())
        ctrl[name] = res
        log(f"[{name}] 周期单元 {res['frac_periodic']:.3f}（阈值 {res['threshold']:.3f}）"
            + (f" 波长复原 {res['lambda_recovered_frac']:.3f}" if "lambda_recovered_frac" in res else "")
            + f" | R² abs {res['r2_abs']:.3f} disp {res['r2_disp']:.3f} 朝向 {res['head_acc']:.3f}")

    rows = []
    for seed in (int(x) for x in args.seeds.split(",")):
        ts = time.time()
        ds = D.generate(preset["layouts"], preset["tpl"], preset["horizon"], cfg, seed0=D.TRAIN_SEED0 + 1000 * seed)
        model, tinfo = train(ds, preset["tpl"], TrainConfig(steps=preset["steps"], seed=seed), log=lambda *_: None)
        bel, _ = train_belief(model, ds, preset["tpl"], steps=preset["belief_steps"], seed=seed, log=lambda *_: None)
        z = model.encode(mx.array(hd.obs))
        s, _ = model.cost_embed(z)
        pa = np.concatenate([np.full((hd.n_traj, 1), NONE_ACTION), hd.act], axis=1)
        b = bel.run(z, mx.array(pa))
        mx.eval(z, s, b)
        reps = {"z": np.array(z, dtype=np.float64), "s": np.array(s, dtype=np.float64), "b": np.array(b, dtype=np.float64)}
        row = {"seed": seed, "train_sec": round(time.time() - ts, 1)}
        for name, F in reps.items():
            res, *_ = periodic_probe(F, pose, lid, n, seed=seed)
            res |= linear_probes(F, pose, lid)
            row[name] = res
            log(f"[s{seed} {name}] 周期单元 {res['frac_periodic']:.3f}（其中房间波长 {res['frac_periodic_room_lambda']:.2f}，"
                f"类网格占全部单元 {res['frac_gridlike']:.3f}）"
                f" | R² abs {res['r2_abs']:.3f} disp {res['r2_disp']:.3f} 朝向 {res['head_acc']:.3f}")
        log(f"[s{seed}] {row['train_sec']}s")
        rows.append(row)
        (out / "results.json").write_text(json.dumps(
            {"world": args.world, "map_size": n, "preset": preset, "controls": ctrl, "runs": rows,
             "args": vars(args) | {"out": str(args.out)}}, ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
