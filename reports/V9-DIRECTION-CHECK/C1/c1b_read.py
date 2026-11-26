"""阶段 C1-b 的读数（BOARD「阶段 C1 细化」的读法，开跑前定）：只读 results.json，不跑模型。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/C1/c1b_read.py reports/V9-DIRECTION-CHECK/C1/c1b
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

import numpy as np

M = "full_gc_bc_at30_lk180_w15"
ARMS = ("oracle", "struct90m_lk180_w15", M, M + "_prior", M + "_phys")
N_BOOT = 4000


def main() -> int:
    d = Path(sys.argv[1])
    res = json.loads((d / "results.json").read_text())
    runs = sorted(res["runs"], key=lambda r: r["seed"])
    if [r["seed"] for r in runs] != [0, 1, 2] or any(a not in r for r in runs for a in ARMS):
        raise SystemExit("results.json 不齐：要三个种子、五个臂")
    S = {a: np.array([[o == "success" for o in r[a]["outcomes"]] for r in runs], float) for a in ARMS}
    n_cell = S[M].size
    cnt = {a: int(S[a].sum()) for a in ARMS}
    out = {"n_disks": res["args"].get("n_disks"), "n_cell": n_cell, "arms": {}}
    for a in ARMS:
        out["arms"][a] = {"success": cnt[a] / n_cell, "n_success": cnt[a],
                          "collision": float(np.mean([r[a]["collision"] for r in runs])),
                          "timeout": float(np.mean([r[a]["timeout"] for r in runs])),
                          "near_vel_err": float(np.mean([r[a]["near_vel_err_median"] for r in runs])) if runs[0][a].get("near_vel_err_median") is not None else None,
                          "sec": [r[a]["sec"] for r in runs]}
        de = [r[a].get("det_err") for r in runs]
        if all(de) and de[0].get("p90_within3") is not None:
            out["arms"][a]["det"] = {k: float(np.mean([x[k] for x in de])) for k in ("within3", "p90_within3", "frac_gt0.2_within3", "jitter_median", "jitter_p90")}

    def diff(a, b):
        w = int(((S[a] == 1) & (S[b] == 0)).sum()); l = int(((S[a] == 0) & (S[b] == 1)).sum())
        rng = np.random.default_rng(0)
        vals = []
        for _ in range(N_BOOT):
            idx = rng.integers(0, S[a].shape[1], S[a].shape[1])
            vals.append(S[a][:, idx].mean() - S[b][:, idx].mean())
        lo, hi = np.percentile(vals, [2.5, 97.5])
        return {"value": (cnt[a] - cnt[b]) / n_cell, "ci": [float(lo), float(hi)], "paired": [w, l]}

    out["learned_minus_prior"] = diff(M, M + "_prior")
    out["phys_minus_prior"] = diff(M + "_phys", M + "_prior")
    out["phys_minus_learned"] = diff(M + "_phys", M)
    out["main_over_struct"] = cnt[M] / cnt["struct90m_lk180_w15"]
    cf = {}
    for r in runs:
        for k, x in r[M].get("cf", {}).items():
            cf.setdefault(k, []).append(x)
    out["cf"] = {k: {"median_mean": float(np.mean([x["median"] for x in xs if x["median"] is not None])), "n": int(sum(x["n"] for x in xs))}
                 for k, xs in sorted(cf.items())}
    n_cls = {c: out["cf"].get(f"learned/{c}", {"n": 0})["n"] for c in ("disk", "wall_pillar", "none")}
    out["cf_disk_share"] = n_cls["disk"] / max(sum(n_cls.values()), 1)
    # 读法（板上开跑前写的）
    v = {"valid_oracle": out["arms"]["oracle"]["success"] >= 0.90, "valid_contacts": out["cf_disk_share"] >= 0.12}
    v["valid"] = v["valid_oracle"] and v["valid_contacts"]
    lp, pp = out["learned_minus_prior"], out["phys_minus_prior"]
    v["headroom"] = pp["value"] >= 0.03
    v["direction"] = lp["value"] >= 0.03 and lp["paired"][0] >= 2 * lp["paired"][1]
    if not v["valid_oracle"]:
        v["reading"] = "无效：oracle 不到 0.90，12 个盘对这套规划太挤；报告用户，改做 10 个盘"
    elif not v["valid_contacts"]:
        v["reading"] = "无效：反事实记录里盘盘碰撞占比不到 0.12；报告用户"
    elif not v["headroom"]:
        v["reading"] = "上限不够：真实物理也涨不到 0.03；不登记，写「门控学习项的价值只在预测上」，报告用户"
    elif v["direction"]:
        v["reading"] = "方向成立：写 C1 预登记稿进登记段"
    else:
        v["reading"] = "上限够、方向不够：瓶颈在学到的模型，看反事实误差，走修复循环，报告用户"
    out["verdict"] = v
    (d / "reading.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    f3 = lambda x: "—" if x is None else f"{x:.3f}"  # noqa: E731
    print(f"盘数 {out['n_disks']}，{n_cell} 格")
    for a in ARMS:
        x = out["arms"][a]
        det = x.get("det")
        print(f"  {a:38s} 成功 {x['n_success']:3d} = {x['success']:.3f}  撞上 {x['collision']:.3f}  超时 {x['timeout']:.3f}  "
              f"速度误差 {f3(x['near_vel_err'])}" + (f"  检测 3 米内中位 {det['within3']:.3f} p90 {det['p90_within3']:.3f} 跳动中位 {det['jitter_median']:.2f}" if det else "")
              + f"  用时 {x['sec']}")
    for k in ("learned_minus_prior", "phys_minus_prior", "phys_minus_learned"):
        x = out[k]
        print(f"  {k:20s} {x['value']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}]  配对 {x['paired'][0]} 比 {x['paired'][1]}")
    print(f"  M / struct90m_lk180_w15 {out['main_over_struct']:.3f}；反事实盘盘碰撞占比 {out['cf_disk_share']:.3f}")
    for k, x in out["cf"].items():
        print(f"  反事实 {k:20s} 10 步误差中位 {x['median_mean']:.3f}（n {x['n']}）")
    print(f"  有效 {v['valid']}（oracle {v['valid_oracle']}，碰撞占比 {v['valid_contacts']}）；上限 {v['headroom']}；方向 {v['direction']}")
    print(f"  读法：{v['reading']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
