"""T6c（方向验证板，探索，不算证据）：物体系在门控混合用法下的剩余差距。

沿用 t6.py、t6b.py 的数据、种子与训练（A、C、D 三臂，应与 T6b 逐位相同）。评测：
  free   自由推演（复现 T6b）
  gated  门关时用 S4 的手写墙柱规则（地图坐标系），门开时用各臂学到的模型；门是 S4 的几何接触门
位姿误差 0 与登记量级两档。判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T6c 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T6/t6c.py --out reports/V9-DIRECTION-CHECK/T6/t6c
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
import numpy as np  # noqa: E402

import t6  # noqa: E402
import t6b  # noqa: E402
from t6 import W  # noqa: E402
from ainerzero.v9.experiments.s4 import gated as G  # noqa: E402
from ainerzero.v9.experiments.s4 import models as Mo  # noqa: E402

ARMS = ("A", "C", "D")
LAMS = (0.0, 1.0)


def learned_step(model, arm, P, V, pil, g, s, eps):
    """P, V 是地图（房间）坐标系里的错位圆盘状态 [M,n,2]；返回学到的模型的一步预测（地图坐标系）。"""
    M = len(P)
    if arm == "C":
        _, F = t6.frames("C", g, s, eps)                 # F = 地图 → 智能体系
        Fi = t6.inv(F)
    else:
        F = Fi = t6.ident(M)
    inp = {"p": t6.apts(F, P), "v": t6.avec(F, V),
           "wq": t6.apts(F, np.broadcast_to(t6.WALL_Q, (M, 4, 2))), "wn": t6.avec(F, np.broadcast_to(t6.WALL_N, (M, 4, 2))),
           "pc": t6.apts(F, pil[:, :, :2]), "pr": pil[:, :, 2:3]}
    x = [mx.array(inp[k].astype(np.float32)) for k in ("p", "v", "wq", "wn", "pc", "pr")]
    p2, v2, _ = model(*x)
    mx.eval(p2, v2)
    return t6.apts(Fi, np.array(p2, np.float64)), t6.avec(Fi, np.array(v2, np.float64))


def eval_gated(model, arm, arrs, wins, eval_eps):
    P0, V0, PK, pil, g, s, z, groups = arrs
    by_ep = {}
    for i, w in enumerate(wins):
        by_ep.setdefault(w["ep"], []).append(i)
    res, gate_frac = {}, {}
    for lam in LAMS:
        eps = z * lam
        D, _ = t6.frames("A", g, s, eps)
        P, V = t6.apts(D, P0), t6.avec(D, V0)
        truth = np.stack([t6.apts(D, PK[:, k]) for k in range(t6.K)], 1)
        pred = np.zeros_like(truth)
        opened = total = 0
        for k in range(t6.K):
            Pl, Vl = learned_step(model, arm, P, V, pil, g, s, eps)
            Pn, Vn = np.empty_like(P), np.empty_like(V)
            for ei, idx in by_ep.items():
                pb, vb = Mo.bounce(P[idx], V[idx], tuple(map(tuple, eval_eps[ei].pillars)))
                Pn[idx], Vn[idx] = pb, vb
            gate = G.geo_gate(P, V)
            opened += int(gate.sum()); total += int(gate.size)
            P = np.where(gate[..., None], Pl, Pn)
            V = np.where(gate[..., None], Vl, Vn)
            pred[:, k] = P
        res[str(lam)] = t6.summarize(np.linalg.norm(pred - truth, axis=-1), groups)
        gate_frac[str(lam)] = opened / total
    return res, gate_frac


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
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

    ref_path = Path(__file__).resolve().parent / "t6b" / "results.json"
    ref = json.loads(ref_path.read_text()) if ref_path.exists() else None
    t0 = time.time()
    train_eps = [W.generate_episode("dirchk-t6-train", i, 6) for i in range(args.n_train)]
    eval_eps = [W.generate_episode("dirchk-t6-eval", i, 6) for i in range(args.n_eval)]
    wins = t6.eval_windows(eval_eps)
    arrs = t6.eval_arrays(eval_eps, wins)
    log(f"[data] {len(wins)} 个评测窗口；{time.time() - t0:.0f}s")
    rows = []
    for seed in (int(x) for x in args.seeds.split(",")):
        room = t6.make_pool(train_eps, args.samples, np.random.default_rng(seed))
        row = {"seed": seed}
        for arm in ARMS:
            ts = time.time()
            rng = np.random.default_rng([seed, t6b.RNG_IDX[arm], 6])
            pool = t6.arm_pool(room, t6b.FRAME[arm], rng)
            model, tlog = t6b.train(t6b.ODyn if arm == "D" else t6.GDyn, pool, args.steps, args.batch, seed)
            free = t6b.evaluate(model, arm, arrs)
            gated, gfrac = eval_gated(model, arm, arrs, wins, eval_eps)
            row[arm] = {"free": free, "gated": gated, "gate_open_frac": gfrac, "train_sec": round(time.time() - ts, 1)}
            if ref is not None:
                old = next((r for r in ref["runs"] if r["seed"] == seed), None)
                if old is not None and arm in old:
                    a, b = free["0.0"][10]["all"], old[arm]["eval"]["0.0"]["10"]["all"]
                    row[arm]["repro_rel_diff"] = abs(a - b) / b
            log(f"[s{seed} {arm}] free k10 {free['0.0'][10]['all']:.4f} | gated k10 λ0 {gated['0.0'][10]['all']:.4f} "
                f"(geo {gated['0.0'][10]['geo']:.4f} disk {gated['0.0'][10]['disk']:.4f} free {gated['0.0'][10]['free']:.4f}) "
                f"λ1 {gated['1.0'][10]['all']:.4f} | 开门 {gfrac['0.0']:.3f} | repro {row[arm].get('repro_rel_diff', -1):.1e} "
                f"({row[arm]['train_sec']}s)")
        rows.append(row)
        (out / "results.json").write_text(json.dumps({"runs": rows, "args": vars(args) | {"out": str(args.out)}},
                                                     ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
