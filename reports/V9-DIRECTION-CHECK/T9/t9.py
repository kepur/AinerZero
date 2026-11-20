"""T9（方向验证板，探索，不算证据）：保持重力方向的对称性（方向 15）。

三维小物理：无限地面 z=0，重力 9.8 向下，6 个半径 0.3 的球，球球弹性碰撞，落地恢复系数 0.9，dt 0.05，每回合 60 步。
训练集的水平速度方向限制在 +x 两侧 ±30°；测试集方向均匀（另有一个分布内测试集）。
逐球 MLP + 成对消息（L-int 结构），滚动训练 (10,1,1)，四个臂只换坐标系：
  plain  世界坐标
  se2h   每球坐标系：水平轴沿水平速度，竖直轴保持向上（重力写在结构里）
  se3g   每球三维坐标系：x 沿三维速度，第二轴取最近邻方向；重力向量转进来当输入
  se3    同 se3g，不给重力方向（只给离地高度）
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T9 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T9/t9.py --out reports/V9-DIRECTION-CHECK/T9/t9
"""
from __future__ import annotations

import argparse
import fcntl
import json
import math
from pathlib import Path
import sys
import time

import mlx.core as mx
import mlx.nn as nn
import mlx.optimizers as optim
import numpy as np

ROOT = Path(__file__).resolve().parents[3]
LOCK = ROOT / "artifacts" / "locks" / "m0-worker.lock"
R, G, DT, SUB, E_FLOOR = 0.3, 9.8, 0.05, 5, 0.9
N_BALLS, EP_STEPS, K = 6, 60, 10
MSG_RADIUS, HID, MSG = 1.5, 128, 64
EPS = 0.05
P_SCALE = 0.1
WEIGHTS = {1: 10.0, 5: 1.0, 10: 1.0}
ARMS = ("plain", "se2h", "se3g", "se3")


# ------------------------------------------------------------------ 物理
def physics(p, v, log=False):
    """p, v [B, n, 3]。返回 (p', v', floor_hit [B,n], ball_hit [B,n])。"""
    p, v = p.copy(), v.copy()
    B, n = p.shape[:2]
    fh = np.zeros((B, n), bool); bh = np.zeros((B, n), bool)
    h = DT / SUB
    for _ in range(SUB):
        v[..., 2] -= G * h
        p += v * h
        hit = (p[..., 2] < R) & (v[..., 2] < 0)
        v[..., 2] = np.where(hit, -E_FLOOR * v[..., 2], v[..., 2])
        p[..., 2] = np.maximum(p[..., 2], R)
        fh |= hit
        for i in range(n):
            for j in range(i + 1, n):
                d = p[:, j] - p[:, i]
                dist = np.linalg.norm(d, axis=-1)
                nrm = d / np.maximum(dist, 1e-9)[:, None]
                rel = ((v[:, j] - v[:, i]) * nrm).sum(-1)
                c = (dist < 2 * R) & (rel < 0)
                if c.any():
                    imp = (rel * c)[:, None] * nrm
                    v[:, i] += imp
                    v[:, j] -= imp
                    over = np.maximum(2 * R - dist, 0.0) * c
                    p[:, i] -= 0.5 * over[:, None] * nrm
                    p[:, j] += 0.5 * over[:, None] * nrm
                    p[..., 2] = np.maximum(p[..., 2], R)
                    bh[:, i] |= c; bh[:, j] |= c
    return p, v, fh, bh


# 命名空间到种子的固定表（不用 Python 的 hash：它对字符串加盐，跨进程不稳定）
NS_SEED = {"dirchk-t9-train": 9101, "dirchk-t9-test": 9102, "dirchk-t9-testin": 9103}


def _gen(seed, i, narrow):
    rng = np.random.default_rng([seed, i])
    pos = []
    while len(pos) < N_BALLS:
        q = np.array([rng.uniform(0, 6), rng.uniform(0, 6), rng.uniform(0.3, 3.0)])
        if all(np.linalg.norm(q - r) > 2 * R + 0.1 for r in pos):
            pos.append(q)
    p = np.array(pos)
    ang = rng.uniform(-math.pi / 6, math.pi / 6, N_BALLS) if narrow else rng.uniform(-math.pi, math.pi, N_BALLS)
    spd = rng.uniform(0.5, 2.0, N_BALLS)
    v = np.stack([np.cos(ang) * spd, np.sin(ang) * spd, rng.uniform(0, 3, N_BALLS)], -1)
    P, V, FH, BH = [p], [v], [], []
    for _ in range(EP_STEPS):
        p2, v2, fh, bh = physics(p[None], v[None])
        p, v = p2[0], v2[0]
        P.append(p); V.append(v); FH.append(fh[0]); BH.append(bh[0])
    return np.array(P), np.array(V), np.array(FH), np.array(BH)


# ------------------------------------------------------------------ 坐标系与网络
def unit(x, eps=EPS):
    return x / mx.sqrt((x ** 2).sum(-1, keepdims=True) + eps ** 2)


