"""T2（方向验证板，探索，不算证据）：地图路线上，两层规划是否在有限规划算力下更好或更省。

都用 map_hybrid（门控残差前进模型 + 事件记忆），只换「从当前位姿到目标格集合，下一步怎么走」的规划器：
- bfs      ：原实现，不限预算的位姿图 BFS（参照）；
- flat     ：位姿图 A*（启发式：到目标格集合的曼哈顿距离），每次决策最多展开 B 个节点；
             预算用完就朝已展开节点里启发值最小的走一步（实时搜索），反复到访的位姿加罚；
- hier_corr：上层块路径围出走廊（路径块及四邻），下层 A* 直接朝最终目标、只在走廊里搜（11-19 看过种子 0 的试跑后加，
             因为 hier 在不限预算时绕路：0.833 对 flat 1.000）；
- hier     ：上层 = 从智能体自己的地图切出的 3×3 格块（墙以外含未知都算可走，相邻块有相邻可走格即相通），
             块图 BFS 到目标块；下层用同样的有预算 A* 走向路上第二块里的任一格（或直接走向目标格）。
             上层展开的块数也计入预算。
预算档 B：20、50、100、200、500、不限。判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T2 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T2/t2.py --out reports/V9-DIRECTION-CHECK/T2/t2
"""
from __future__ import annotations

import argparse
import collections
import fcntl
import heapq
import json
import math
from pathlib import Path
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
BLOCK = 3
VISIT_PENALTY = 2.0


