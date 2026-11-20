"""T2b（方向验证板，探索，不算证据）：修分层（方向 5）——HPA* 式分层，上层路线摊销、块内代价缓存。

都用 map_hybrid（门控残差前进模型 + 事件记忆），只换「目标已定位后，下一步怎么走」的规划器；
目标还没定位时，两臂都用同样的单层有预算 A* 朝未知边界探索（复用 t2.PlannerAgent 的 flat）。
  flat  单层有预算 A*（T2 的实现）
  hpa   智能体自己的地图按 6×6 切块；块交界处每段连续可走格取中点作入口；块内入口间距离用块内 BFS 算好、
        按块的内容缓存（块内格子变了才重算）；入口图上 Dijkstra 求上层路线，只在目标变化、路线经过的块变化、
        或智能体离开路线时重算；下层用同样的有预算 A* 走向路线上的下一个入口（最后一段直接走向目标）。
        上层与缓存的开销（BFS / Dijkstra 弹出的节点）照实计数。
预算档：每步下层展开 20、50、100、200、不限。判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T2b 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T2/t2b.py --out reports/V9-DIRECTION-CHECK/T2/t2b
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

sys.path.insert(0, str(Path(__file__).resolve().parent))

import t2  # noqa: E402
from t2 import D, E, R, W, PRESETS, WORLDS, ROOT  # noqa: E402

LOCK = ROOT / "artifacts" / "locks" / "m0-worker.lock"
CL = 6
BIG = dict(rooms=10)        # 61×61，规律同 m1


class HPAAgent(t2.PlannerAgent):
    def reset(self, ep) -> None:
        super().reset(ep)
        self.cache = {}               # 块 -> (内容签名, {入口: {入口: 距离}})
        self.route = None             # 上层路线（格子列表），最后一个是目标
        self.route_key = None
        self.hi_exp = 0
        self.route_builds = 0

    # ---------------------------------------------------------------- 抽象图
    def _passable(self, fr):
        return fr.map != W.WALL                                    # 未知也算可走（与解析先验一致）

    def _entrances(self, pas, lo, hi):
        """块交界处每段连续可走格取中点，只在 [lo, hi) 的格子范围内（已知区域外扩一块）。
        返回 {块: set(入口格)} 与跨块边 [(格a, 格b)]。"""
        n = pas.shape[0]
        ent = collections.defaultdict(set)
        edges = []
        for axis in (0, 1):
            for b in range(CL * (lo[axis] // CL + 1), min(hi[axis], n), CL):     # 交界线：b-1 | b
                seg = []
                o = 1 - axis
                for i in range(lo[o], hi[o] + 1):
                    if axis == 0:   # 竖直交界：x = b-1 与 x = b
                        ok = i < hi[o] and pas[i, b - 1] and pas[i, b]
                        ca, cb = (b - 1, i), (b, i)
                    else:           # 水平交界：y = b-1 与 y = b
                        ok = i < hi[o] and pas[b - 1, i] and pas[b, i]
                        ca, cb = (i, b - 1), (i, b)
                    if ok:
                        seg.append((ca, cb))
                    elif seg:
                        a, c = seg[len(seg) // 2]
                        ent[(a[0] // CL, a[1] // CL)].add(a)
                        ent[(c[0] // CL, c[1] // CL)].add(c)
                        edges.append((a, c))
                        seg = []
        return ent, edges

    def _intra(self, pas, blk, nodes):
        """块内 BFS：入口两两的步数。按块内容与入口集合缓存。"""
        x0, y0 = blk[0] * CL, blk[1] * CL
        sub = pas[y0:y0 + CL, x0:x0 + CL]
        key = (sub.tobytes(), tuple(sorted(nodes)))
        hit = self.cache.get((self._fid, blk))
        if hit is not None and hit[0] == key:
            return hit[1]
        out = {}
        for s in nodes:
            dist = {s: 0}
            q = collections.deque([s])
            while q:
                c = q.popleft()
                self.hi_exp += 1
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    d = (c[0] + dx, c[1] + dy)
                    if (x0 <= d[0] < min(x0 + CL, pas.shape[1]) and y0 <= d[1] < min(y0 + CL, pas.shape[0])
                            and pas[d[1], d[0]] and d not in dist):
                        dist[d] = dist[c] + 1
                        q.append(d)
            out[s] = {t: dist[t] for t in nodes if t in dist and t != s}
        self.cache[(self._fid, blk)] = (key, out)
        return out

    def _route(self, fr, goal):
        self._fid = id(fr)
        pas = self._passable(fr)
        start = (fr.pose[0], fr.pose[1])
        ys, xs = np.nonzero(fr.map != -1)
        xs = np.concatenate([xs, [start[0], goal[0]]]); ys = np.concatenate([ys, [start[1], goal[1]]])
        n = pas.shape[0]
        lo = (max(0, (xs.min() // CL - 1) * CL), max(0, (ys.min() // CL - 1) * CL))
        hi = (min(n, (xs.max() // CL + 2) * CL), min(n, (ys.max() // CL + 2) * CL))
        ent, edges = self._entrances(pas, lo, hi)
        sb, gb = (start[0] // CL, start[1] // CL), (goal[0] // CL, goal[1] // CL)
        ent[sb].add(start)
        ent[gb].add(goal)
        adj = collections.defaultdict(dict)
        for blk, nodes in ent.items():
            for a, row in self._intra(pas, blk, nodes).items():
                for b, d in row.items():
                    adj[a][b] = min(adj[a].get(b, math.inf), d)
        for a, c in edges:
            adj[a][c] = min(adj[a].get(c, math.inf), 1)
            adj[c][a] = min(adj[c].get(a, math.inf), 1)
        dist, prev = {start: 0}, {start: None}
        pq = [(0, start)]
        while pq:
            d, u = heapq.heappop(pq)
            self.hi_exp += 1
            if u == goal:
                break
            if d > dist[u]:
                continue
            for v, w in adj[u].items():
                nd = d + w
                if nd < dist.get(v, math.inf):
                    dist[v], prev[v] = nd, u
                    heapq.heappush(pq, (nd, v))
        if goal not in prev:
            return None
        path = [goal]
        while prev[path[-1]] is not None:
            path.append(prev[path[-1]])
        self.route_builds += 1
        return path[::-1][1:]                                       # 去掉起点

    def _route_valid(self, fr, goal):
        if self.route is None or self.route_key != goal or not self.route:
            return False
        blocks = {(c[0] // CL, c[1] // CL) for c in self.route}
        here = (fr.pose[0] // CL, fr.pose[1] // CL)
        if here not in blocks and (self.route[0][0] // CL, self.route[0][1] // CL) != here:
            near = any(abs(here[0] - b[0]) + abs(here[1] - b[1]) <= 1 for b in blocks)
            if not near:
                return False
        pas = self._passable(fr)
        if getattr(self, "_fid", None) != id(fr):
            return False
        for blk in blocks:
            hit = self.cache.get((self._fid, blk))
            x0, y0 = blk[0] * CL, blk[1] * CL
            if hit is None or hit[0][0] != pas[y0:y0 + CL, x0:x0 + CL].tobytes():
                return False
        return True

    def _hpa(self, fr, targets: set, use_memory: bool, budget: float):
        goal = next(iter(targets))
        if not self._route_valid(fr, goal):
            self.route = self._route(fr, goal)
            self.route_key = goal
        if not self.route:
            return self._astar(fr, targets, use_memory, budget)
        here = (fr.pose[0], fr.pose[1])
        while self.route and here == self.route[0]:
            self.route.pop(0)
        # 下一个航点：路线上第一个不在当前块的入口；同块或相邻块里出现目标就直接朝目标
        hb = (here[0] // CL, here[1] // CL)
        wp = None
        for c in self.route:
            cb = (c[0] // CL, c[1] // CL)
            if c == goal or cb != hb:
                wp = c
                break
        if wp is None:
            wp = goal
        tgt = {wp} if wp != goal else targets
        a, e = self._astar(fr, tgt, use_memory, budget)
        return a, e

    def _bfs_first_action(self, fr, targets, use_memory: bool):
        if self.planner != "hpa":
            return super()._bfs_first_action(fr, targets, use_memory)
        self.decisions += 1
        targets = set(targets)
        if len(targets) == 1:                                      # 目标已定位：分层
            before = self.hi_exp
            a, e = self._hpa(fr, targets, use_memory, self.budget)
            self.exp_total += e + (self.hi_exp - before)
            return a
        a, e = self._astar(fr, targets, use_memory, self.budget)   # 探索未知边界：与单层相同
        self.exp_total += e
        return a


def make_tasks_big(cfg, n_layouts, prefix_len, n_long, eval_seed0, d_min=60):
    """同 evaluate.make_tasks，但只取远目标（距离 ≥ d_min），给大图用。"""
    import random
    tasks = []
    for i in range(n_layouts):
        layout = W.make_layout(eval_seed0 + i, cfg)
        rng = random.Random(eval_seed0 + 101 * i)
        uniq = E._unique_views(layout)
        poses, acts = W.walk(layout, W.random_pose(layout, rng), prefix_len, rng)
        start = poses[-1]
        dstart = W.pose_bfs(layout, start)
        cell_d = {}
        for (x, y, _), d in dstart.items():
            cell_d[(x, y)] = min(d, cell_d.get((x, y), 10 ** 6))
        cands = []
        for p in set(poses[:-1]):
            if uniq[(W.ego_view(layout, p).tobytes(), p[2])] != 1:
                continue
            d = cell_d.get((p[0], p[1]))
            if d is not None and d >= d_min:
                cands.append((p, d))
        cands = sorted(cands)
        rng.shuffle(cands)
        for g, d in cands[:n_long]:
            tasks.append({"layout_seed": eval_seed0 + i, "kind": "long", "start": start, "goal": g, "d_star": d,
                          "d_analytic": d, "law_relevant": False, "prefix_poses": poses, "prefix_acts": acts})
    return tasks


def run(cfg, tasks, fm, planner, budget, seed):
    per = {"short": [], "long": []}
    exps = {"short": [], "long": []}
    builds = []
    for ti, task in enumerate(tasks):
        layout = W.make_layout(task["layout_seed"], cfg)
        ag = HPAAgent(cfg, fm, memory=True, seed=seed * 100003 + ti, planner=planner, budget=budget)
        r = E.run_episode(layout, task, ag, 2 * task["d_star"] + 20)
        per[task["kind"]].append(r["success"])
        exps[task["kind"]].append(ag.exp_total)
        builds.append(getattr(ag, "route_builds", 0))
    return {"short": float(np.mean(per["short"])) if per["short"] else None,
            "long": float(np.mean(per["long"])) if per["long"] else None,
            "exp_per_episode_long": float(np.mean(exps["long"])) if exps["long"] else None,
            "route_builds_per_episode": float(np.mean(builds))}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--worlds", default="big,m1,m2")
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--budgets", default="20,50,100,200,inf")
    ap.add_argument("--eval-layouts", type=int, default=12)
    ap.add_argument("--big-layouts", type=int, default=8)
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

    budgets = [math.inf if b == "inf" else float(b) for b in args.budgets.split(",")]
    rows = []
    for world in args.worlds.split(","):
        cfg = W.Config(**(BIG if world == "big" else WORLDS[world]))
        preset = dict(PRESETS["quick"])
        n_eval = args.big_layouts if world == "big" else args.eval_layouts
        for seed in (int(s) for s in args.seeds.split(",")):
            t0 = time.time()
            # 前进模型在 19×19 的 m1/m2 训练图上训练（大图的规律同 m1，前进模型只看局部射线）
            tcfg = W.Config(**WORLDS["m1" if world == "big" else world])
            seed0 = D.TRAIN_SEED0 + 1000 * seed
            rx, ry = R.collect(tcfg, preset["layouts"], preset["tpl"], preset["horizon"], seed0, seed=seed)
            fm = R.fit("gated", rx, ry, seed=seed)
            if world == "big":
                tasks = make_tasks_big(cfg, n_eval, 20000, 4, D.EVAL_SEED0 + 500)
            else:
                tasks = E.make_tasks(cfg, n_eval, preset["prefix"], preset["n_short"], preset["n_long"],
                                     eval_seed0=D.EVAL_SEED0)
            row = {"world": world, "seed": seed, "n_tasks": len(tasks), "by_budget": {}}
            for b in budgets:
                key = "inf" if math.isinf(b) else str(int(b))
                row["by_budget"][key] = {p: run(cfg, tasks, fm, p, b, seed) for p in ("flat", "hpa")}
                v = row["by_budget"][key]
                log(f"[{world} s{seed}] B={key:>4s} flat long={v['flat']['long']:.3f} exp/ep={v['flat']['exp_per_episode_long']:.0f} | "
                    f"hpa long={v['hpa']['long']:.3f} exp/ep={v['hpa']['exp_per_episode_long']:.0f} "
                    f"builds/ep={v['hpa']['route_builds_per_episode']:.1f}  ({time.time() - t0:.0f}s)")
            row["sec"] = round(time.time() - t0, 1)
            rows.append(row)
            (out / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    log("[done]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