def frames(arm, p, v):
    """返回每球的三个基向量 (e1, e2, e3) [B,n,3] 各一个；plain 返回 None。"""
    if arm == "plain":
        return None
    B, n = p.shape[0], p.shape[1]
    if arm == "se2h":
        hv = mx.concatenate([v[..., :2], mx.zeros((B, n, 1))], -1)
        e1 = unit(hv)
        e2 = mx.concatenate([-e1[..., 1:2], e1[..., 0:1], mx.zeros((B, n, 1))], -1)
        e3 = mx.broadcast_to(mx.array([0.0, 0.0, 1.0]), (B, n, 3))
        return e1, e2, e3
    e1 = unit(v)
    d = p[:, None, :, :] - p[:, :, None, :]                       # d[b,i,j] = p_j - p_i
    dist = mx.sqrt((d ** 2).sum(-1) + 1e-12) + mx.eye(n)[None] * 1e6
    j = mx.argmin(dist, axis=-1)                                  # 最近邻
    u = mx.take_along_axis(d, j[..., None, None].astype(mx.int32) * mx.ones((1, 1, 1, 3), mx.int32), axis=2)[:, :, 0]
    u = u - (u * e1).sum(-1, keepdims=True) * e1
    e2 = unit(u)
    e3 = mx.stack([e1[..., 1] * e2[..., 2] - e1[..., 2] * e2[..., 1],
                   e1[..., 2] * e2[..., 0] - e1[..., 0] * e2[..., 2],
                   e1[..., 0] * e2[..., 1] - e1[..., 1] * e2[..., 0]], -1)
    return e1, e2, e3


def loc(x, F):
    e1, e2, e3 = F
    if x.ndim == e1.ndim + 1:                                      # 成对量 [B,i,j,3]，用接收者 i 的坐标系
        e1, e2, e3 = e1[:, :, None], e2[:, :, None], e3[:, :, None]
    return mx.stack([(x * e1).sum(-1), (x * e2).sum(-1), (x * e3).sum(-1)], -1)


class Net(nn.Module):
    def __init__(self, arm):
        super().__init__()
        self.arm = arm
        node = {"plain": 4, "se2h": 5, "se3g": 7, "se3": 4}[arm]
        self.msg1 = nn.Linear(8, MSG)
        self.msg2 = nn.Linear(MSG, MSG)
        self.up1 = nn.Linear(node + MSG, HID)
        self.up2 = nn.Linear(HID, HID)
        self.out = nn.Linear(HID, 6)

    def __call__(self, p, v):
        B, n = p.shape[0], p.shape[1]
        gap = p[..., 2:3] - R
        F = frames(self.arm, p, v)
        if F is None:
            node = mx.concatenate([gap, v], -1)
        else:
            lv = loc(v, F)
            mags = mx.concatenate([mx.sqrt((F[0] ** 2).sum(-1, keepdims=True)), mx.sqrt((F[1] ** 2).sum(-1, keepdims=True))], -1)
            if self.arm == "se2h":
                node = mx.concatenate([gap, lv, mags[..., :1]], -1)              # 5
            elif self.arm == "se3g":
                g = loc(mx.broadcast_to(mx.array([0.0, 0.0, -1.0]), (B, n, 3)), F)
                node = mx.concatenate([gap, lv[..., :1], g, mags], -1)          # 7
            else:
                node = mx.concatenate([gap, lv[..., :1], mags], -1)             # 4
        dp = p[:, None, :, :] - p[:, :, None, :]
        dv = v[:, None, :, :] - v[:, :, None, :]
        dist = mx.sqrt((dp ** 2).sum(-1, keepdims=True) + 1e-12)
        mask = (dist < MSG_RADIUS) * (1 - mx.eye(n)[None, :, :, None])
        if F is not None:
            dp, dv = loc(dp, F), loc(dv, F)
        m = nn.relu(self.msg2(nn.relu(self.msg1(mx.concatenate([dp, dv, dist, dist - 2 * R], -1)))))
        z = nn.relu(self.up2(nn.relu(self.up1(mx.concatenate([node, (m * mask).sum(2)], -1)))))
        o = self.out(z)
        if F is not None:
            e1, e2, e3 = F
            dpo = o[..., 0:1] * e1 + o[..., 1:2] * e2 + o[..., 2:3] * e3
            dvo = o[..., 3:4] * e1 + o[..., 4:5] * e2 + o[..., 5:6] * e3
        else:
            dpo, dvo = o[..., 0:3], o[..., 3:6]
        return p + v * DT + dpo * P_SCALE, v + dvo


def loss_fn(model, b):
    p, v = b["p"], b["v"]
    loss = mx.array(0.0)
    for k in range(1, K + 1):
        p, v = model(p, v)
        if k in WEIGHTS:
            loss = loss + WEIGHTS[k] * ((((p - b[f"p{k}"]) / P_SCALE) ** 2).mean() + ((v - b[f"v{k}"]) ** 2).mean())
    return loss


