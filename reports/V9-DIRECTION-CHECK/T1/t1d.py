"""T1d（方向验证板，探索，不算证据）：单帧代价的理论上限（方向 1 的诊断），不训练。

对每张图枚举所有可站的位姿与位姿对。任何「只看两帧画面」的代价，对同一对画面只能给同一个值，
所以最好的代价是「同一对画面下真实距离的平均」；它与真实距离的秩相关就是上限。
  单图上限：每张图单独分组；多图上限：60 张图放在一起分组（画面对相同即同组，位姿对只取同一张图内）。
画面 = 5×5 视野 + 指南针（与 V9-mini 的观察相同）；距离 = 位姿图上的最少动作数（与 t1a_diag.pairs 相同）。
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T1d 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T1/t1d.py --out reports/V9-DIRECTION-CHECK/T1/t1d
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from ainerzero.v9.mini import data as D  # noqa: E402
from ainerzero.v9.mini import world as W  # noqa: E402
from ainerzero.v9.mini.evaluate import _spearman  # noqa: E402
from ainerzero.v9.mini.run import PRESETS, WORLDS  # noqa: E402


def layout_tables(layout, view_ids):
    """返回 (位姿列表, 视图 id [P], 距离矩阵 [P, P]，不可达为 inf)。"""
    n = layout.cfg.size
    poses = [(x, y, h) for y in range(n) for x in range(n) for h in range(4) if layout.grid[y, x] != W.WALL]
    idx = {p: i for i, p in enumerate(poses)}
    vid = np.array([view_ids.setdefault((W.ego_view(layout, p).tobytes(), p[2]), len(view_ids)) for p in poses])
    Dm = np.full((len(poses), len(poses)), np.inf)
    for i, p in enumerate(poses):
        for q, d in W.pose_bfs(layout, p).items():
            j = idx.get(q)
            if j is not None:
                Dm[i, j] = d
    return poses, vid, Dm


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--world", default="m1")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--layouts", type=int, default=PRESETS["quick"]["layouts"])
    ap.add_argument("--sample", type=int, default=20000)
    args = ap.parse_args()
    out = args.out if args.out.is_absolute() else ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    cfg = W.Config(**WORLDS[args.world])
    seed0 = D.TRAIN_SEED0 + 1000 * args.seed
    rng = np.random.default_rng(20261120)
    view_ids: dict = {}
    t0 = time.time()
    tabs = []
    for i in range(args.layouts):
        tabs.append(layout_tables(W.make_layout(seed0 + i, cfg), view_ids))
    V = len(view_ids)
    # 多图：全部图的位姿对一起按画面对分组
    tot = np.zeros(V * V); cnt = np.zeros(V * V)
    for _, vid, Dm in tabs:
        ok = np.isfinite(Dm)
        key = (vid[:, None] * V + vid[None, :])[ok]
        np.add.at(tot, key, Dm[ok]); np.add.at(cnt, key, 1)
    multi_mean = np.divide(tot, cnt, out=np.zeros_like(tot), where=cnt > 0)
    single, multi_d, multi_m, alias = [], [], [], []
    for poses, vid, Dm in tabs:
        ok = np.isfinite(Dm)
        key = vid[:, None] * V + vid[None, :]
        # 单图：本图内分组
        u, inv = np.unique(key[ok], return_inverse=True)
        s_tot = np.bincount(inv, weights=Dm[ok]); s_cnt = np.bincount(inv)
        s_mean = np.zeros_like(Dm); s_mean[ok] = (s_tot / s_cnt)[inv]
        ii, jj = np.nonzero(ok & ~np.eye(len(poses), dtype=bool))
        pick = rng.choice(len(ii), min(args.sample, len(ii)), replace=False)
        a, b = ii[pick], jj[pick]
        single.append(_spearman(s_mean[a, b], Dm[a, b]))
        multi_d.append(Dm[a, b]); multi_m.append(multi_mean[key[a, b]])
        cells = {}
        for p, v in zip(poses, vid):
            cells.setdefault(v, set()).add((p[0], p[1]))
        alias.append(float(np.mean([len(cells[v]) > 1 for v in vid])))
    multi = _spearman(np.concatenate(multi_m), np.concatenate(multi_d))
    res = {"world": args.world, "seed": args.seed, "layouts": args.layouts, "n_views": V,
           "single_upper_rho": {"mean": float(np.mean(single)), "min": float(np.min(single)), "max": float(np.max(single)),
                                "per_layout": [float(x) for x in single]},
           "multi_upper_rho": float(multi),
           "aliased_pose_frac": {"mean": float(np.mean(alias)), "per_layout": alias},
           "sec": round(time.time() - t0, 1)}
    (out / "results.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print(json.dumps({k: v for k, v in res.items() if k not in ("single_upper_rho", "aliased_pose_frac")} |
                     {"single_mean": res["single_upper_rho"]["mean"], "single_min": res["single_upper_rho"]["min"],
                      "single_max": res["single_upper_rho"]["max"], "aliased_mean": res["aliased_pose_frac"]["mean"]},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
