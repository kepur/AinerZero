"""T1a 追查（探索，不算证据）：学到的准度量代价在「训练用过的地图」上也不认距离，原因在哪。

在训练数据本身上，把秩相关拆开：
- same_traj：同一条训练游走上相隔 k 步的两帧（k = 1–40）。代价在训练时直接受「d ≤ k」约束；
- cross_traj：同一张训练图上、不同游走里的两帧。训练时只受「随机配对撑开」作用，没有直接约束；
真实距离用位姿图上的最少动作数（W.pose_bfs，真值只作诊断）。
另报约束满足率：same_traj 配对里 d ≤ k 的比例。快档 3000 步与加倍 6000 步各一次。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T1/t1a_diag.py --out reports/V9-DIRECTION-CHECK/T1/t1a-diag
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
from ainerzero.v9.mini.evaluate import _spearman  # noqa: E402
from ainerzero.v9.mini.run import PRESETS, WORLDS  # noqa: E402
from ainerzero.v9.mini.train import TrainConfig, train  # noqa: E402

LOCK = ROOT / "artifacts" / "locks" / "m0-worker.lock"


def pairs(ds: D.Dataset, cfg: W.Config, seed0: int, tpl: int, n_layouts: int, rng: np.random.Generator):
    same, cross = [], []
    bfs_cache: dict = {}
    for li in range(n_layouts):
        layout = W.make_layout(seed0 + li, cfg)
        trajs = np.where(ds.layout_id == li)[0]
        for _ in range(60):
            ti = int(rng.choice(trajs))
            t = int(rng.integers(0, ds.horizon - 1))
            k = int(rng.integers(1, min(40, ds.horizon - t) + 1))
            a, b = tuple(int(v) for v in ds.pose[ti, t]), tuple(int(v) for v in ds.pose[ti, t + k])
            same.append((ti, t, ti, t + k, k, layout, a, b))
            tj = int(rng.choice(trajs[trajs != ti]))
            u = int(rng.integers(0, ds.horizon + 1))
            c = tuple(int(v) for v in ds.pose[tj, u])
            cross.append((ti, t, tj, u, None, layout, a, c))
    out = {}
    for name, rows in (("same_traj", same), ("cross_traj", cross)):
        za = mx.array(np.stack([ds.obs[r[0], r[1]] for r in rows]))
        zb = mx.array(np.stack([ds.obs[r[2], r[3]] for r in rows]))
        yield_rows = []
        for r in rows:
            key = (id(r[5]), r[6])
            if key not in bfs_cache:
                bfs_cache[key] = W.pose_bfs(r[5], r[6])
            yield_rows.append(bfs_cache[key].get(r[7]))
        out[name] = (za, zb, np.array([np.nan if v is None else v for v in yield_rows], dtype=np.float64),
                     np.array([r[4] if r[4] is not None else np.nan for r in rows], dtype=np.float64))
    return out


def measure(model, P) -> dict:
    res = {}
    for name, (oa, ob, true_d, k) in P.items():
        za, zb = model.encode(oa), model.encode(ob)
        d = np.array(model.reach(za, zb))
        eu = np.array(mx.sqrt(mx.sum((za - zb) ** 2, axis=-1)))
        ok = np.isfinite(true_d)
        res[name] = {"n": int(ok.sum()),
                     "rho_learned": _spearman(d[ok], true_d[ok]),
                     "rho_euclid": _spearman(eu[ok], true_d[ok]),
                     "mean_true": float(true_d[ok].mean()), "mean_learned": float(d[ok].mean())}
        if name == "same_traj":
            res[name]["constraint_ok"] = float(np.mean(d <= k + 1e-6))
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--worlds", default="m1,m2")
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--steps", default="3000,6000")
    args = ap.parse_args()
    fh = open(LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("m0-worker.lock 忙，退出", flush=True)
        return 75
    out = args.out if args.out.is_absolute() else ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    preset = PRESETS["quick"]
    rows = []
    with open(out / "log.txt", "w") as logf:
        for world in args.worlds.split(","):
            cfg = W.Config(**WORLDS[world])
            for seed in (int(s) for s in args.seeds.split(",")):
                seed0 = D.TRAIN_SEED0 + 1000 * seed
                ds = D.generate(preset["layouts"], preset["tpl"], preset["horizon"], cfg, seed0=seed0)
                P = pairs(ds, cfg, seed0, preset["tpl"], 12, np.random.default_rng(seed + 17))
                for steps in (int(s) for s in args.steps.split(",")):
                    t0 = time.time()
                    model, _ = train(ds, preset["tpl"], TrainConfig(steps=steps, seed=seed), log=lambda *_: None)
                    m = measure(model, P)
                    row = {"world": world, "seed": seed, "steps": steps, "sec": round(time.time() - t0, 1), **m}
                    rows.append(row)
                    msg = (f"[{world} s{seed} steps={steps}] same: rho_l={m['same_traj']['rho_learned']:.3f} "
                           f"rho_e={m['same_traj']['rho_euclid']:.3f} ok={m['same_traj']['constraint_ok']:.3f} | "
                           f"cross: rho_l={m['cross_traj']['rho_learned']:.3f} rho_e={m['cross_traj']['rho_euclid']:.3f} "
                           f"true={m['cross_traj']['mean_true']:.1f} learned={m['cross_traj']['mean_learned']:.1f}")
                    print(msg, flush=True)
                    logf.write(msg + "\n")
                    (out / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
