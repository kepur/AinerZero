"""T1c（方向验证板，探索，不算证据）：修学到的规划代价——分清方法问题与信息问题（方向 1）。

时序差分学距离：d(o, g) 的目标 = 0（o 已在目标格）或 1 + min_a d_targ(o′_a, g)，o′_a 是三个动作各走一步后的
真实观察（特权，只作诊断），目标网络取滑动平均（系数 0.98），距离上限 60；目标按 HER 式抽取（20% 当前状态、40% 同轨迹往后 1–40 步、40% 同图随机）。输入只有单帧观察（视野 + 指南针）。
  single  每个种子一张图，在这张图上训练与测试
  multi   quick 档 60 张训练图上训练，在这些图上测试
两种设置都另跑 T1a-2 的 QRL 自带编码器臂（own）作对照；真值距离作上界。
测量：跨轨迹 / 同轨迹配对的秩相关（复用 t1a_diag.pairs），短、长目标成功率（t1a2 的真实动力学 3 步前瞻规划器）。
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T1c 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T1/t1c.py --out reports/V9-DIRECTION-CHECK/T1/t1c
"""
from __future__ import annotations

import argparse
import fcntl
import json
from pathlib import Path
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
from ainerzero.v9.mini.model import mlp  # noqa: E402
from ainerzero.v9.mini.run import PRESETS, WORLDS  # noqa: E402
from ainerzero.v9.mini.train import TrainConfig  # noqa: E402
import t1a2  # noqa: E402

LOCK = ROOT / "artifacts" / "locks" / "m0-worker.lock"
CAP = 60.0


class TDDist(nn.Module):
    def __init__(self, obs_dim, hidden=512):
        super().__init__()
        self.f = mlp([2 * obs_dim, hidden, hidden, hidden, 1])

    def __call__(self, o, g):
        return CAP * mx.sigmoid(self.f(mx.concatenate([o, g], -1))[..., 0] - 2.0)


def successors(ds, layouts):
    """每个数据状态三个动作各走一步后的观察 [N, T+1, 3, D]，以及是否进入各状态的格子（用于判断到达）。"""
    N, T1, Dd = ds.obs.shape
    succ = np.zeros((N, T1, W.N_ACTIONS, Dd), np.float32)
    cells = np.zeros((N, T1, W.N_ACTIONS, 2), np.int16)
    for i in range(N):
        lay = layouts[ds.layout_id[i]]
        for t in range(T1):
            p = tuple(int(v) for v in ds.pose[i, t])
            for a in range(W.N_ACTIONS):
                q = W.step(lay, p, a)
                succ[i, t, a] = W.encode_obs(W.ego_view(lay, q), q[2])
                cells[i, t, a] = (q[0], q[1])
    return succ, cells


def pose_feats(pose, n):
    """诊断输入：格子位置 one-hot（x, y 各 n 维）加朝向 one-hot。"""
    pose = np.asarray(pose)
    return np.concatenate([np.eye(n)[pose[..., 0]], np.eye(n)[pose[..., 1]], np.eye(4)[pose[..., 2]]], -1).astype(np.float32)


