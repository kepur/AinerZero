"""M6 复核：m 世界对照 6400a136、h2 统计、语义用例、射线、缓存、run.py 重叠检查。

只读调用 world / mapagent。不训练，不碰 m0-worker.lock。
重叠的 --eval-seed0 会在抢锁之前 SystemExit；不重叠的组合只按同一公式计算，不调用 main。
"""
from __future__ import annotations

import importlib.util
import json
import random
import subprocess
import time
from pathlib import Path

import numpy as np

ROOT = Path("/Users/mac/AinerWorkFlow/AinerZero")
HERE = ROOT / "reports/V9-MINI/M6-code-review"
BASE = HERE / "baseline/world_6400a136.py"


def load_old():
    import sys
    spec = importlib.util.spec_from_file_location("world_6400a136", BASE)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def main() -> None:
    old = load_old()
    from ainerzero.v9.mini import world as W
    from ainerzero.v9.mini.mapagent import Frame
    from ainerzero.v9.mini.residual import ForwardModel
    from ainerzero.v9.mini.run import PRESETS, WORLDS
    from ainerzero.v9.mini import data as D
    from ainerzero.v9.mini.attn import AttnConfig
    import ainerzero.v9.mini.run as run

    print("HEAD", git("rev-parse", "HEAD"))
    print("REVIEW", git("rev-parse", "0eb00608"))
    print("BASELINE", git("rev-parse", "6400a136"))
    print("DIFF_STAT")
    print(git("diff", "--stat", "0eb00608", "--",
              "src/ainerzero/v9/mini/world.py",
              "src/ainerzero/v9/mini/mapagent.py",
              "src/ainerzero/v9/mini/run.py",
              "tests/v9/mini/test_world_h.py"))
    print("WORLD_FILE", W.__file__)
    print("OLD_FILE", old.__file__)
    print("N_TYPES_OLD", old.N_TYPES, "N_TYPES_NEW", W.N_TYPES)
    print("RAY_CLASSES_OLD", old.RAY_CLASSES, "RAY_CLASSES_NEW", W.RAY_CLASSES)
    print("RAY_LEN", W.RAY_LEN)
    print("OBS_DIM_M_OLD", old.obs_dim(old.Config()), "OBS_DIM_M_NEW", W.obs_dim(W.Config()))
    print("OBS_DIM_H_NEW", W.obs_dim(W.Config(rooms=5)))
    print("SIZE_M", W.Config().size, "SIZE_H", W.Config(rooms=5).size)
    print("WORLDS", json.dumps(WORLDS, ensure_ascii=False, sort_keys=True))
    print("PRESET_KEYS", json.dumps({k: sorted(v) for k, v in PRESETS.items()}, ensure_ascii=False))

    metrics: dict = {
        "review_commit": git("rev-parse", "--short", "0eb00608"),
        "baseline_commit": git("rev-parse", "--short", "6400a136"),
        "head": git("rev-parse", "--short", "HEAD"),
        "n_types_old": old.N_TYPES,
        "n_types_new": W.N_TYPES,
        "ray_classes_old": old.RAY_CLASSES,
        "ray_classes_new": W.RAY_CLASSES,
        "obs_dim_m_old": old.obs_dim(old.Config()),
        "obs_dim_m_new": W.obs_dim(W.Config()),
        "obs_dim_h_new": W.obs_dim(W.Config(rooms=5)),
    }

    # ---------------------------------------------------------------- m 不变性
    train = list(range(7_100_000, 7_100_050))
    hold = list(range(8_100_000, 8_100_050))
    extra = {"m2": [7_900_003, 8_104_017]}
    pinned = {("m1", 7100000): "2cd62a59d9c908c7", ("m1", 8100000): "fdd8f9be022f0441",
              ("m2", 7900003): "ad9fe131b6e5ede0", ("m2", 8104017): "26554435c76fcc1b"}

    def grid_hash(layout) -> str:
        import hashlib
        raw = layout.grid.tobytes() + repr(sorted(layout.portal_to.items())).encode()
        return hashlib.sha256(raw).hexdigest()[:16]

    m_summary = {}
    for name in ("m1", "m2"):
        seeds = train + hold + extra.get(name, [])
        cfg_kw = dict(WORLDS[name])
        grid_bad = walk_bad = pose_bad = view_bad = obs_same = 0
        portal_bad = cache_bad = write_ok = 0
        n = 0
        for seed in seeds:
            n += 1
            lay_old = old.make_layout(seed, old.Config(**cfg_kw))
            W._LAYOUTS.clear()
            lay = W.make_layout(seed, W.Config(**cfg_kw))
            lay2 = W.make_layout(seed, W.Config(**cfg_kw))
            fresh = W._make_layout(seed, W.Config(**cfg_kw))
            if lay2 is not lay or not np.array_equal(lay.grid, fresh.grid) or lay.portal_to != fresh.portal_to:
                cache_bad += 1
            try:
                lay.grid[0, 0] = 0
                write_ok += 1
            except ValueError:
                pass
            if not np.array_equal(lay_old.grid, fresh.grid):
                grid_bad += 1
                ys, xs = np.nonzero(lay_old.grid != fresh.grid)
                print(f"GRID_DIFF {name} {seed} n={len(xs)} first=({int(xs[0])},{int(ys[0])}) "
                      f"old={int(lay_old.grid[ys[0], xs[0]])} new={int(fresh.grid[ys[0], xs[0]])}")
            if lay_old.portal_to != fresh.portal_to:
                portal_bad += 1
                print(f"PORTAL_DIFF {name} {seed} old={lay_old.portal_to} new={fresh.portal_to}")
            rng_a, rng_b = random.Random(seed), random.Random(seed)
            pa, pb = old.random_pose(lay_old, rng_a), W.random_pose(fresh, rng_b)
            if pa != pb:
                pose_bad += 1
                print(f"POSE_DIFF {name} {seed} old={pa} new={pb}")
            wa, _ = old.walk(lay_old, pa, 50, random.Random(seed + 17))
            wb, _ = W.walk(fresh, pa, 50, random.Random(seed + 17))
            if wa != wb:
                walk_bad += 1
                print(f"WALK_DIFF {name} {seed} step0_old={wa[1]} step0_new={wb[1]} len={len(wa)}")
            vo = old.ego_view(lay_old, pa)
            vn = W.ego_view(fresh, pa)
            if not np.array_equal(vo, vn):
                view_bad += 1
            oo, nn = old.encode_obs(vo, pa[2]), W.encode_obs(vn, pa[2])
            if oo.shape == nn.shape and np.array_equal(oo, nn):
                obs_same += 1
            key = (name, seed)
            if key in pinned:
                print(f"PIN {name} {seed} old={grid_hash(lay_old)} new={grid_hash(fresh)} pinned={pinned[key]}")
        print(f"M_WORLD {name} seeds={n} walk_steps=50 train=7100000..7100049 hold=8100000..8100049 "
              f"grid_bad={grid_bad} portal_bad={portal_bad} "
              f"pose_bad={pose_bad} walk_bad={walk_bad} view_bad={view_bad} "
              f"obs_vector_identical={obs_same} cache_bad={cache_bad} writable_hits={write_ok}")
        m_summary[name] = dict(seeds=n, grid_bad=grid_bad, portal_bad=portal_bad, pose_bad=pose_bad,
                               walk_bad=walk_bad, view_bad=view_bad, obs_vector_identical=obs_same,
                               cache_bad=cache_bad, writable_hits=write_ok)
    metrics["m_world"] = m_summary

    # ---------------------------------------------------------------- 语义
    def empty(rooms=1):
        cfg = W.Config(rooms=rooms)
        grid = np.full((cfg.size, cfg.size), W.WALL, dtype=np.int8)
        grid[1:-1, 1:-1] = W.FLOOR0
        return W.Layout(seed=0, cfg=cfg, grid=grid)

    cases = []

    def check(name, got, exp):
        ok = got == exp
        cases.append((name, ok, got, exp))
        print(f"CASE {name} ok={int(ok)} got={got} expected={exp}")

    lay = empty()
    lay.grid[3, 2] = W.PAD
    check("pad_east_jump_over_open", W.step(lay, (1, 3, 1), W.FORWARD), (4, 3, 1))
    check("pad_forward_outcome", W.forward_outcome(lay, (1, 3, 1)), 3)
    check("analytic_on_pad_is_one_cell", W.analytic_step(lay.grid, (1, 3, 1), W.FORWARD), (2, 3, 1))
    lay.grid[3, 3] = W.WALL
    check("pad_jump_over_wall", W.step(lay, (1, 3, 1), W.FORWARD), (4, 3, 1))
    lay.grid[3, 4] = W.WALL
    check("pad_land_wall_stays", W.step(lay, (1, 3, 1), W.FORWARD), (2, 3, 1))
    lay.grid[3, 4] = W.ICE
    check("pad_land_ice_stays", W.step(lay, (1, 3, 1), W.FORWARD), (2, 3, 1))
    lay.grid[3, 4] = W.PORTAL
    check("pad_land_portal_stays", W.step(lay, (1, 3, 1), W.FORWARD), (2, 3, 1))
    lay.grid[3, 4] = W.PAD
    check("pad_land_pad_stays", W.step(lay, (1, 3, 1), W.FORWARD), (2, 3, 1))
    lay.grid[3, 4] = W.GATE0
    check("pad_land_gate_stays", W.step(lay, (1, 3, 1), W.FORWARD), (2, 3, 1))
    lay.grid[3, 3] = W.FLOOR0
    lay.grid[3, 4] = W.FLOOR0 + 2
    check("standing_on_pad_does_not_jump", W.step(lay, (2, 3, 1), W.FORWARD), (3, 3, 1))

    lay = empty()
    lay.grid[4, 3] = W.PAD
    check("pad_north_jump", W.step(lay, (3, 5, 0), W.FORWARD), (3, 2, 0))
    lay.grid[3, 3] = W.WALL  # 中间格，落点 (3,2) 仍是普通地板
    check("pad_north_over_wall", W.step(lay, (3, 5, 0), W.FORWARD), (3, 2, 0))

    lay = empty()
    lay.grid[3, 2] = W.ICE
    lay.grid[3, 3] = W.PAD
    check("ice_slide_onto_pad_then_jump", W.step(lay, (1, 3, 1), W.FORWARD), (5, 3, 1))

    lay = empty()
    lay.grid[3, 2] = W.PORTAL
    lay.portal_to[(2, 3)] = (4, 3)
    lay.grid[3, 4] = W.PAD
    check("portal_to_pad_does_not_chain_jump", W.step(lay, (1, 3, 1), W.FORWARD), (4, 3, 1))

    lay = empty()
    lay.grid[3, 2] = W.PAD
    lay.grid[3, 3] = W.GATE0 + 3  # 只许朝西，跳板朝东会跨过这扇门
    check("pad_jumps_over_reverse_gate", W.step(lay, (1, 3, 1), W.FORWARD), (4, 3, 1))
    check("walking_into_that_gate_blocked", W.step(lay, (2, 3, 1), W.FORWARD), (2, 3, 1))

    lay = empty()
    lay.grid[3, 3] = W.GATE0 + 2  # 只许朝南
    check("gate_south_ok", W.step(lay, (3, 2, 2), W.FORWARD), (3, 3, 2))
    check("gate_north_blocked", W.step(lay, (3, 4, 0), W.FORWARD), (3, 4, 0))
    check("gate_east_lateral_blocked", W.step(lay, (2, 3, 1), W.FORWARD), (2, 3, 1))
    check("gate_reverse_outcome_zero", W.forward_outcome(lay, (3, 4, 0)), 0)
    lay = empty()
    lay.grid[2, 3] = W.GATE0 + 2  # 只许朝南；从南边的冰朝北滑是逆向
    lay.grid[3:6, 3] = W.ICE
    check("ice_slide_into_reverse_gate_stops_on_last_ice", W.step(lay, (3, 5, 0), W.FORWARD), (3, 3, 0))
    lay.grid[2, 3] = W.GATE0  # 改成只许朝北：同一段冰朝北滑，顺向进门后停在门上
    check("ice_slide_into_aligned_gate_stops_on_gate", W.step(lay, (3, 5, 0), W.FORWARD), (3, 2, 0))

    lay = empty()
    lay.grid[3, 1:6] = W.ICE
    lay.portal_to[(2, 3)] = (2, 3)
    lay.grid[3, 2] = W.PORTAL
    t0 = time.perf_counter()
    got = W.step(lay, (1, 3, 1), W.FORWARD)
    dt = time.perf_counter() - t0
    check("self_portal_returns", got, (2, 3, 1))
    print(f"SELF_PORTAL_SEC {dt:.6f}")
    lay = empty()
    lay.grid[3, 1:6] = W.ICE
    t0 = time.perf_counter()
    got = W.step(lay, (1, 3, 1), W.FORWARD)
    dt = time.perf_counter() - t0
    check("ice_row_slides_to_far_end", got, (5, 3, 1))
    print(f"ICE_SLIDE_SEC {dt:.6f}")
    metrics["semantic_fail"] = sum(1 for _, ok, _, _ in cases if not ok)
    metrics["semantic_n"] = len(cases)
    print(f"SEMANTIC_FAIL {metrics['semantic_fail']} of {metrics['semantic_n']}")

    # ---------------------------------------------------------------- 折叠
    seen = {}
    for v in list(range(W.N_TYPES)) + [-1]:
        for h in range(4):
            seen.setdefault(W.fold_type(v, h), []).append((v, h))
    print("FOLD_CLASSES", sorted(seen))
    for c in range(W.RAY_CLASSES):
        print(f"FOLD_CLASS {c} examples={seen.get(c, [])[:6]} count={len(seen.get(c, []))}")
    print("FOLD_MISSING", [c for c in range(W.RAY_CLASSES) if c not in seen])

    # ---------------------------------------------------------------- 房间图
    def brute_rooms(n, edges) -> bool:
        nodes = n * n
        fwd = [[] for _ in range(nodes)]
        for a, b, d in edges:
            if d >= 0:
                fwd[a].append(b)
            if d <= 0:
                fwd[b].append(a)
        def reach(s):
            seen, st = {s}, [s]
            while st:
                for m in fwd[st.pop()]:
                    if m not in seen:
                        seen.add(m)
                        st.append(m)
            return seen
        got = [reach(i) for i in range(nodes)]
        return all(j in got[i] for i in range(nodes) for j in range(nodes))

    room_cases = []
    def rc(name, n, edges, exp):
        a, b = W._rooms_strongly_connected(n, edges), brute_rooms(n, edges)
        ok = a == b == exp
        room_cases.append(ok)
        print(f"ROOMS {name} fn={int(a)} brute={int(b)} expected={int(exp)} ok={int(ok)}")

    rc("two_by_two_open", 2, [(0, 1, 0), (2, 3, 0), (0, 2, 0), (1, 3, 0)], True)
    rc("cut_off_room3", 2, [(0, 1, 0), (0, 2, 0)], False)
    rc("one_way_cycle", 2, [(0, 1, 1), (1, 3, 1), (3, 2, 1), (2, 0, 1)], True)
    rc("one_way_no_return", 2, [(0, 1, 1), (0, 2, 1), (1, 3, 1), (2, 3, 1)], False)
    # 方向编码：竖墙朝东 d=1 → state 1 → 只 a→b；横墙朝南 d=2 → state 1 → 只 a→b
    rc("east_gate_is_a_to_b", 2, [(0, 1, 1 if 1 in (1, 2) else -1)], False)
    metrics["room_fn_fail"] = sum(1 for x in room_cases if not x)

    # ---------------------------------------------------------------- h2 统计 + 门的几何 + 缓存 + 新旧强连通
    cfg = W.Config(**WORLDS["h2"])
    seeds = list(range(7_100_000, 7_100_200))
    W._LAYOUTS.clear()
    times = []
    pads_n, gates_n, portals_n = [], [], []
    fewer = []
    sc_bad = sc_disagree = 0
    room_disagree = 0
    geom_bad = 0
    manh_bad = 0
    min_manh = 10**9
    adj = dict(pad_touch_exit=0, pad_on_exit=0, pad_touch_ice=0, pad_touch_portal=0,
               pad_jump_over_gate=0, gate_touch_ice=0, gate_touch_portal=0, gate_touch_pad=0,
               gate_lateral_not_wall=0)
    cache_bad = 0
    readonly_rejected = 0
    jump_example = None
    for seed in seeds:
        t0 = time.perf_counter()
        lay = W.make_layout(seed, cfg)
        times.append(time.perf_counter() - t0)
        g = lay.grid
        pc = int((g == W.PAD).sum())
        gc = int(((g >= W.GATE0) & (g < W.GATE0 + 4)).sum())
        pads_n.append(pc)
        gates_n.append(gc)
        portals_n.append(len(lay.portal_to))
        if gc < cfg.gates:
            fewer.append(seed)
        if not W._strongly_connected(lay):
            sc_bad += 1
            print(f"SC_FAIL {seed}")
        if W._strongly_connected(lay) != W._strongly_connected_ref(lay):
            sc_disagree += 1
            print(f"SC_DISAGREE_GOOD {seed}")
        fresh = W._make_layout(seed, cfg)
        again = W.make_layout(seed, cfg)
        if again is not lay or not np.array_equal(lay.grid, fresh.grid) or lay.portal_to != fresh.portal_to:
            cache_bad += 1
            print(f"CACHE_DIFF {seed}")
        if seed == seeds[0]:
            try:
                lay.grid[0, 0] = 1
            except ValueError:
                readonly_rejected = 1
        rs, n = cfg.room_size, cfg.rooms
        exits = set(lay.portal_to.values())
        entries = set(lay.portal_to)
        for src, dst in lay.portal_to.items():
            man = abs(src[0] - dst[0]) + abs(src[1] - dst[1])
            min_manh = min(min_manh, man)
            if man < 8 or src == dst or src in exits:
                manh_bad += 1
        pads = list(zip(*np.nonzero(g == W.PAD)))
        gate_cells = list(zip(*np.nonzero((g >= W.GATE0) & (g < W.GATE0 + 4))))
        ice_cells = set(zip(*np.nonzero(g == W.ICE)))
        def neigh(y, x):
            return [(y + dy, x + dx) for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))]
        for y, x in pads:
            if (x, y) in exits:
                adj["pad_on_exit"] += 1
            around = neigh(y, x)
            if any((x2, y2) in exits for y2, x2 in around):
                adj["pad_touch_exit"] += 1
            if any((y2, x2) in ice_cells for y2, x2 in around):
                adj["pad_touch_ice"] += 1
            if any((x2, y2) in entries for y2, x2 in around):
                adj["pad_touch_portal"] += 1
            for dx, dy in W.DELTA:
                y1, x1 = y + dy, x + dx
                y2, x2 = y + 2 * dy, x + 2 * dx
                if 0 <= y1 < g.shape[0] and 0 <= x1 < g.shape[1] and W.GATE0 <= g[y1, x1] < W.GATE0 + 4:
                    if 0 <= y2 < g.shape[0] and 0 <= x2 < g.shape[1] and W.is_floor(int(g[y2, x2])):
                        adj["pad_jump_over_gate"] += 1
                        if jump_example is None:
                            approach = (x - dx, y - dy, W.DELTA.index((dx, dy)))
                            jump_example = (seed, approach, (x2, y2), int(g[y1, x1]))
        for y, x in gate_cells:
            d = int(g[y, x]) - W.GATE0
            on_v, on_h = x % (rs + 1) == 0, y % (rs + 1) == 0
            if on_v == on_h:
                geom_bad += 1
                continue
            if on_v:
                if d not in (1, 3):
                    geom_bad += 1
                ry, rx = y // (rs + 1), x // (rs + 1)
                a, b = ry * n + rx - 1, ry * n + rx
                west_room = (y // (rs + 1)) * n + ((x - 1) // (rs + 1))
                east_room = (y // (rs + 1)) * n + ((x + 1) // (rs + 1))
                if west_room != a or east_room != b or rx < 1:
                    geom_bad += 1
                    print(f"GEOM_V {seed} {(x, y)} d={d} a={a} b={b} west={west_room} east={east_room}")
                laterals = [(y - 1, x), (y + 1, x)]
            else:
                if d not in (0, 2):
                    geom_bad += 1
                ry, rx = y // (rs + 1), x // (rs + 1)
                a, b = (ry - 1) * n + rx, ry * n + rx
                north_room = ((y - 1) // (rs + 1)) * n + (x // (rs + 1))
                south_room = ((y + 1) // (rs + 1)) * n + (x // (rs + 1))
                if north_room != a or south_room != b or ry < 1:
                    geom_bad += 1
                    print(f"GEOM_H {seed} {(x, y)} d={d} a={a} b={b} north={north_room} south={south_room}")
                laterals = [(y, x - 1), (y, x + 1)]
            for y2, x2 in laterals:
                if not (0 <= y2 < g.shape[0] and 0 <= x2 < g.shape[1]) or g[y2, x2] != W.WALL:
                    adj["gate_lateral_not_wall"] += 1
            around = [(y + dy, x + dx) for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))]
            if any((y2, x2) in ice_cells for y2, x2 in around):
                adj["gate_touch_ice"] += 1
            if any((x2, y2) in entries or (x2, y2) in exits for y2, x2 in around):
                adj["gate_touch_portal"] += 1
            if any(g[y2, x2] == W.PAD for y2, x2 in around if 0 <= y2 < g.shape[0] and 0 <= x2 < g.shape[1]):
                adj["gate_touch_pad"] += 1
            # 房间图边与暴力判定，每张图只做一次，放在循环外累加会重复；这里跳过
        edges = []
        seen_doors = []
        for x, y in lay.free_cells():
            on_v, on_h = x % (rs + 1) == 0, y % (rs + 1) == 0
            if on_v == on_h:
                continue
            if on_v:
                ry, rx = y // (rs + 1), x // (rs + 1)
                a, b = ry * n + rx - 1, ry * n + rx
            else:
                ry, rx = y // (rs + 1), x // (rs + 1)
                a, b = (ry - 1) * n + rx, ry * n + rx
            v = int(g[y, x])
            if W.GATE0 <= v < W.GATE0 + 4:
                d = v - W.GATE0
                state = 1 if d in (1, 2) else -1
            elif W.is_floor(v):
                state = 0
            else:
                continue
            edges.append((a, b, state))
            seen_doors.append((x, y))
        if W._rooms_strongly_connected(n, edges) != brute_rooms(n, edges):
            room_disagree += 1
            print(f"ROOM_DISAGREE {seed}")
        if seed % 50 == 0:
            print(f"H2_PROGRESS seed={seed} elapsed_last={times[-1]:.4f}")

    if jump_example is not None:
        seed, approach, land, gv = jump_example
        lay = W.make_layout(seed, cfg)
        got = W.step(lay, approach, W.FORWARD)
        print(f"JUMP_OVER_GATE_EXAMPLE seed={seed} approach={approach} land_cell={land} "
              f"gate_type={gv} step={got}")

    times_s = sorted(times)
    def pct(p):
        return times_s[min(len(times_s) - 1, int(round(p * (len(times_s) - 1))))]
    print(f"H2_SEEDS {len(seeds)}")
    print(f"H2_SC_BAD {sc_bad} H2_SC_DISAGREE {sc_disagree} H2_ROOM_DISAGREE {room_disagree} H2_GEOM_BAD {geom_bad}")
    print(f"H2_PADS min={min(pads_n)} max={max(pads_n)} sum={sum(pads_n)}")
    print(f"H2_GATES min={min(gates_n)} max={max(gates_n)} sum={sum(gates_n)} fewer={len(fewer)} fewer_seeds={fewer}")
    print(f"H2_PORTALS min={min(portals_n)} max={max(portals_n)} sum={sum(portals_n)}")
    print(f"H2_TIME n={len(times)} sum={sum(times):.4f} mean={sum(times)/len(times):.4f} "
          f"min={times_s[0]:.4f} p50={pct(0.5):.4f} max={times_s[-1]:.4f}")
    print(f"H2_CACHE_BAD {cache_bad} H2_READONLY_REJECTED {readonly_rejected}")
    print(f"H2_MANHATTAN_BAD {manh_bad} H2_MIN_MANHATTAN {min_manh}")
    for k, v in adj.items():
        print(f"ADJ {k} {v}")

    # 被拒反例：不查连通就放门，新旧写法都要判
    rej_true = rej_false = rej_disagree = 0
    rng_seeds = list(range(7_950_200, 7_950_250))
    for seed in rng_seeds:
        rng = random.Random(seed)
        base = W.make_layout(seed, W.Config(rooms=5)).grid.copy()
        for _k in range(4):
            lay = W.Layout(seed=seed, cfg=cfg, grid=base.copy())
            W._place_ice(lay, rng)
            W._place_portals(lay, rng)
            W._place_pads(lay, rng)
            free = [c for c in lay.free_cells()
                    if (not W._room_interior(lay, c)) and W.is_floor(int(lay.grid[c[1], c[0]]))]
            for c in rng.sample(free, k=min(8, len(free))):
                d = rng.choice((1, 3) if c[0] % (cfg.room_size + 1) == 0 else (0, 2))
                lay.grid[c[1], c[0]] = W.GATE0 + d
            fast, ref = W._strongly_connected(lay), W._strongly_connected_ref(lay)
            if fast != ref:
                rej_disagree += 1
                print(f"SC_DISAGREE_REJ {seed}")
            if ref:
                rej_true += 1
            else:
                rej_false += 1
    # 正例再算上 m2 的 50 张，避免「只在 h2 上碰巧一致」
    m_dis = 0
    for seed in range(7_100_000, 7_100_050):
        lay = W.make_layout(seed, W.Config(**WORLDS["m2"]))
        if W._strongly_connected(lay) != W._strongly_connected_ref(lay):
            m_dis += 1
    good_n = len(seeds)
    print(f"SC_AGREE good_h2={good_n - sc_disagree}/{good_n} rej={len(rng_seeds)*4 - rej_disagree}/{len(rng_seeds)*4} "
          f"rej_true={rej_true} rej_false={rej_false} m2_disagree={m_dis}")
    print(f"SC_COMPARE_TOTAL {good_n + len(rng_seeds)*4 + 50}")

    # 测试用的 6 个种子是否满额
    for seed in range(7_950_000, 7_950_006):
        lay = W.make_layout(seed, cfg)
        g = lay.grid
        print(f"TEST_SEED {seed} pads={int((g==W.PAD).sum())} gates={int((g>=W.GATE0).sum())} "
              f"portals={len(lay.portal_to)} sc={int(W._strongly_connected(lay))}")

    # ---------------------------------------------------------------- 射线
    ray_bad = 0
    ray_checked = 0
    for seed in (7_950_100, 7_950_101, 8_200_000, 7_100_200):
        lay = W.make_layout(seed, cfg)
        fr = Frame(lay.cfg.size, lay.cfg, ForwardModel(kind="analytic"), (1, 1, 0))
        fr.map[:] = lay.grid
        seen_rays = []
        fr.fm.predict = lambda rays: seen_rays.append(rays) or np.zeros(rays.shape[:-1], dtype=np.int64)
        fr.table()
        rays = seen_rays[0]
        bad = 0
        ncell = 0
        for y in range(lay.cfg.size):
            for x in range(lay.cfg.size):
                for h in range(4):
                    ncell += 1
                    if not np.array_equal(rays[y, x, h], W.ray(lay.grid, (x, y, h))):
                        bad += 1
        # 未知格：把 (4,4) 改成 -1 再比一次
        fr.map[4, 4] = -1
        grid2 = lay.grid.copy()
        grid2[4, 4] = -1
        seen_rays.clear()
        fr.version += 1
        fr.table()
        rays = seen_rays[0]
        unk_bad = sum(1 for y in range(lay.cfg.size) for x in range(lay.cfg.size) for h in range(4)
                      if not np.array_equal(rays[y, x, h], W.ray(grid2, (x, y, h))))
        print(f"RAY seed={seed} cells={ncell} mismatch={bad} unknown_mismatch={unk_bad}")
        ray_bad += bad + unk_bad
        ray_checked += ncell
    # h1 再抽一张
    lay = W.make_layout(7_950_100, W.Config(**WORLDS["h1"]))
    fr = Frame(lay.cfg.size, lay.cfg, ForwardModel(kind="analytic"), (1, 1, 0))
    fr.map[:] = lay.grid
    seen_rays = []
    fr.fm.predict = lambda rays: seen_rays.append(rays) or np.zeros(rays.shape[:-1], dtype=np.int64)
    fr.table()
    rays = seen_rays[0]
    bad = sum(1 for y in range(lay.cfg.size) for x in range(lay.cfg.size) for h in range(4)
              if not np.array_equal(rays[y, x, h], W.ray(lay.grid, (x, y, h))))
    print(f"RAY h1 seed=7950100 mismatch={bad}")
    ray_bad += bad

    # ---------------------------------------------------------------- run.py
    print("TRAIN_SEED0", D.TRAIN_SEED0, "EVAL_SEED0", D.EVAL_SEED0)
    default_window = AttnConfig(steps=1, seed=0).window
    print("ATTN_DEFAULT_WINDOW", default_window)
    for name, preset in PRESETS.items():
        acfg = AttnConfig(steps=preset["steps"], seed=0)
        applied = False
        if "attn_window" in preset:
            acfg.window = preset["attn_window"]
            applied = True
        print(f"PRESET {name} attn_key={int(applied)} window={acfg.window} layouts={preset['layouts']} "
              f"prefix={preset['prefix']} horizon={preset['horizon']}")

    def span(preset_name, seed, eval_seed0):
        preset = PRESETS[preset_name]
        train_lo = D.TRAIN_SEED0 + 1000 * seed
        train_hi = train_lo + preset["layouts"]
        eval_hi = eval_seed0 + max(preset["eval_layouts"], preset["diag_layouts"] * 4)
        overlap = eval_seed0 < train_hi and train_lo < eval_hi
        print(f"SPAN {preset_name} seed={seed} train=[{train_lo},{train_hi}) eval=[{eval_seed0},{eval_hi}) overlap={int(overlap)}")
        return overlap

    span("medium", 0, D.EVAL_SEED0)
    span("hmedium", 0, D.EVAL_SEED0)
    span("hquick", 0, D.EVAL_SEED0)
    assert span("hmedium", 0, D.TRAIN_SEED0)
    assert span("medium", 0, D.TRAIN_SEED0)
    for args in (
        ["--preset", "hmedium", "--world", "h2", "--out", "/tmp/m6-review-should-not-write",
         "--seed", "0", "--eval-seed0", str(D.TRAIN_SEED0)],
        ["--preset", "medium", "--world", "m2", "--out", "/tmp/m6-review-should-not-write",
         "--seed", "0", "--eval-seed0", str(D.TRAIN_SEED0)],
    ):
        try:
            rc = run.main(args)
            print("OVERLAP_CALL unexpected_return", rc, args[1], args[3])
        except SystemExit as e:
            print("OVERLAP_CALL SystemExit", e.code if isinstance(e.code, int) else e.code, "preset", args[1], "world", args[3])

    help_text = subprocess.check_output(
        [str(ROOT / ".venv/bin/python"), "-m", "ainerzero.v9.mini.run", "--help"],
        cwd=ROOT, text=True)
    for line in help_text.splitlines():
        if "--world" in line or "--preset" in line or "--quick" in line:
            print("HELP", line)

    metrics.update({
        "h2_seeds": len(seeds),
        "h2_sc_bad": sc_bad,
        "h2_sc_disagree": sc_disagree,
        "h2_room_disagree": room_disagree,
        "h2_geom_bad": geom_bad,
        "h2_fewer_gates": len(fewer),
        "h2_fewer_gate_seeds": fewer,
        "h2_pads_min": min(pads_n),
        "h2_pads_max": max(pads_n),
        "h2_gates_min": min(gates_n),
        "h2_gates_max": max(gates_n),
        "h2_portals_min": min(portals_n),
        "h2_portals_max": max(portals_n),
        "h2_time_sum_sec": round(sum(times), 4),
        "h2_time_mean_sec": round(sum(times) / len(times), 4),
        "h2_time_min_sec": round(times_s[0], 4),
        "h2_time_max_sec": round(times_s[-1], 4),
        "h2_cache_bad": cache_bad,
        "h2_manhattan_bad": manh_bad,
        "h2_min_manhattan": int(min_manh),
        "adjacency": adj,
        "sc_rej_true": rej_true,
        "sc_rej_false": rej_false,
        "sc_rej_disagree": rej_disagree,
        "sc_m2_disagree": m_dis,
        "sc_compare_total": good_n + len(rng_seeds) * 4 + 50,
        "ray_mismatch": ray_bad,
        "ray_cells_fullgrid": ray_checked,
        "fold_missing": [c for c in range(W.RAY_CLASSES) if c not in seen],
        "semantic_fail": metrics["semantic_fail"],
        "room_fn_fail": metrics["room_fn_fail"],
        "attn_default_window": default_window,
    })
    (HERE / "metrics_raw.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n")
    print("METRICS_WRITTEN", HERE / "metrics_raw.json")


if __name__ == "__main__":
    main()
