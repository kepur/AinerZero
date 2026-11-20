"""T2c（方向验证板，探索，不算证据）：上层图用学到的转移来建，路线加迟滞（方向 5）。

在 t2b 的 HPA 上改两处：
1. 上层图与下层一致：对块内每个格子 × 朝向调用智能体自己的前进模型（_next，含冰面滑动、传送门记忆），
   落到别的块就连一条跨块边，两端的格子成为节点；块内节点间的距离用位姿 BFS（格子 × 朝向，转向也算一步）求，
   转移同样用 _next。缓存键 = 块内地图 + 块内预测转移表 + 转移记忆的版本。
2. 路线迟滞：只有剩下的路线在新图里断了（某条边不存在或变成不可达）、目标变了、或下层走不动时才重建；
   块里有变化但路线还通，就不换。
同朝向、落到同一个块、源格相邻的越界转移合并成一段，每段取中间一个作代表节点（冒烟后为降低建图开销加的）。
其余（下层有预算 A*、计数、任务、世界）同 t2b。判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T2c 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T2/t2c.py --out reports/V9-DIRECTION-CHECK/T2/t2c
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

import t2b  # noqa: E402
from t2b import CL, D, E, R, W, PRESETS, WORLDS, ROOT  # noqa: E402

LOCK = ROOT / "artifacts" / "locks" / "m0-worker.lock"


class DynHPAAgent(t2b.HPAAgent):
    def reset(self, ep) -> None:
        super().reset(ep)
        self.out_cache = {}          # 块 -> (键, [(源格, 落点格)])
        self.in_cache = {}           # 块 -> (键, 节点集合, {节点: {节点: 距离}})
        self.adj = None
        self.adj_key = None

    # ---------------------------------------------------------------- 用学到的转移建图
    def _block_key(self, fr, blk):
        x0, y0 = blk[0] * CL, blk[1] * CL
        tab = fr.table()
        return (fr.map[y0:y0 + CL, x0:x0 + CL].tobytes(), tab[y0:y0 + CL, x0:x0 + CL].tobytes(),
                len(self.trans_mem), len(self.portal_mem))

    def _cells(self, fr, blk):
        n = fr.n
        x0, y0 = blk[0] * CL, blk[1] * CL
        for y in range(y0, min(y0 + CL, n)):
            for x in range(x0, min(x0 + CL, n)):
                if fr.map[y, x] != W.WALL:
                    yield (x, y)

    def _outgoing(self, fr, blk, key):
        hit = self.out_cache.get((id(fr), blk))
        if hit is not None and hit[0] == key:
            return hit[1]
        raw = []
        for c in self._cells(fr, blk):
            for h in range(4):
                q = self._next(fr, (c[0], c[1], h), W.FORWARD, planning=True, use_memory=self.memory)
                self.hi_exp += 1
                if (q[0] // CL, q[1] // CL) != blk and (q[0], q[1]) != c:
                    raw.append((c, (q[0], q[1]), h))
        # 合并：同朝向、落到同一个块、源格相邻的越界转移归成一段，每段取中间一个作代表
        groups = collections.defaultdict(list)
        for c, d, h in raw:
            groups[(h, (d[0] // CL, d[1] // CL))].append((c, d))
        out = []
        for _, items in groups.items():
            items.sort()
            run = [items[0]]
            for it in items[1:]:
                if abs(it[0][0] - run[-1][0][0]) + abs(it[0][1] - run[-1][0][1]) == 1:
                    run.append(it)
                else:
                    out.append(run[len(run) // 2]); run = [it]
            out.append(run[len(run) // 2])
        self.out_cache[(id(fr), blk)] = (key, out)
        return out

    def _intra_dyn(self, fr, blk, key, nodes):
        nk = (key, tuple(sorted(nodes)))
        hit = self.in_cache.get((id(fr), blk))
        if hit is not None and hit[0] == nk:
            return hit[1]
        x0, y0 = blk[0] * CL, blk[1] * CL
        inside = lambda p: x0 <= p[0] < x0 + CL and y0 <= p[1] < y0 + CL
        out = {}
        for s in nodes:
            dist = {(s[0], s[1], h): 0 for h in range(4)}
            q = collections.deque(dist)
            best = {}
            while q:
                p = q.popleft()
                self.hi_exp += 1
                c = (p[0], p[1])
                if c in nodes and c != s and c not in best:
                    best[c] = dist[p]
                for a in range(W.N_ACTIONS):
                    nx = self._next(fr, p, a, planning=True, use_memory=self.memory)
                    if nx != p and inside(nx) and nx not in dist:
                        dist[nx] = dist[p] + 1
                        q.append(nx)
            out[s] = best
        self.in_cache[(id(fr), blk)] = (nk, out)
        return out

    def _graph(self, fr, goal):
        start = (fr.pose[0], fr.pose[1])
        ys, xs = np.nonzero(fr.map != -1)
        xs = np.concatenate([xs, [start[0], goal[0]]]); ys = np.concatenate([ys, [start[1], goal[1]]])
        b0 = (max(0, xs.min() // CL - 1), max(0, ys.min() // CL - 1))
        b1 = (min((fr.n - 1) // CL, xs.max() // CL + 1), min((fr.n - 1) // CL, ys.max() // CL + 1))
        blocks = [(bx, by) for bx in range(b0[0], b1[0] + 1) for by in range(b0[1], b1[1] + 1)]
        keys = {b: self._block_key(fr, b) for b in blocks}
        gkey = (id(fr), goal, tuple(sorted(keys.items())))
        if self.adj is not None and self.adj_key == gkey:
            return self.adj
        nodes = collections.defaultdict(set)
        edges = []
        for b in blocks:
            for src, dst in self._outgoing(fr, b, keys[b]):
                nodes[b].add(src)
                db = (dst[0] // CL, dst[1] // CL)
                nodes[db].add(dst)
                edges.append((src, dst))
        nodes[(goal[0] // CL, goal[1] // CL)].add(goal)
        adj = collections.defaultdict(dict)
        for b in blocks:
            if b in nodes:
                for a, row in self._intra_dyn(fr, b, keys[b], nodes[b]).items():
                    for c, d in row.items():
                        adj[a][c] = min(adj[a].get(c, math.inf), d)
        for a, c in edges:
            adj[a][c] = min(adj[a].get(c, math.inf), 1)
        self.adj, self.adj_key = adj, gkey
        return adj

    def _start_links(self, fr, adj):
        """从当前位姿在本块内做位姿 BFS，连到本块的节点（每次决策都要，计数）。"""
        start = (fr.pose[0], fr.pose[1])
        blk = (start[0] // CL, start[1] // CL)
        x0, y0 = blk[0] * CL, blk[1] * CL
        inside = lambda p: x0 <= p[0] < x0 + CL and y0 <= p[1] < y0 + CL
        targets = {c for c in adj if (c[0] // CL, c[1] // CL) == blk}
        dist = {fr.pose: 0}
        q = collections.deque([fr.pose])
        links = {}
        while q:
            p = q.popleft()
            self.hi_exp += 1
            c = (p[0], p[1])
            if c in targets and c not in links:
                links[c] = dist[p]
            for a in range(W.N_ACTIONS):
                nx = self._next(fr, p, a, planning=True, use_memory=self.memory)
                if nx != p and inside(nx) and nx not in dist:
                    dist[nx] = dist[p] + 1
                    q.append(nx)
        return links

    def _dijkstra(self, adj, links, goal, start):
        dist, prev = {}, {}
        pq = []
        for c, d in links.items():
            if d < dist.get(c, math.inf):
                dist[c], prev[c] = d, None
                heapq.heappush(pq, (d, c))
        if start == goal:
            return []
        while pq:
            d, u = heapq.heappop(pq)
            self.hi_exp += 1
            if u == goal:
                break
            if d > dist[u]:
                continue
            for v, w in adj.get(u, {}).items():
                nd = d + w
                if nd < dist.get(v, math.inf):
                    dist[v], prev[v] = nd, u
                    heapq.heappush(pq, (nd, v))
        if goal not in prev:
            return None
        path = [goal]
        while prev[path[-1]] is not None:
            path.append(prev[path[-1]])
        return path[::-1]

    def _route_ok(self, adj):
        if not self.route:
            return False
        for u, v in zip(self.route, self.route[1:]):
            if v not in adj.get(u, {}) or not math.isfinite(adj[u][v]):
                return False
        return True

    def _hpa(self, fr, targets, use_memory, budget):
        goal = next(iter(targets))
        adj = self._graph(fr, goal)
        here = (fr.pose[0], fr.pose[1])
        while self.route and here == self.route[0]:
            self.route.pop(0)
        need = self.route_key != goal or not self._route_ok(adj)
        if not need and self.route:
            hb = (here[0] // CL, here[1] // CL)
            nb = (self.route[0][0] // CL, self.route[0][1] // CL)
            if abs(hb[0] - nb[0]) + abs(hb[1] - nb[1]) > 1:      # 离开了路线（例如被滑走）
                need = True
        if need:
            self.route = self._dijkstra(adj, self._start_links(fr, adj), goal, here)
            self.route_key = goal
            self.route_builds += 1
        if not self.route:
            return self._astar(fr, targets, use_memory, budget)
        wp = self.route[0]
        a, e = self._astar(fr, {wp} if wp != goal else targets, use_memory, budget)
        if a is None:                                             # 下层走不动：下次重建
            self.route = None
        return a, e


def run(cfg, tasks, fm, planner, budget, seed):
    per, exps, builds = [], [], []
    for ti, task in enumerate(tasks):
        layout = W.make_layout(task["layout_seed"], cfg)
        ag = DynHPAAgent(cfg, fm, memory=True, seed=seed * 100003 + ti, planner=planner, budget=budget)
        r = E.run_episode(layout, task, ag, 2 * task["d_star"] + 20)
        if task["kind"] == "long":
            per.append(r["success"]); exps.append(ag.exp_total); builds.append(ag.route_builds)
    return {"long": float(np.mean(per)), "exp_per_episode_long": float(np.mean(exps)),
            "route_builds_per_episode": float(np.mean(builds))}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--worlds", default="big,m1,m2")
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--budgets", default="20,50,100,200,inf")
    ap.add_argument("--eval-layouts", type=int, default=12)
    ap.add_argument("--big-layouts", type=int, default=6)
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
        cfg = W.Config(**(t2b.BIG if world == "big" else WORLDS[world]))
        preset = dict(PRESETS["quick"])
        for seed in (int(s) for s in args.seeds.split(",")):
            t0 = time.time()
            tcfg = W.Config(**WORLDS["m1" if world == "big" else world])
            seed0 = D.TRAIN_SEED0 + 1000 * seed
            rx, ry = R.collect(tcfg, preset["layouts"], preset["tpl"], preset["horizon"], seed0, seed=seed)
            fm = R.fit("gated", rx, ry, seed=seed)
            if world == "big":
                tasks = t2b.make_tasks_big(cfg, args.big_layouts, 20000, 4, D.EVAL_SEED0 + 500)
            else:
                tasks = E.make_tasks(cfg, args.eval_layouts, preset["prefix"], preset["n_short"], preset["n_long"],
                                     eval_seed0=D.EVAL_SEED0)
            row = {"world": world, "seed": seed, "by_budget": {}}
            for b in budgets:
                key = "inf" if math.isinf(b) else str(int(b))
                row["by_budget"][key] = {p: run(cfg, tasks, fm, p, b, seed) for p in ("flat", "hpa")}
                v = row["by_budget"][key]
                log(f"[{world} s{seed}] B={key:>4s} flat long={v['flat']['long']:.3f} exp/ep={v['flat']['exp_per_episode_long']:.0f} | "
                    f"hpa long={v['hpa']['long']:.3f} exp/ep={v['hpa']['exp_per_episode_long']:.0f} "
                    f"builds/ep={v['hpa']['route_builds_per_episode']:.1f}  ({time.time() - t0:.0f}s)")
            rows.append(row)
            (out / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    log("[done]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