def train_td(ds, layouts, steps, seed, batch=512, lr=3e-4, tau=0.98, log=print, use_pose=False):
    mx.random.seed(seed)
    rng = np.random.default_rng(seed)
    succ, scells = successors(ds, layouts)
    N, T1 = ds.obs.shape[:2]
    n = layouts[0].cfg.size
    if use_pose:
        X = pose_feats(ds.pose, n)
        spose = np.zeros(succ.shape[:3] + (3,), np.int64)
        for i in range(N):
            lay = layouts[ds.layout_id[i]]
            for t in range(T1):
                p = tuple(int(v) for v in ds.pose[i, t])
                for a in range(W.N_ACTIONS):
                    spose[i, t, a] = W.step(lay, p, a)
        succ = pose_feats(spose, n)
    else:
        X = ds.obs
    by_layout = {}
    for i in range(N):
        by_layout.setdefault(int(ds.layout_id[i]), []).append(i)
    net, targ = TDDist(X.shape[-1]), TDDist(X.shape[-1])
    mx.eval(net.parameters())
    targ.update(net.parameters())
    opt = optim.Adam(learning_rate=lr)

    def loss_fn(m, o, g, y):
        d = m(o, g)
        return nn.losses.huber_loss(d, y, reduction="mean")

    vg = nn.value_and_grad(net, loss_fn)
    hist = []
    for step in range(1, steps + 1):
        ti = rng.integers(0, N, batch); tt = rng.integers(0, T1, batch)
        # HER 式抽目标：20% 取当前状态本身，40% 取同一条轨迹往后 1–40 步，40% 取同图随机
        kind = rng.random(batch)
        gi = np.array([rng.choice(by_layout[int(ds.layout_id[i])]) for i in ti]); gt = rng.integers(0, T1, batch)
        fut = np.minimum(tt + rng.integers(1, 41, batch), T1 - 1)
        gi = np.where(kind < 0.6, ti, gi); gt = np.where(kind < 0.2, tt, np.where(kind < 0.6, fut, gt))
        o, g = X[ti, tt], X[gi, gt]
        gcell = ds.pose[gi, gt, :2]
        here = (ds.pose[ti, tt, :2] == gcell).all(-1)
        so = succ[ti, tt]                                                    # [B, 3, D]
        sat = (scells[ti, tt] == gcell[:, None]).all(-1)                     # [B, 3]
        gg = np.repeat(g[:, None], W.N_ACTIONS, 1)
        dn = np.array(targ(mx.array(so.reshape(-1, so.shape[-1])), mx.array(gg.reshape(-1, gg.shape[-1])))).reshape(batch, -1)
        dn = np.where(sat, 0.0, dn)
        y = np.where(here, 0.0, np.minimum(1.0 + dn.min(1), CAP)).astype(np.float32)
        loss, grads = vg(net, mx.array(o), mx.array(g), mx.array(y))
        opt.update(net, grads)
        mx.eval(net.parameters(), opt.state, loss)
        targ.update(_unflat(net, targ, tau))
        mx.eval(targ.parameters())
        if step % 1000 == 0 or step == 1:
            hist.append({"step": step, "loss": float(loss), "mean_target": float(y.mean())})
            log(f"      td step {step} loss {float(loss):.3f} 目标均值 {float(y.mean()):.2f}")
    net.use_pose, net.n = use_pose, n
    return net, hist


def _unflat(net, targ, tau):
    from mlx.utils import tree_flatten, tree_unflatten
    a, b = dict(tree_flatten(net.parameters())), dict(tree_flatten(targ.parameters()))
    return tree_unflatten([(k, tau * b[k] + (1 - tau) * a[k]) for k in a])


def pairs_pose(ds, cfg, seed0, n_layouts, rng):
    """同 t1a_diag.pairs（同样的抽样顺序），另返回两端的真实位姿。"""
    same, cross = [], []
    cache = {}
    for li in range(n_layouts):
        layout = W.make_layout(seed0 + li, cfg)
        trajs = np.where(ds.layout_id == li)[0]
        for _ in range(60):
            ti = int(rng.choice(trajs))
            t = int(rng.integers(0, ds.horizon - 1))
            k = int(rng.integers(1, min(40, ds.horizon - t) + 1))
            same.append((ti, t, ti, t + k, k, layout))
            tj = int(rng.choice(trajs[trajs != ti]))
            u = int(rng.integers(0, ds.horizon + 1))
            cross.append((ti, t, tj, u, None, layout))
    out = {}
    for name, rows in (("same_traj", same), ("cross_traj", cross)):
        td = []
        for r in rows:
            a, b = tuple(int(v) for v in ds.pose[r[0], r[1]]), tuple(int(v) for v in ds.pose[r[2], r[3]])
            key = (id(r[5]), a)
            if key not in cache:
                cache[key] = W.pose_bfs(r[5], a)
            td.append(cache[key].get(b))
        out[name] = (mx.array(np.stack([ds.obs[r[0], r[1]] for r in rows])), mx.array(np.stack([ds.obs[r[2], r[3]] for r in rows])),
                     np.array([np.nan if v is None else v for v in td], dtype=np.float64),
                     np.array([r[4] if r[4] is not None else np.nan for r in rows], dtype=np.float64),
                     np.stack([ds.pose[r[0], r[1]] for r in rows]).astype(np.int64),
                     np.stack([ds.pose[r[2], r[3]] for r in rows]).astype(np.int64))
    return out


