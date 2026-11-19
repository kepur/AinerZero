"""T1b（方向验证板，探索，不算证据）：地图这条路对手写几何依赖多少。

地图组里写死的几何：
  G1 动作语义（左/右转让朝向 -1/+1）；G2 前进位移 W.DELTA[h]；G3 视野投影 W.ego_offsets(r, h)。
保留的结构先验：格子世界；视野是俯视格子图、朝向 0 时图像行列即世界行列；运动是刚体（置换 / 平移）；有指南针。
从训练游走自监督估参数（只用视野、指南针读数和动作，不用位姿真值）：
  G1：每个动作前后指南针读数变化的众数；
  G3：原地转向时同一格前后类型必然一致 → 每个视野格的最佳对应格 → 转向置换 → 从朝向 0 递推各朝向投影；
  G2：前进且画面有变化时最一致的画面平移 → 用学到的投影换算到各朝向。
估出来的几何只装进智能体（mapagent 的 W 换成代理），环境渲染与动力学不变。
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T1b 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T1/t1b.py --out reports/V9-DIRECTION-CHECK/T1/t1b
"""
from __future__ import annotations

import argparse
import collections
import fcntl
import json
from pathlib import Path
import random
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from ainerzero.v9.mini import data as D  # noqa: E402
from ainerzero.v9.mini import evaluate as E  # noqa: E402
from ainerzero.v9.mini import mapagent as MA  # noqa: E402
from ainerzero.v9.mini import residual as R  # noqa: E402
from ainerzero.v9.mini import world as W  # noqa: E402
from ainerzero.v9.mini.run import PRESETS, WORLDS  # noqa: E402

LOCK = ROOT / "artifacts" / "locks" / "m0-worker.lock"
TRUE_TURN = {W.FORWARD: 0, W.LEFT: -1, W.RIGHT: 1}


# ------------------------------------------------------------------ 数据：训练游走的转移（不留位姿）
def transitions(cfg: W.Config, n_layouts: int, tpl: int, horizon: int, seed0: int) -> list:
    out = []
    for i in range(n_layouts):
        layout = W.make_layout(seed0 + i, cfg)
        rng = random.Random(seed0 * 7 + i)   # 与 data.generate 相同的游走
        for _ in range(tpl):
            poses, acts = W.walk(layout, W.random_pose(layout, rng), horizon, rng)
            views = [W.ego_view(layout, p).reshape(-1) for p in poses]
            heads = [p[2] for p in poses]          # 指南针读数（观察的一部分）
            for t, a in enumerate(acts):
                out.append((views[t], heads[t], a, views[t + 1], heads[t + 1]))
    return out