class PlannerAgent(MA.MapAgent):
    def __init__(self, *a, planner: str = "bfs", budget: float = math.inf, **kw):
        super().__init__(*a, **kw)
        self.planner, self.budget = planner, budget
        self.exp_total = 0
        self.decisions = 0
        self.visits = collections.Counter()

    def reset(self, ep) -> None:
        super().reset(ep)
        self.exp_total = self.decisions = 0
        self.visits = collections.Counter()

    # ---------------------------------------------------------------- 共用：有预算的 A*
    def _heur(self, targets_arr: np.ndarray):
        tx, ty = targets_arr[:, 0], targets_arr[:, 1]

        def h(p):
            return float(np.min(np.abs(tx - p[0]) + np.abs(ty - p[1])))

        return h

    def _astar(self, fr, targets: set, use_memory: bool, budget: float, allowed=None) -> tuple[int | None, int]:
        start = fr.pose
        if not targets:
            return None, 0
        h = self._heur(np.array(list(targets)))
        g = {start: 0}
        prev = {start: None}
        openl = [(h(start), 0, start)]
        exp = 0
        best, best_key = None, math.inf
        goal = None
        while openl and exp < budget:
            f, gs, p = heapq.heappop(openl)
            if gs > g[p]:
                continue
            if (p[0], p[1]) in targets and p != start:
                goal = p
                break
            exp += 1
            for a in range(W.N_ACTIONS):
                q = self._next(fr, p, a, planning=True, use_memory=use_memory)
                if q == p:
                    continue
                if allowed is not None and (q[0] // BLOCK, q[1] // BLOCK) not in allowed:
                    continue
                ng = gs + 1
                if ng < g.get(q, math.inf):
                    g[q] = ng
                    prev[q] = (p, a)
                    heapq.heappush(openl, (ng + h(q), ng, q))
                    key = h(q) + VISIT_PENALTY * self.visits[q]
                    if key < best_key:
                        best, best_key = q, key
        tgt = goal if goal is not None else best
        if tgt is None or tgt == start:
            return None, exp
        while prev[tgt][0] != start:
            tgt = prev[tgt][0]
        return prev[tgt][1], exp

    # ---------------------------------------------------------------- 上层：自己地图上的块图
    def _block_path(self, fr, targets: set) -> tuple[list | None, int]:
        n = fr.n
        nb = (n + BLOCK - 1) // BLOCK
        passable = fr.map != W.WALL                                  # 未知也算可走（与解析先验一致）
        # 块是否有可走格
        node = np.zeros((nb, nb), bool)
        ys, xs = np.nonzero(passable)
        node[ys // BLOCK, xs // BLOCK] = True
        # 相邻块是否相通：跨边界的相邻可走格
        right = passable[:, :-1] & passable[:, 1:]
        down = passable[:-1, :] & passable[1:, :]
        conn = collections.defaultdict(set)
        yy, xx = np.nonzero(right)
        for y, x in zip(yy.tolist(), xx.tolist()):
            b1, b2 = (x // BLOCK, y // BLOCK), ((x + 1) // BLOCK, y // BLOCK)
            if b1 != b2:
                conn[b1].add(b2)
                conn[b2].add(b1)
        yy, xx = np.nonzero(down)
        for y, x in zip(yy.tolist(), xx.tolist()):
            b1, b2 = (x // BLOCK, y // BLOCK), (x // BLOCK, (y + 1) // BLOCK)
            if b1 != b2:
                conn[b1].add(b2)
                conn[b2].add(b1)
        start = (fr.pose[0] // BLOCK, fr.pose[1] // BLOCK)
        tb = {(t[0] // BLOCK, t[1] // BLOCK) for t in targets}
        prev = {start: None}
        q = collections.deque([start])
        exp = 0
        end = None
        while q:
            b = q.popleft()
            exp += 1
            if b in tb:
                end = b
                break
            for c in conn[b]:
                if c not in prev:
                    prev[c] = b
                    q.append(c)
        if end is None:
            return None, exp
        path = [end]
        while prev[path[-1]] is not None:
            path.append(prev[path[-1]])
        return path[::-1], exp

    def _hier(self, fr, targets: set, use_memory: bool, budget: float) -> tuple[int | None, int]:
        path, exp_hi = self._block_path(fr, targets)
        left = budget - exp_hi
        if path is None or len(path) <= 2:
            a, e = self._astar(fr, targets, use_memory, max(left, 1))
            return a, exp_hi + e
        sub = path[2]
        sub_cells = {(x, y) for x in range(sub[0] * BLOCK, sub[0] * BLOCK + BLOCK)
                     for y in range(sub[1] * BLOCK, sub[1] * BLOCK + BLOCK)
                     if 0 <= x < fr.n and 0 <= y < fr.n and fr.map[y, x] != W.WALL}
        near_targets = {t for t in targets if (t[0] // BLOCK, t[1] // BLOCK) in path[:3]}
        a, e = self._astar(fr, sub_cells | near_targets, use_memory, max(left, 1))
        return a, exp_hi + e

    def _hier_corridor(self, fr, targets: set, use_memory: bool, budget: float) -> tuple[int | None, int]:
        """上层块路径围出走廊（路径上的块及其四邻），下层 A* 直接朝最终目标、只在走廊里搜；走廊里找不到再放开。"""
        path, exp_hi = self._block_path(fr, targets)
        left = max(budget - exp_hi, 1)
        if path is None:
            a, e = self._astar(fr, targets, use_memory, left)
            return a, exp_hi + e
        corr = set()
        for b in path:
            for d in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
                corr.add((b[0] + d[0], b[1] + d[1]))
        tgt = {t for t in targets if (t[0] // BLOCK, t[1] // BLOCK) in corr}
        a, e = self._astar(fr, tgt or targets, use_memory, left, allowed=corr)
        if a is None and left - e > 1:
            a2, e2 = self._astar(fr, targets, use_memory, left - e)
            return a2, exp_hi + e + e2
        return a, exp_hi + e

    # ---------------------------------------------------------------- 替换原 BFS
    def _bfs_first_action(self, fr, targets, use_memory: bool):
        self.decisions += 1
        if self.planner == "bfs":
            return super()._bfs_first_action(fr, targets, use_memory)
        fn = {"flat": self._astar, "hier": self._hier, "hier_corr": self._hier_corridor}[self.planner]
        a, exp = fn(fr, set(targets), use_memory, self.budget)
        self.exp_total += exp
        return a

    def act(self, obs, view, head):
        self.visits[self.main.pose] += 1
        return super().act(obs, view, head)


def run(cfg, tasks, fm, planner: str, budget: float, seed: int) -> dict:
    per = {"short": [], "long": []}
    exps, decs = 0, 0
    for ti, task in enumerate(tasks):
        layout = W.make_layout(task["layout_seed"], cfg)
        ag = PlannerAgent(cfg, fm, memory=True, seed=seed * 100003 + ti, planner=planner, budget=budget)
        r = E.run_episode(layout, task, ag, 2 * task["d_star"] + 20)
        per[task["kind"]].append(r["success"])
        exps += ag.exp_total
        decs += ag.decisions
    return {"short": float(np.mean(per["short"])), "long": float(np.mean(per["long"])),
            "exp_per_decision": exps / max(decs, 1)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--worlds", default="m1,m2")
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--budgets", default="20,50,100,200,500,inf")
    ap.add_argument("--preset", default="quick")
    ap.add_argument("--eval-layouts", type=int, help="留出图张数（覆盖预设）")
    args = ap.parse_args()
    fh = open(LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("m0-worker.lock 忙，退出", flush=True)
        return 75
    out = args.out if args.out.is_absolute() else ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    preset = dict(PRESETS[args.preset])
    if args.eval_layouts:
        preset["eval_layouts"] = args.eval_layouts
    budgets = [math.inf if b == "inf" else float(b) for b in args.budgets.split(",")]
    rows = []
    logf = open(out / "log.txt", "w")

    def log(msg):
        print(msg, flush=True)
        logf.write(msg + "\n")
        logf.flush()

    for world in args.worlds.split(","):
        cfg = W.Config(**WORLDS[world])
        for seed in (int(s) for s in args.seeds.split(",")):
            t0 = time.time()
            seed0 = D.TRAIN_SEED0 + 1000 * seed
            rx, ry = R.collect(cfg, preset["layouts"], preset["tpl"], preset["horizon"], seed0, seed=seed)
            fm = R.fit("gated", rx, ry, seed=seed)
            tasks = E.make_tasks(cfg, preset["eval_layouts"], preset["prefix"], preset["n_short"], preset["n_long"],
                                 eval_seed0=D.EVAL_SEED0)
            row = {"world": world, "seed": seed, "bfs": run(cfg, tasks, fm, "bfs", math.inf, seed), "by_budget": {}}
            log(f"[{world} s{seed}] bfs {row['bfs']}")
            for b in budgets:
                key = "inf" if math.isinf(b) else str(int(b))
                row["by_budget"][key] = {p: run(cfg, tasks, fm, p, b, seed) for p in ("flat", "hier", "hier_corr")}
                log(f"   B={key:>4s} " + " | ".join(
                    f"{p} long={v['long']:.3f} short={v['short']:.3f} exp={v['exp_per_decision']:.1f}"
                    for p, v in row["by_budget"][key].items()))
            row["sec"] = round(time.time() - t0, 1)
            rows.append(row)
            (out / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    log("[done]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
