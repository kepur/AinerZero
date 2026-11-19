"""T1a-2（方向验证板，探索，不算证据）：把代价单独拿出来检验。

规划器统一用「真实动力学 3 步前瞻」（特权，只作诊断），只比较代价能不能把智能体引到目标：
- shared   ：现有做法。世界模型（预测 + SIGReg + 逆动力学）训练好后，代价头读 stop_gradient(z)；
- own      ：代价有自己的编码器（不共用预测潜空间），同样的 QRL 式目标（train.cost_loss）；
- own_x4   ：同 own，训练数据 4 倍（每张图 16 条游走）；
- euclid   ：预测潜空间的欧氏距离；
- true     ：真值最少动作数（上界参照）。
另在训练图上报同轨迹 / 跨轨迹配对的秩相关（复用 t1a_diag.pairs）。判据见 BOARD.md 的 T1a-2。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T1/t1a2.py --out reports/V9-DIRECTION-CHECK/T1/t1a2
"""
from __future__ import annotations

import argparse
import fcntl
import itertools
import json
import math
from pathlib import Path
import random
import sys
import time

import mlx.core as mx
import mlx.nn as nn
import mlx.optimizers as optim
import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ainerzero.v9.mini import data as D  # noqa: E402
from ainerzero.v9.mini import evaluate as E  # noqa: E402
from ainerzero.v9.mini import world as W  # noqa: E402
from ainerzero.v9.mini.model import WorldModel, cost_loss, mlp  # noqa: E402
from ainerzero.v9.mini.run import PRESETS, WORLDS  # noqa: E402
from ainerzero.v9.mini.train import TrainConfig, _sample_cost, train  # noqa: E402
from t1a_diag import pairs  # noqa: E402

LOCK = ROOT / "artifacts" / "locks" / "m0-worker.lock"
SEQS = list(itertools.product(range(W.N_ACTIONS), repeat=3))


class OwnQRL(nn.Module):
    """代价自带编码器：o -> h -> (s, a)，拟度量与 WorldModel.quasi 相同。"""

    def __init__(self, obs_dim: int, hidden: int = 256, z_dim: int = 64, s_dim: int = 64, a_dim: int = 32):
        super().__init__()
        self.enc = mlp([obs_dim, hidden, hidden, z_dim])
        self.sym = mlp([z_dim, hidden, s_dim])
        self.asym = mlp([z_dim, hidden, a_dim])

    def embed(self, o: mx.array):
        h = self.enc(o)
        return self.sym(h), self.asym(h)

    def reach(self, oa: mx.array, ob: mx.array) -> mx.array:
        sx, ax = self.embed(oa)
        sy, ay = self.embed(ob)
        return WorldModel.quasi(sx, ax, sy, ay)


def train_own(ds: D.Dataset, tpl: int, steps: int, seed: int, cfg: TrainConfig) -> OwnQRL:
    mx.random.seed(seed)
    rng = np.random.default_rng(seed)
    m = OwnQRL(ds.obs.shape[-1])
    mx.eval(m.parameters())
    opt = optim.AdamW(learning_rate=cfg.lr, weight_decay=1e-4)
    lam = cfg.lam0

    def loss_fn(model, a, b, k, r1, r2, lam_arr):
        return cost_loss(model, a, b, k, r1, r2, lam_arr, cfg.cost_cap)

    vg = nn.value_and_grad(m, loss_fn)
    for _ in range(steps):
        a, b, k, r1, r2 = _sample_cost(ds, rng, cfg.batch, tpl)
        (loss, stats), grads = vg(m, a, b, k, r1, r2, mx.array(lam, dtype=mx.float32))
        opt.update(m, grads)
        mx.eval(m.parameters(), opt.state, loss, stats)
        c = float(stats["constraint"])
        lam = float(np.clip(lam * math.exp(0.02 * (1 if c > cfg.constraint_target else -1)), 1.0, 1e4))
    return m


def cost_fns(wm: WorldModel, own: OwnQRL, own4: OwnQRL):
    def shared(o, g):
        return wm.reach(wm.encode(o), wm.encode(g))

    def euclid(o, g):
        za, zb = wm.encode(o), wm.encode(g)
        return mx.sqrt(mx.sum((za - zb) ** 2, axis=-1))

    return {"shared": shared, "own": lambda o, g: own.reach(o, g), "own_x4": lambda o, g: own4.reach(o, g),
            "euclid": euclid}