# ------------------------------------------------------------------ 自监督估几何
def learn_geometry(trans: list, r: int) -> dict:
    V = 2 * r + 1
    n = V * V
    # G1：动作 -> 朝向变化
    cnt = collections.defaultdict(collections.Counter)
    for v0, h0, a, v1, h1 in trans:
        cnt[a][(h1 - h0) % 4] += 1
    turn = {}
    for a in range(W.N_ACTIONS):
        if cnt[a]:
            d = cnt[a].most_common(1)[0][0]
            turn[a] = {0: 0, 1: 1, 3: -1, 2: 2}[d]
        else:
            turn[a] = 0
    # G3：右转置换（左转的样本反过来用）
    agree = np.zeros((n, n))
    vis = np.zeros((n, n))
    for v0, h0, a, v1, h1 in trans:
        t = turn[a]
        if t not in (1, -1):
            continue
        src, dst = (v0, v1) if t == 1 else (v1, v0)      # 统一成「朝向 h -> h+1」
        m0 = src != W.OOB
        m1 = dst != W.OOB
        both = m0[:, None] & m1[None, :]
        agree += both & (src[:, None] == dst[None, :])
        vis += both
    with np.errstate(invalid="ignore", divide="ignore"):
        rate = np.where(vis > 0, agree / np.maximum(vis, 1), -1.0)
    perm = rate.argmax(axis=1)                            # 朝向 h 的第 i 格 -> 朝向 h+1 的第 perm[i] 格
    off = {0: {}}
    for row in range(V):
        for col in range(V):
            off[0][row * V + col] = (col - r, row - r)    # 结构先验：朝向 0 时图像行列即世界行列
    for h in range(1, 4):
        off[h] = {}
        for i in range(n):
            if i in off[h - 1]:
                off[h].setdefault(int(perm[i]), off[h - 1][i])
    # G2：前进时的画面平移
    shifts = collections.Counter()
    for v0, h0, a, v1, h1 in trans:
        if turn[a] != 0 or np.array_equal(v0, v1):
            continue
        a0, a1 = v0.reshape(V, V), v1.reshape(V, V)
        best, best_s = None, -1.0
        for dr in range(-2, 3):
            for dc in range(-2, 3):
                if (dr, dc) == (0, 0):
                    continue
                r0 = slice(max(0, -dr), V - max(0, dr))
                c0 = slice(max(0, -dc), V - max(0, dc))
                r1 = slice(max(0, dr), V - max(0, -dr))
                c1 = slice(max(0, dc), V - max(0, -dc))
                x0, x1 = a0[r0, c0], a1[r1, c1]
                ok = (x0 != W.OOB) & (x1 != W.OOB)
                if ok.sum() == 0:
                    continue
                s = float((x0[ok] == x1[ok]).mean())
                if s > best_s:
                    best, best_s = (dr, dc), s
        if best is not None:
            shifts[best] += 1
    dr, dc = shifts.most_common(1)[0][0] if shifts else (1, 0)
    ahead = (r - dr) * V + (r - dc)                       # 前进后站到的那一格（t 时刻视野里的位置）
    delta = tuple(off[h].get(ahead, (0, 0)) for h in range(4))
    offsets = {h: [(i // V, i % V, *off[h][i]) for i in range(n) if i in off[h]] for h in range(4)}
    return {"turn": turn, "offsets": offsets, "delta": delta, "shift": (dr, dc), "n_trans": len(trans),
            "perm_coverage": [len(off[h]) for h in range(4)]}


def compare_truth(g: dict, r: int) -> dict:
    true_off = {h: sorted(W.ego_offsets(r, h)) for h in range(4)}
    return {"turn_ok": all(g["turn"][a] == TRUE_TURN[a] for a in range(W.N_ACTIONS)),
            "offsets_ok": all(sorted(g["offsets"][h]) == true_off[h] for h in range(4)),
            "offsets_frac": float(np.mean([len(set(g["offsets"][h]) & set(true_off[h])) / len(true_off[h])
                                           for h in range(4)])),
            "delta_ok": tuple(g["delta"]) == tuple(W.DELTA)}


# ------------------------------------------------------------------ 只给智能体换几何
class GeomProxy:
    def __init__(self, offsets=None, delta=None):
        self._off, self._delta = offsets, delta

    def ego_offsets(self, r, h):
        return self._off[h] if self._off is not None else W.ego_offsets(r, h)

    @property
    def DELTA(self):
        return self._delta if self._delta is not None else W.DELTA

    def __getattr__(self, k):
        return getattr(W, k)


class LearnedTurnMapAgent(MA.MapAgent):
    def __init__(self, *a, turn=None, **kw):
        super().__init__(*a, **kw)
        self.turn = turn

    def _next(self, fr, p, a, planning, use_memory):
        if self.turn is None:
            return super()._next(fr, p, a, planning, use_memory)
        t = self.turn[a]
        if t != 0:
            return (p[0], p[1], (p[2] + t) % 4)
        return super()._next(fr, p, W.FORWARD, planning, use_memory)


def evaluate(cfg, tasks, fms, geom: dict | None, part: str, seed: int) -> dict:
    """part：'true'、'G3'（只换投影）、'G12'（只换动作语义与前进位移）、'all'。"""
    offsets = geom["offsets"] if geom is not None and part in ("G3", "all") else None
    delta = geom["delta"] if geom is not None and part in ("G12", "all") else None
    turn = geom["turn"] if geom is not None and part in ("G12", "all") else None
    old = MA.W
    MA.W = GeomProxy(offsets, delta)
    try:
        res = {}
        for arm, fm in (("map_analytic", fms["analytic"]), ("map_hybrid", fms["gated"])):
            per = {"short": [], "long": []}
            for ti, task in enumerate(tasks):
                layout = W.make_layout(task["layout_seed"], cfg)
                ag = LearnedTurnMapAgent(cfg, fm, memory=(arm == "map_hybrid"), seed=seed * 100003 + ti, turn=turn)
                r = E.run_episode(layout, task, ag, 2 * task["d_star"] + 20)
                per[task["kind"]].append(r["success"])
            res[arm] = {k: float(np.mean(v)) for k, v in per.items()}
        return res
    finally:
        MA.W = old


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--worlds", default="m1,m2")
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--sizes", default="30,300,all")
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

    def log(msg):
        print(msg, flush=True)
        logf.write(msg + "\n")
        logf.flush()

    for world in args.worlds.split(","):
        cfg = W.Config(**WORLDS[world])
        r = cfg.view_radius
        for seed in (int(s) for s in args.seeds.split(",")):
            t0 = time.time()
            seed0 = D.TRAIN_SEED0 + 1000 * seed
            trans = transitions(cfg, preset["layouts"], preset["tpl"], preset["horizon"], seed0)
            rx, ry = R.collect(cfg, preset["layouts"], preset["tpl"], preset["horizon"], seed0, seed=seed)
            fms = {"analytic": R.fit("analytic", rx, ry), "gated": R.fit("gated", rx, ry, seed=seed)}
            tasks = E.make_tasks(cfg, preset["eval_layouts"], preset["prefix"], preset["n_short"], preset["n_long"],
                                 eval_seed0=D.EVAL_SEED0)
            base = evaluate(cfg, tasks, fms, None, "true", seed)
            row = {"world": world, "seed": seed, "n_trans_total": len(trans), "true_geometry": base, "learned": {}}
            log(f"[{world} s{seed}] true: " + json.dumps(base))
            rs = random.Random(seed)
            for size in args.sizes.split(","):
                sub = trans if size == "all" else rs.sample(trans, int(size))
                g = learn_geometry(sub, r)
                cmp = compare_truth(g, r)
                entry = {"compare": cmp, "shift": g["shift"], "perm_coverage": g["perm_coverage"], "parts": {}}
                for part in ("G3", "G12", "all"):
                    same = (part == "G3" and cmp["offsets_ok"]) or \
                           (part == "G12" and cmp["turn_ok"] and cmp["delta_ok"]) or \
                           (part == "all" and cmp["offsets_ok"] and cmp["turn_ok"] and cmp["delta_ok"])
                    entry["parts"][part] = {"identical_to_true": same,
                                            "success": base if same else evaluate(cfg, tasks, fms, g, part, seed)}
                row["learned"][size] = entry
                log(f"   size={size:>4s} {cmp} shift={g['shift']} | " +
                    " ".join(f"{p}:{'=true' if e['identical_to_true'] else json.dumps(e['success'])}"
                             for p, e in entry["parts"].items()))
            row["sec"] = round(time.time() - t0, 1)
            rows.append(row)
            (out / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1, default=str))
    log("[done]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
