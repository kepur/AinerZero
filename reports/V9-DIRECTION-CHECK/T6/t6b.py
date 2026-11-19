"""T6b（方向验证板，探索，不算证据）：智能体系的学习代价能否用物体系消掉；C 胜 B 是否只因见过的朝向多。

沿用 t6.py 的数据、种子、误差量级与训练设置。五个臂：
  A、B、C  同 T6（复现检查）
  D        物体系：每个盘以自己为原点、x 轴沿自己的速度（ε=0.05 软化）；墙法向、柱相对位置、成对相对位置与速度
           都转进该坐标系，输出在该坐标系里再转回。无绝对坐标，构造上与外部坐标系无关。训练与评测用 C 的输入。
  Baug     B 的坐标系，训练时每个样本再套随机刚体变换（朝向均匀、平移 ±10）；评测不套。
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T6b 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T6/t6b.py --out reports/V9-DIRECTION-CHECK/T6/t6b
"""
from __future__ import annotations

import argparse
import fcntl
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mlx.core as mx  # noqa: E402
import mlx.nn as nn  # noqa: E402
import mlx.optimizers as optim  # noqa: E402
import numpy as np  # noqa: E402

import t6  # noqa: E402
from t6 import ARENA, L, R_D, W  # noqa: E402

EPS_V = 0.05
ARMS = ("A", "B", "C", "D", "Baug")
RNG_IDX = {"A": 0, "B": 1, "C": 2, "D": 4, "Baug": 5}      # A、B、C 与 T6 相同
FRAME = {"A": "A", "B": "B", "C": "C", "D": "C", "Baug": "B"}
T6_RESULTS = Path(__file__).resolve().parent / "t6" / "results.json"


def loc(x, e, ep):
    return mx.concatenate([(x * e).sum(-1, keepdims=True), (x * ep).sum(-1, keepdims=True)], -1)


class ODyn(nn.Module):
    """L-int 结构，但每个盘在自己的速度坐标系里算（物体系规范化）。"""

    def __init__(self):
        super().__init__()
        self.msg1 = nn.Linear(6, L.MSG)
        self.msg2 = nn.Linear(L.MSG, L.MSG)
        self.contact = nn.Linear(L.MSG, 1)
        self.up1 = nn.Linear(2 + 12 + 4 * W.N_PILLARS + L.MSG, L.HID)
        self.up2 = nn.Linear(L.HID, L.HID)
        self.out = nn.Linear(L.HID, 4)

    def __call__(self, p, v, wq, wn, pc, pr):
        B, n = p.shape[0], p.shape[1]
        e = v / mx.sqrt((v ** 2).sum(-1, keepdims=True) + EPS_V ** 2)          # [B,n,2]
        ep = mx.concatenate([-e[..., 1:2], e[..., 0:1]], -1)
        speed = (v * e).sum(-1, keepdims=True)
        enorm = mx.sqrt((e ** 2).sum(-1, keepdims=True))
        e3, ep3 = e[:, :, None], ep[:, :, None]
        gap = ((p[:, :, None, :] - wq[:, None]) * wn[:, None]).sum(-1) - R_D    # [B,n,4]
        nloc = loc(mx.broadcast_to(wn[:, None], (B, n, 4, 2)), e3, ep3)
        walls = mx.concatenate([gap[..., None] / ARENA, nloc], -1).reshape(B, n, 12)
        rel = pc[:, None] - p[:, :, None]                                       # [B,n,3,2]
        dist = mx.sqrt((rel ** 2).sum(-1, keepdims=True) + 1e-12)
        rb = mx.broadcast_to(pr[:, None], dist.shape)
        pil = mx.concatenate([loc(rel, e3, ep3) / ARENA, (dist - rb - R_D) / ARENA, rb / ARENA], -1)
        pil = pil.reshape(B, n, 4 * W.N_PILLARS)
        dp, dv, dd, mask = L.pair_geometry(p, v)                                # dp[b,i,j] = p_j - p_i
        x = mx.concatenate([loc(dp, e3, ep3), loc(dv, e3, ep3), dd, dd - 2 * R_D], -1)
        m = nn.relu(self.msg2(nn.relu(self.msg1(x))))
        logits = self.contact(m)[..., 0]
        z = nn.relu(self.up2(nn.relu(self.up1(mx.concatenate([speed, enorm, walls, pil, (m * mask).sum(2)], -1)))))
        o = self.out(z)
        dpos = o[..., 0:1] * e + o[..., 1:2] * ep
        dvel = o[..., 2:3] * e + o[..., 3:4] * ep
        return p + v * L.DT + dpos * L.P_SCALE, v + dvel, logits


def train(model_cls, pool, steps, batch, seed):
    mx.random.seed(seed)
    model = model_cls()
    mx.eval(model.parameters())
    opt = optim.Adam(learning_rate=1e-3)
    vg = nn.value_and_grad(model, t6.loss_fn)
    rng = np.random.default_rng(seed)
    log = []
    for t, (n, idx) in enumerate(L.batches(pool, steps, batch, rng, coll_share=L.COLL_SHARE, near_share=L.NEAR_SHARE), 1):
        b = {k: mx.array(v[idx]) for k, v in pool.by_n[n].items()}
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


