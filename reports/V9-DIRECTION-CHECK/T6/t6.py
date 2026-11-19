"""T6（方向验证板，探索，不算证据）：用估计位姿做规范化（架构式 9），对照不规范化。

S4 圆盘世界。圆盘是自我观测的（智能体系里准确），墙和柱来自地图（房间系里准确）；
估计位姿 ĝ = g·E(ε) 让两类输入之间错开 ĝg⁻¹。同一个 L-int 式网络（S4 learned_mlx 的结构），只换坐标系：
  A  房间系（地图准确，墙对齐坐标轴；S4 原做法，对照）
  B  起点里程计系（本回合第一步的智能体位姿为原点；不规范化）
  C  当前智能体系（式 9：估计位姿规范化），训练时按登记量级注入位姿误差
  C0 同 C，训练用真值位姿，只在评测时加误差
A、B、C 训练时都注入登记量级的误差；墙的特征统一为「间隙 + 法向」。
登记量级 σ_xy = 0.1、σ_θ = 3°；评测梯度 0、0.5、1、2、4 倍（各臂、各窗口用同一组抽样）。
另算「完美模型的配准下限」：真实物理从错位后的圆盘状态推 10 步，与同样错位的真值比。
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T6 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T6/t6.py --out reports/V9-DIRECTION-CHECK/T6/t6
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
sys.path.insert(0, str(ROOT / "src"))

from ainerzero.v9.experiments.s4 import learned_mlx as L  # noqa: E402
from ainerzero.v9.experiments.s4 import world as W  # noqa: E402

LOCK = ROOT / "artifacts" / "locks" / "m0-worker.lock"
K = 10
SIG_XY, SIG_TH = 0.1, math.radians(3.0)
LADDER = (0.0, 0.5, 1.0, 2.0, 4.0)
ARMS = ("A", "B", "C", "C0")
WEIGHTS = (10.0, 1.0, 1.0)
R_D, ARENA = L.RADIUS, L.ARENA
WALL_Q = np.array([[0.0, 0.0], [ARENA, 0.0], [0.0, 0.0], [0.0, ARENA]])
WALL_N = np.array([[1.0, 0.0], [-1.0, 0.0], [0.0, 1.0], [0.0, -1.0]])
NODE_G = 4 + 3 * 4 + 4 * W.N_PILLARS


# ------------------------------------------------------------------ SE(2) 刚体变换（批量，(R [S,2,2], t [S,2])）
def rot(th):
    c, s = np.cos(th), np.sin(th)
    return np.stack([np.stack([c, -s], -1), np.stack([s, c], -1)], -2)


def pose(x, y, th):
    return rot(np.asarray(th, float)), np.stack([np.asarray(x, float), np.asarray(y, float)], -1)


def comp(a, b):
    return a[0] @ b[0], np.einsum("sij,sj->si", a[0], b[1]) + a[1]


def inv(a):
    rt = np.swapaxes(a[0], -1, -2)
    return rt, -np.einsum("sij,sj->si", rt, a[1])


def ident(n):
    return np.broadcast_to(np.eye(2), (n, 2, 2)).copy(), np.zeros((n, 2))


def apts(a, P):
    return np.einsum("sij,skj->ski", a[0], P) + a[1][:, None, :]


def avec(a, V):
    return np.einsum("sij,skj->ski", a[0], V)


def frames(arm: str, g, s, eps):
    """返回 (D 圆盘变换, F 地图变换)。g、s 是 (x, y, h) 数组 [S,3]，eps [S,3]。"""
    n = len(g)
    G = pose(g[:, 0], g[:, 1], g[:, 2])
    Gh = comp(G, pose(eps[:, 0], eps[:, 1], eps[:, 2]))
    TA = comp(Gh, inv(G))                                  # 圆盘相对地图的错位
    F = {"A": ident(n), "B": inv(pose(s[:, 0], s[:, 1], s[:, 2])), "C": inv(Gh), "C0": inv(Gh)}[arm]
    return comp(F, TA), F


def to_frame(arm, g, s, eps, p, v, pil, labels=None):
    D, F = frames(arm, g, s, eps)
    n = len(g)
    out = {"p": apts(D, p), "v": avec(D, v),
           "wq": apts(F, np.broadcast_to(WALL_Q, (n, 4, 2))), "wn": avec(F, np.broadcast_to(WALL_N, (n, 4, 2))),
           "pc": apts(F, pil[:, :, :2]), "pr": pil[:, :, 2:3].copy()}
    for k, x in (labels or {}).items():
        out[k] = apts(D, x) if k[0] == "p" else avec(D, x)
    return out, D


# ------------------------------------------------------------------ 网络：L-int 结构，墙用「间隙 + 法向」
class GDyn(nn.Module):
    def __init__(self):
        super().__init__()
        self.msg1 = nn.Linear(6, L.MSG)
        self.msg2 = nn.Linear(L.MSG, L.MSG)
        self.contact = nn.Linear(L.MSG, 1)
        self.up1 = nn.Linear(NODE_G + L.MSG, L.HID)
        self.up2 = nn.Linear(L.HID, L.HID)
        self.out = nn.Linear(L.HID, 4)

    @staticmethod
    def feats(p, v, wq, wn, pc, pr):
        B, n = p.shape[0], p.shape[1]
        gap = ((p[:, :, None, :] - wq[:, None]) * wn[:, None]).sum(-1) - R_D           # [B,n,4]
        nb = mx.broadcast_to(wn[:, None], (B, n, 4, 2))
        walls = mx.concatenate([gap[..., None] / ARENA, nb], -1).reshape(B, n, 12)
        rel = pc[:, None] - p[:, :, None]                                             # [B,n,3,2]
        dist = mx.sqrt((rel ** 2).sum(-1, keepdims=True) + 1e-12)
        rb = mx.broadcast_to(pr[:, None], dist.shape)
        pg = mx.concatenate([rel / ARENA, (dist - rb - R_D) / ARENA, rb / ARENA], -1).reshape(B, n, 4 * W.N_PILLARS)
        return mx.concatenate([p / ARENA, v, walls, pg], -1)

    def __call__(self, p, v, wq, wn, pc, pr):
        dp, dv, dist, mask = L.pair_geometry(p, v)
        m = nn.relu(self.msg2(nn.relu(self.msg1(mx.concatenate([dp, dv, dist, dist - 2 * R_D], -1)))))
        logits = self.contact(m)[..., 0]
        z = nn.relu(self.up2(nn.relu(self.up1(mx.concatenate([self.feats(p, v, wq, wn, pc, pr), (m * mask).sum(2)], -1)))))
        o = self.out(z)
        return p + v * L.DT + o[..., 0:2] * L.P_SCALE, v + o[..., 2:4], logits


def loss_fn(model, b):
    p, v = b["p"], b["v"]
    ctx = (b["wq"], b["wn"], b["pc"], b["pr"])
    loss = mx.array(0.0)
    for k in range(1, K + 1):
        p, v, logits = model(p, v, *ctx)
        if k == 1:
            n = p.shape[1]
            off = 1 - mx.eye(n)[None]
            bce = nn.losses.binary_cross_entropy(logits, b["contact"], with_logits=True, reduction="none")
            loss = loss + L.CONTACT_WEIGHT * (bce * off).sum() / mx.maximum(off.sum() * p.shape[0], 1)
        if k in L.ROLLOUT:
            w = WEIGHTS[L.ROLLOUT.index(k)]
            loss = loss + w * ((((p - b[f"p{k}"]) / L.P_SCALE) ** 2).mean() + ((v - b[f"v{k}"]) ** 2).mean())
    return loss


def train(pool: L.Pool, steps: int, batch: int, seed: int):
    mx.random.seed(seed)
    model = GDyn()
    mx.eval(model.parameters())
    opt = optim.Adam(learning_rate=1e-3)
    vg = nn.value_and_grad(model, loss_fn)
    rng = np.random.default_rng(seed)
    log = []
    for t, (n, idx) in enumerate(L.batches(pool, steps, batch, rng, coll_share=L.COLL_SHARE, near_share=L.NEAR_SHARE), 1):
        b = {k: mx.array(v[idx]) for k, v in pool.by_n[n].items() if k not in ("g", "s")}
        loss, grads = vg(model, b)
        grads, norm = optim.clip_grad_norm(grads, max_norm=L.CLIP)
        mx.eval(loss, norm)
        if not (np.isfinite(float(loss)) and np.isfinite(float(norm))):
            raise FloatingPointError(f"seed {seed}: non-finite at step {t}")
        opt.update(model, grads)
        mx.eval(model.parameters(), opt.state)
        if t % 250 == 0 or t == steps:
            log.append((t, float(loss)))
    return model, log


# ------------------------------------------------------------------ 数据
def make_pool(episodes, n_samples, rng):
    """同 learned_mlx.make_pool（扰动、物理标注 1/5/10 步），另记每个样本的智能体位姿 g 与本回合起点位姿 s。"""
    draws = []
    for _ in range(n_samples):
        e = int(rng.integers(len(episodes)))
        t = int(rng.integers(len(episodes[e].steps)))
        st = episodes[e].steps[t]
        pos, vel = L.perturb(st.positions, st.velocities, rng, exact=rng.random() < L.EXACT_FRAC)
        draws.append((e, t, pos, vel))
    groups = {}
    for i, (e, _, pos, _) in enumerate(draws):
        groups.setdefault((len(pos), e), []).append(i)
    rows = {}
    for (n, e), idx in sorted(groups.items()):
        pillars = tuple(map(tuple, episodes[e].pillars))
        P = np.stack([draws[i][2] for i in idx]); V = np.stack([draws[i][3] for i in idx])
        contact = np.zeros((len(idx), n, n), np.float32)
        p1, v1 = np.empty_like(P), np.empty_like(V)
        for b in range(len(idx)):
            pb, vb, c = W.physics(P[b:b + 1], V[b:b + 1], pillars, log=True)
            p1[b], v1[b] = pb[0], vb[0]
            for kind, i, j in c:
                if kind == "disk":
                    contact[b, i, j] = contact[b, j, i] = 1.0
        out = rows.setdefault(n, {"p": [], "v": [], "pil": [], "contact": [], "g": [], "s": [],
                                  **{f"{x}{k}": [] for k in L.ROLLOUT for x in "pv"}})
        out["p"].append(P); out["v"].append(V); out["contact"].append(contact)
        out["pil"].append(np.broadcast_to(np.array(pillars, float), (len(idx), W.N_PILLARS, 3)))
        out["g"].append(np.array([episodes[e].steps[draws[i][1]].agent for i in idx]))
        out["s"].append(np.array([episodes[e].steps[0].agent for _ in idx]))
        p, v = p1, v1
        for k in range(1, max(L.ROLLOUT) + 1):
            if k > 1:
                p, v, _ = W.physics(p, v, pillars)
            if k in L.ROLLOUT:
                out[f"p{k}"].append(p); out[f"v{k}"].append(v)
    return {n: {k: np.concatenate(v) for k, v in d.items()} for n, d in sorted(rows.items())}


def arm_pool(room: dict, arm: str, rng) -> L.Pool:
    by_n = {}
    for n, d in room.items():
        S = len(d["p"])
        eps = np.zeros((S, 3)) if arm == "C0" else rng.normal(0, 1, (S, 3)) * [SIG_XY, SIG_XY, SIG_TH]
        labels = {f"{x}{k}": d[f"{x}{k}"] for k in L.ROLLOUT for x in "pv"}
        out, _ = to_frame(arm, d["g"], d["s"], eps, d["p"], d["v"], d["pil"], labels)
        out["contact"] = d["contact"]
        by_n[n] = {k: np.asarray(v, np.float32) for k, v in out.items()}
    return L.Pool(by_n)


def eval_windows(eps, stride=10):
    rows = []
    for ei, e in enumerate(eps):
        for t in range(0, len(e.steps) - K - 1, stride):
            geo = np.zeros(e.n_disks, bool); dsk = np.zeros(e.n_disks, bool)
            for st in e.steps[t:t + K]:
                for kind, i, j in st.contacts:
                    if kind == "disk":
                        dsk[i] = dsk[j] = True
                    else:
                        geo[i] = True
            rows.append({"ep": ei, "t": t, "geo": geo, "disk": dsk & ~geo, "free": ~geo & ~dsk})
    return rows


def eval_arrays(eps, wins):
    M = len(wins)
    P0 = np.stack([eps[w["ep"]].steps[w["t"]].positions for w in wins])
    V0 = np.stack([eps[w["ep"]].steps[w["t"]].velocities for w in wins])
    PK = np.stack([np.stack([eps[w["ep"]].steps[w["t"] + k].positions for k in range(1, K + 1)]) for w in wins])  # [M,K,n,2]
    pil = np.stack([np.array(eps[w["ep"]].pillars, float) for w in wins])
    g = np.array([eps[w["ep"]].steps[w["t"]].agent for w in wins])
    s = np.array([eps[w["ep"]].steps[0].agent for w in wins])
    z = np.random.default_rng(20261119).normal(0, 1, (M, 3)) * [SIG_XY, SIG_XY, SIG_TH]
    groups = {key: np.stack([w[key] for w in wins]) for key in ("geo", "disk", "free")}
    return P0, V0, PK, pil, g, s, z, groups


def summarize(err, groups):
    """err [M,K,n] -> 第 1、5、10 步，各组与全部的均值。"""
    out = {}
    for k in (1, 5, 10):
        e = err[:, k - 1]
        out[k] = {"all": float(e.mean())} | {key: float(e[m].mean()) if m.any() else None for key, m in groups.items()}
    return out


def rollout_model(model, inp):
    p, v = mx.array(inp["p"].astype(np.float32)), mx.array(inp["v"].astype(np.float32))
    ctx = tuple(mx.array(inp[k].astype(np.float32)) for k in ("wq", "wn", "pc", "pr"))
    traj = []
    for _ in range(K):
        p, v, _ = model(p, v, *ctx)
        mx.eval(p, v)
        traj.append(np.array(p, dtype=np.float64))
    return np.stack(traj, 1)                                   # [M,K,n,2]


def evaluate(model, arm, arrs):
    P0, V0, PK, pil, g, s, z, groups = arrs
    res = {}
    for lam in LADDER:
        inp, D = to_frame(arm, g, s, z * lam, P0, V0, pil)
        pred = rollout_model(model, inp)
        truth = np.stack([apts(D, PK[:, k]) for k in range(K)], 1)
        res[str(lam)] = summarize(np.linalg.norm(pred - truth, axis=-1), groups)
    return res


def oracle_floor(eps, wins, arrs):
    """完美模型的配准下限：在房间系里，真实物理从错位的圆盘状态（ĝg⁻¹·x）推 10 步，对比同样错位的真值。"""
    P0, V0, PK, pil, g, s, z, groups = arrs
    res = {}
    for lam in LADDER:
        D, _ = frames("A", g, s, z * lam)
        p, v = apts(D, P0), avec(D, V0)
        truth = np.stack([apts(D, PK[:, k]) for k in range(K)], 1)
        pred = np.empty_like(truth)
        for ei in sorted({w["ep"] for w in wins}):
            m = np.array([w["ep"] == ei for w in wins])
            pillars = tuple(map(tuple, eps[ei].pillars))
            pp, vv = np.clip(p[m], R_D, ARENA - R_D), v[m]
            for k in range(K):
                pp, vv, _ = W.physics(pp, vv, pillars)
                pred[m, k] = pp
        res[str(lam)] = summarize(np.linalg.norm(pred - truth, axis=-1), groups)
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--samples", type=int, default=20000)
    ap.add_argument("--steps", type=int, default=1500)
    ap.add_argument("--batch", type=int, default=64)
    ap.add_argument("--n-train", type=int, default=40)
    ap.add_argument("--n-eval", type=int, default=20)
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
    train_eps = [W.generate_episode("dirchk-t6-train", i, 6) for i in range(args.n_train)]
    eval_eps = [W.generate_episode("dirchk-t6-eval", i, 6) for i in range(args.n_eval)]
    wins = eval_windows(eval_eps)
    arrs = eval_arrays(eval_eps, wins)
    gm = arrs[7]
    log(f"[data] {len(wins)} 个评测窗口；盘数 geo={int(gm['geo'].sum())} disk={int(gm['disk'].sum())} "
        f"free={int(gm['free'].sum())}；{time.time() - t0:.0f}s")
    floor = oracle_floor(eval_eps, wins, arrs)
    log("[floor] 配准下限 k10 all/geo: " + " ".join(f"λ={lam}:{floor[lam][10]['all']:.4f}/{floor[lam][10]['geo']:.4f}"
                                                for lam in floor))
    rows = []
    for seed in (int(x) for x in args.seeds.split(",")):
        ts = time.time()
        room = make_pool(train_eps, args.samples, np.random.default_rng(seed))
        log(f"[s{seed}] 样本池 {sum(len(d['p']) for d in room.values())}，{time.time() - ts:.0f}s")
        row = {"seed": seed}
        for arm in args.arms.split(","):
            ts = time.time()
            pool = arm_pool(room, arm, np.random.default_rng([seed, ARMS.index(arm), 6]))
            model, tlog = train(pool, args.steps, args.batch, seed)
            ev = evaluate(model, arm, arrs)
            row[arm] = {"eval": ev, "train_log": tlog, "train_sec": round(time.time() - ts, 1)}
            log(f"[s{seed} {arm}] k10 all: " + " ".join(f"{lam}:{ev[lam][10]['all']:.4f}" for lam in ev) +
                f" | geo@1x {ev['1.0'][10]['geo']:.4f} geo@0 {ev['0.0'][10]['geo']:.4f}  loss={tlog[-1][1]:.4f} ({row[arm]['train_sec']}s)")
        rows.append(row)
        (out / "results.json").write_text(json.dumps(
            {"sigma": {"xy": SIG_XY, "theta_deg": 3.0}, "ladder": LADDER, "n_windows": len(wins),
             "n_disks": {k: int(v.sum()) for k, v in gm.items()}, "floor": floor, "runs": rows,
             "args": vars(args) | {"out": str(args.out)}}, ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