def rho_pose(P, net, n):
    """td_pose 臂的秩相关：pairs() 只存了观察，这里按同样的配对重算真实位姿特征。"""
    from ainerzero.v9.mini.evaluate import _spearman
    res = {}
    for name, (oa, ob, true_d, _k, pa, pb) in P.items():
        d = np.array(net(mx.array(pose_feats(pa, n)), mx.array(pose_feats(pb, n))))
        ok = np.isfinite(true_d)
        res[name] = _spearman(d[ok], true_d[ok])
    return res


def run_setting(name, cfg, seed, preset, td_steps, log):
    seed0 = D.TRAIN_SEED0 + 1000 * seed
    if name == "single":
        n_lay, tpl = 1, 16
        ds = D.generate(1, tpl, preset["horizon"], cfg, seed0=seed0)
        tasks = E.make_tasks(cfg, 1, preset["prefix"], 10, 10, eval_seed0=seed0)
    else:
        n_lay, tpl = preset["layouts"], preset["tpl"]
        ds = D.generate(n_lay, tpl, preset["horizon"], cfg, seed0=seed0)
        tasks = E.make_tasks(cfg, preset["eval_layouts"], preset["prefix"], preset["n_short"], preset["n_long"],
                             eval_seed0=seed0)
    layouts = [W.make_layout(seed0 + i, cfg) for i in range(n_lay)]
    t0 = time.time()
    td, hist = train_td(ds, layouts, td_steps, seed, log=log)
    t_td = time.time() - t0
    own = t1a2.train_own(ds, tpl, preset["steps"], seed, TrainConfig(steps=preset["steps"], seed=seed))
    costs = {"td": lambda o, g: td(o, g), "own_qrl": lambda o, g: own.reach(o, g)}
    P6 = pairs_pose(ds, cfg, seed0, min(12, n_lay), np.random.default_rng(seed + 17))
    P = {k: v[:4] for k, v in P6.items()}
    rho = {n: t1a2.rho_pairs(P, f) for n, f in costs.items()}
    succ = t1a2.success(cfg, tasks, costs, seed)
    return {"setting": name, "seed": seed, "n_layouts": n_lay, "tpl": tpl, "td_train_sec": round(t_td, 1),
            "td_history": hist, "rho": rho, "success": succ}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--world", default="m1")
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--settings", default="single,multi")
    ap.add_argument("--td-steps", type=int, default=10000)
    ap.add_argument("--qrl-steps", type=int)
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
    if args.qrl_steps:
        preset["steps"] = args.qrl_steps
    cfg = W.Config(**WORLDS[args.world])
    rows = []
    t0 = time.time()
    for seed in (int(x) for x in args.seeds.split(",")):
        for name in args.settings.split(","):
            ts = time.time()
            r = run_setting(name, cfg, seed, preset, args.td_steps, log)
            r["sec"] = round(time.time() - ts, 1)
            rows.append(r)
            msg = f"[{name} s{seed}] {r['sec']}s"
            f3 = lambda x: "—" if x is None else f"{x:.3f}"
            for n in ("td", "own_qrl"):
                msg += (f"\n   {n:8s} rho cross={f3(r['rho'][n]['cross_traj'])} same={f3(r['rho'][n]['same_traj'])} | "
                        f"short={f3(r['success'][n]['short'])} long={f3(r['success'][n]['long'])}")
            msg += f"\n   true     short={f3(r['success']['true']['short'])} long={f3(r['success']['true']['long'])}"
            log(msg)
            (out / "results.json").write_text(json.dumps({"runs": rows, "args": vars(args) | {"out": str(args.out)}},
                                                         ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