POINT_KEYS = ("p", "wq", "pc") + tuple(f"p{k}" for k in L.ROLLOUT)
VEC_KEYS = ("v", "wn") + tuple(f"v{k}" for k in L.ROLLOUT)


def augment(pool: L.Pool, rng) -> L.Pool:
    """每个样本再套一个随机刚体变换：朝向均匀，平移在 ±10 内均匀。"""
    by_n = {}
    for n, d in pool.by_n.items():
        S = len(d["p"])
        Q = t6.pose(rng.uniform(-10, 10, S), rng.uniform(-10, 10, S), rng.uniform(-np.pi, np.pi, S))
        e = dict(d)
        for k in POINT_KEYS:
            e[k] = t6.apts(Q, d[k].astype(np.float64)).astype(np.float32)
        for k in VEC_KEYS:
            e[k] = t6.avec(Q, d[k].astype(np.float64)).astype(np.float32)
        by_n[n] = e
    return L.Pool(by_n)


def frame_errors(model, arrs, lam, frame):
    P0, V0, PK, pil, g, s, z, groups = arrs
    inp, D = t6.to_frame(frame, g, s, z * lam, P0, V0, pil)
    pred = t6.rollout_model(model, inp)
    truth = np.stack([t6.apts(D, PK[:, k]) for k in range(t6.K)], 1)
    return np.linalg.norm(pred - truth, axis=-1)


def invariance_check(model, arrs) -> float:
    """同一个 D 模型，分别喂 A、B、C 三个坐标系的输入，逐盘误差应一致。"""
    errs = [frame_errors(model, arrs, 1.0, f) for f in ("A", "B", "C")]
    return float(max(np.abs(errs[0] - errs[1]).max(), np.abs(errs[0] - errs[2]).max()))


def evaluate(model, arm, arrs):
    res = {}
    for lam in t6.LADDER:
        res[str(lam)] = t6.summarize(frame_errors(model, arrs, lam, FRAME[arm]), arrs[7])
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
    fh = open(t6.LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("m0-worker.lock 忙，退出", flush=True)
        return 75
    out = args.out if args.out.is_absolute() else t6.ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    logf = open(out / "log.txt", "w")

    def log(msg):
        print(msg, flush=True)
        logf.write(msg + "\n")
        logf.flush()

    ref = json.loads(T6_RESULTS.read_text()) if T6_RESULTS.exists() else None
    t0 = time.time()
    train_eps = [W.generate_episode("dirchk-t6-train", i, 6) for i in range(args.n_train)]
    eval_eps = [W.generate_episode("dirchk-t6-eval", i, 6) for i in range(args.n_eval)]
    wins = t6.eval_windows(eval_eps)
    arrs = t6.eval_arrays(eval_eps, wins)
    mx.random.seed(0)
    inv0 = invariance_check(ODyn(), arrs)
    log(f"[data] {len(wins)} 个评测窗口；未训练 D 的坐标系一致性最大差 {inv0:.2e}；{time.time() - t0:.0f}s")
    rows = []
    for seed in (int(x) for x in args.seeds.split(",")):
        ts = time.time()
        room = t6.make_pool(train_eps, args.samples, np.random.default_rng(seed))
        log(f"[s{seed}] 样本池 {sum(len(d['p']) for d in room.values())}，{time.time() - ts:.0f}s")
        row = {"seed": seed}
        for arm in args.arms.split(","):
            ts = time.time()
            rng = np.random.default_rng([seed, RNG_IDX[arm], 6])
            pool = t6.arm_pool(room, FRAME[arm], rng)
            if arm == "Baug":
                pool = augment(pool, rng)
            model, tlog = train(ODyn if arm == "D" else t6.GDyn, pool, args.steps, args.batch, seed)
            ev = evaluate(model, arm, arrs)
            row[arm] = {"eval": ev, "train_log": tlog, "train_sec": round(time.time() - ts, 1)}
            extra = ""
            if arm == "D":
                row[arm]["invariance_max_diff"] = invariance_check(model, arrs)
                extra = f" inv={row[arm]['invariance_max_diff']:.1e}"
            if ref is not None and arm in ("A", "B", "C"):
                old = next((r for r in ref["runs"] if r["seed"] == seed), None)
                if old is not None:
                    a, b = ev["0.0"][10]["all"], old[arm]["eval"]["0.0"]["10"]["all"]
                    row[arm]["repro_rel_diff"] = abs(a - b) / b
                    extra = f" repro={row[arm]['repro_rel_diff']:.2e}"
            log(f"[s{seed} {arm}] k10 all: " + " ".join(f"{lam}:{ev[lam][10]['all']:.4f}" for lam in ev) +
                f" | geo/disk/free@0 {ev['0.0'][10]['geo']:.4f}/{ev['0.0'][10]['disk']:.4f}/{ev['0.0'][10]['free']:.4f}"
                f"  loss={tlog[-1][1]:.4f}{extra} ({row[arm]['train_sec']}s)")
        rows.append(row)
        (out / "results.json").write_text(json.dumps(
            {"sigma": {"xy": t6.SIG_XY, "theta_deg": 3.0}, "eps_v": EPS_V, "ladder": t6.LADDER, "n_windows": len(wins),
             "invariance_untrained": inv0, "runs": rows, "args": vars(args) | {"out": str(args.out)}},
            ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