def plan_episode(layout, task, cost, budget: int, rng: random.Random, true_dist=None) -> int:
    """真实动力学 3 步前瞻：对 27 个动作序列，按真实转移算出每一步的观察，代价逐步求和，取最小的首个动作。"""
    g = task["goal"]
    gobs = W.encode_obs(W.ego_view(layout, g), g[2])
    pose = task["start"]
    for _ in range(budget):
        if (pose[0], pose[1]) == (g[0], g[1]):
            return 1
        if rng.random() < 0.05:
            pose = W.step(layout, pose, rng.randrange(W.N_ACTIONS))
            continue
        if true_dist is not None:
            tot = []
            for seq in SEQS:
                p, s = pose, 0.0
                for a in seq:
                    p = W.step(layout, p, a)
                    s += true_dist.get(p, 10 ** 6)
                tot.append(s)
        else:
            obs_rows, idx = [], []
            for si, seq in enumerate(SEQS):
                p = pose
                for a in seq:
                    p = W.step(layout, p, a)
                    obs_rows.append(W.encode_obs(W.ego_view(layout, p), p[2]))
            o = mx.array(np.stack(obs_rows))
            gg = mx.broadcast_to(mx.array(gobs[None]), o.shape)
            c = np.array(cost(o, gg)).reshape(len(SEQS), 3)
            tot = c.sum(1)
        tot = np.asarray(tot, dtype=np.float64) + 1e-6 * np.array([rng.random() for _ in SEQS])
        pose = W.step(layout, pose, SEQS[int(np.argmin(tot))][0])
    return int((pose[0], pose[1]) == (g[0], g[1]))


def success(cfg, tasks, costs: dict, seed: int) -> dict:
    out = {name: {"short": [], "long": []} for name in (*costs, "true")}
    for ti, task in enumerate(tasks):
        layout = W.make_layout(task["layout_seed"], cfg)
        budget = 2 * task["d_star"] + 20
        td = W.reverse_bfs_to_cell(layout, (task["goal"][0], task["goal"][1]))
        for name, fn in costs.items():
            out[name][task["kind"]].append(plan_episode(layout, task, fn, budget, random.Random(seed * 1009 + ti)))
        out["true"][task["kind"]].append(plan_episode(layout, task, None, budget, random.Random(seed * 1009 + ti), td))
    return {n: {k: (float(np.mean(v)) if v else None) for k, v in d.items()} for n, d in out.items()}


def rho_pairs(P, fn) -> dict:
    from ainerzero.v9.mini.evaluate import _spearman
    res = {}
    for name, (oa, ob, true_d, _k) in P.items():
        d = np.array(fn(oa, ob))
        ok = np.isfinite(true_d)
        res[name] = _spearman(d[ok], true_d[ok])
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--worlds", default="m1,m2")
    ap.add_argument("--seeds", default="0,1,2")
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
    logf = open(out / "log.txt", "w")
    for world in args.worlds.split(","):
        cfg = W.Config(**WORLDS[world])
        for seed in (int(s) for s in args.seeds.split(",")):
            t0 = time.time()
            seed0 = D.TRAIN_SEED0 + 1000 * seed
            tcfg = TrainConfig(steps=preset["steps"], seed=seed)
            ds = D.generate(preset["layouts"], preset["tpl"], preset["horizon"], cfg, seed0=seed0)
            ds4 = D.generate(preset["layouts"], 4 * preset["tpl"], preset["horizon"], cfg, seed0=seed0)
            wm, _ = train(ds, preset["tpl"], tcfg, log=lambda *_: None)
            own = train_own(ds, preset["tpl"], preset["steps"], seed, tcfg)
            own4 = train_own(ds4, 4 * preset["tpl"], preset["steps"], seed, tcfg)
            costs = cost_fns(wm, own, own4)
            P = pairs(ds, cfg, seed0, preset["tpl"], 12, np.random.default_rng(seed + 17))
            row = {"world": world, "seed": seed, "rho_train_maps": {n: rho_pairs(P, f) for n, f in costs.items()}}
            for split, s0 in (("train_maps", seed0), ("heldout_maps", D.EVAL_SEED0)):
                tasks = E.make_tasks(cfg, preset["eval_layouts"], preset["prefix"], preset["n_short"], preset["n_long"],
                                     eval_seed0=s0)
                row[split] = success(cfg, tasks, costs, seed)
            row["sec"] = round(time.time() - t0, 1)
            rows.append(row)
            msg = f"[{world} s{seed}] {row['sec']}s\n"
            for n in costs:
                r = row["rho_train_maps"][n]
                msg += (f"   {n:7s} rho same={r['same_traj']:.3f} cross={r['cross_traj']:.3f} | "
                        f"train short={row['train_maps'][n]['short']:.3f} long={row['train_maps'][n]['long']:.3f} | "
                        f"heldout short={row['heldout_maps'][n]['short']:.3f} long={row['heldout_maps'][n]['long']:.3f}\n")
            msg += (f"   true    train short={row['train_maps']['true']['short']:.3f} long={row['train_maps']['true']['long']:.3f} | "
                    f"heldout short={row['heldout_maps']['true']['short']:.3f} long={row['heldout_maps']['true']['long']:.3f}")
            print(msg, flush=True)
            logf.write(msg + "\n")
            logf.flush()
            (out / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