def make_pool(eps, n_samples, rng):
    E = len(eps)
    ei = rng.integers(0, E, n_samples)
    ti = rng.integers(0, EP_STEPS - K + 1, n_samples)
    out = {"p": np.stack([eps[e][0][t] for e, t in zip(ei, ti)]), "v": np.stack([eps[e][1][t] for e, t in zip(ei, ti)])}
    for k in WEIGHTS:
        out[f"p{k}"] = np.stack([eps[e][0][t + k] for e, t in zip(ei, ti)])
        out[f"v{k}"] = np.stack([eps[e][1][t + k] for e, t in zip(ei, ti)])
    return {k: x.astype(np.float32) for k, x in out.items()}


def train(arm, pool, steps, batch, seed):
    mx.random.seed(seed)
    model = Net(arm)
    mx.eval(model.parameters())
    opt = optim.Adam(learning_rate=1e-3)
    vg = nn.value_and_grad(model, loss_fn)
    rng = np.random.default_rng(seed)
    N = len(pool["p"])
    log = []
    for t in range(1, steps + 1):
        idx = rng.integers(0, N, batch)
        b = {k: mx.array(x[idx]) for k, x in pool.items()}
        loss, g = vg(model, b)
        g, norm = optim.clip_grad_norm(g, max_norm=10.0)
        opt.update(model, g)
        mx.eval(model.parameters(), opt.state, loss)
        if not np.isfinite(float(loss)):
            raise FloatingPointError(f"{arm} seed {seed}: non-finite loss at {t}")
        if t % 500 == 0 or t == steps:
            log.append((t, float(loss)))
    return model, log


def evaluate(model, eps):
    P0, PK, groups = [], [], {"air": [], "floor": [], "ball": []}
    for P, V, FH, BH in eps:
        for t in range(0, EP_STEPS - K + 1, 10):
            P0.append((P[t], V[t])); PK.append(P[t + K])
            fh = FH[t:t + K].any(0); bh = BH[t:t + K].any(0)
            groups["floor"].append(fh & ~bh); groups["ball"].append(bh); groups["air"].append(~fh & ~bh)
    p = mx.array(np.stack([a for a, _ in P0]).astype(np.float32))
    v = mx.array(np.stack([b for _, b in P0]).astype(np.float32))
    for _ in range(K):
        p, v = model(p, v)
    mx.eval(p)
    err = np.linalg.norm(np.array(p) - np.stack(PK), axis=-1)
    out = {"all": float(err.mean())}
    for g, m in groups.items():
        m = np.stack(m)
        out[g] = float(err[m].mean()) if m.any() else None
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--sizes", default="2000,20000")
    ap.add_argument("--steps", type=int, default=1500)
    ap.add_argument("--batch", type=int, default=64)
    ap.add_argument("--n-train", type=int, default=400)
    ap.add_argument("--n-test", type=int, default=100)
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

    t0 = time.time()
    train_eps = [_gen(NS_SEED["dirchk-t9-train"], i, True) for i in range(args.n_train)]
    test = [_gen(NS_SEED["dirchk-t9-test"], i, False) for i in range(args.n_test)]
    test_in = [_gen(NS_SEED["dirchk-t9-testin"], i, True) for i in range(args.n_test)]
    fl = np.mean([e[2].any(-1).mean() for e in test]); bl = np.mean([e[3].any(-1).mean() for e in test])
    log(f"[data] 训练 {len(train_eps)} 回合，测试 {len(test)}+{len(test_in)}；每步有球落地的比例 {fl:.3f}，有球相碰 {bl:.3f}；{time.time() - t0:.0f}s")
    rows = []
    for seed in (int(x) for x in args.seeds.split(",")):
        for size in (int(x) for x in args.sizes.split(",")):
            n_ep = max(1, min(len(train_eps), size // (EP_STEPS - K + 1) + 1)) if size < 20000 else len(train_eps)
            pool = make_pool(train_eps[:n_ep], size, np.random.default_rng([seed, size]))
            for arm in args.arms.split(","):
                ts = time.time()
                model, tlog = train(arm, pool, args.steps, args.batch, seed)
                res = {"test": evaluate(model, test), "test_in": evaluate(model, test_in)}
                rows.append({"seed": seed, "size": size, "n_train_episodes": n_ep, "arm": arm, "eval": res,
                             "train_log": tlog, "sec": round(time.time() - ts, 1)})
                log(f"[s{seed} n{size} {arm}] 均匀方向 all={res['test']['all']:.4f} 空中={res['test']['air']:.4f} "
                    f"落地={res['test']['floor']:.4f} 碰球={res['test']['ball']:.4f} | 分布内 all={res['test_in']['all']:.4f} "
                    f"| loss={tlog[-1][1]:.3f} ({rows[-1]['sec']}s)")
            (out / "results.json").write_text(json.dumps({"runs": rows, "args": vars(args) | {"out": str(args.out)}},
                                                         ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
