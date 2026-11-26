"""阶段 C1-d 第 1 步的读数（BOARD「阶段 C1-d 细化」的读法，开跑前定）：只读 results.json，不跑模型。

对照 M、M_gp、M_tt 直接用 C1-c（`C1/c1c/results.json`）的逐回合结局：回合、模型、随机数（[种子, 回合, 13]）都相同，
跑前另核对 M_gp 种子 0 前 100 个回合逐回合相同。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/C1/c1d_read.py reports/V9-DIRECTION-CHECK/C1/c1c reports/V9-DIRECTION-CHECK/C1/c1d
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

import numpy as np

M = "full_gc_bc_at30_lk180_w15"
GP, TT = M + "_gp", M + "_tt"
TV, TY, TF = GP + "_tv", GP + "_ty", GP + "_tf"
N_BOOT = 4000
NEXT = {"frame": "坐标是主因：修法候选「跟踪随位姿修正平移」（位姿修正和被挡修正让估计位姿跳多少，全部跟踪跟着平移多少）",
        "young": "年轻跟踪是主因：修新跟踪的速度初始化（用前几步没配上的检测估速度）与删除后的续接",
        "vel": "速度是主因、年轻跟踪不是：修成熟跟踪的速度滤波（过程噪声、按距离的噪声、离群更新）",
        "pos": "速度不是主因：修位置滤波"}


def load(d, arms):
    res = json.loads((Path(d) / "results.json").read_text())
    runs = sorted(res["runs"], key=lambda r: r["seed"])
    if [r["seed"] for r in runs] != [0, 1, 2] or any(a not in r for r in runs for a in arms):
        raise SystemExit(f"{d} 不齐：要三个种子和 {arms}")
    if res["args"].get("episodes_from") != "c1-diag" or str(res["args"].get("n_disks")) != "12":
        raise SystemExit(f"{d} 不是 c1-diag、12 个盘")
    return runs


def main() -> int:
    c, d = sys.argv[1], sys.argv[2]
    rc, rd = load(c, (M, GP, TT)), load(d, (TV, TY, TF))
    src = {a: rc for a in (M, GP, TT)} | {a: rd for a in (TV, TY, TF)}
    S = {a: np.array([[o == "success" for o in r[a]["outcomes"]] for r in src[a]], float) for a in src}
    n_ep = S[M].shape[1]
    if any(S[a].shape != (3, n_ep) for a in S):
        raise SystemExit("各臂回合数不同")
    n_cell = S[M].size
    out = {"n_cell": n_cell, "arms": {}}
    for a in src:
        oc = [o for r in src[a] for o in r[a]["outcomes"]]
        hit = [x for r in src[a] for x in r[a]["coll_hit_tracked"] if x is not None]
        x = {"success": float(S[a].mean()), "n_success": int(S[a].sum()), "per_seed": [int(v) for v in S[a].sum(1)],
             "n_collision": oc.count("collision"), "n_timeout": oc.count("timeout"),
             "collision_hit_tracked": int(sum(hit)), "near_vel_err": [r[a].get("near_vel_err_median") for r in src[a]],
             "age21_vel": [r[a]["by_age"]["21+"]["median"] for r in src[a]], "age21_frac": [r[a]["by_age"]["21+"]["frac"] for r in src[a]]}
        if all(r[a].get("audit") for r in src[a]):
            x["audit"] = {k: float(np.mean([r[a]["audit"][k] for r in src[a]])) for k in ("conf", "matched", "ghost", "dup")}
        out["arms"][a] = x

    def diff(a, b):
        w = int(((S[a] == 1) & (S[b] == 0)).sum()); l = int(((S[a] == 0) & (S[b] == 1)).sum())
        rng = np.random.default_rng(0)
        vals = [S[a][:, idx].mean() - S[b][:, idx].mean() for idx in (rng.integers(0, n_ep, n_ep) for _ in range(N_BOOT))]
        lo, hi = np.percentile(vals, [2.5, 97.5])
        return {"value": float(S[a].mean() - S[b].mean()), "ci": [float(lo), float(hi)], "paired": [w, l],
                "per_seed": [int(v) for v in (S[a] - S[b]).sum(1)]}

    St = out["state"] = diff(TT, GP)
    sh = out["shares"] = {"vel": diff(TV, GP), "young": diff(TY, GP), "frame": diff(TF, GP)}
    out["pos_rest"] = diff(TT, TV)                       # 只报告：真速度之外，真位置还多给多少
    main_ = [k for k in ("vel", "young", "frame") if sh[k]["value"] >= St["value"] / 2 and sh[k]["ci"][0] > 0]
    v = {"main": main_}
    if "frame" in main_:
        v["next"] = [NEXT["frame"]]
    else:
        v["next"] = []
    if "young" in main_:
        v["next"].append(NEXT["young"])
    elif "vel" in main_:
        v["next"].append(NEXT["vel"])
    if "vel" not in main_ and "young" not in main_ and "frame" not in main_:
        v["next"] = [NEXT["pos"] if out["pos_rest"]["value"] >= St["value"] / 2 and out["pos_rest"]["ci"][0] > 0
                     else "都不到一半：几项叠在一起；报告用户再定"]
    out["verdict"] = v
    (Path(d) / "reading.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(f"12 个盘，c1-diag，{n_cell} 格；M、M_gp、M_tt 取自 {c}")
    for a, x in out["arms"].items():
        au = x.get("audit")
        print(f"  {a:40s} 成功 {x['n_success']:3d} = {x['success']:.3f}（{x['per_seed']}）撞上 {x['n_collision']}（被跟踪着 {x['collision_hit_tracked']}）"
              f" 超时 {x['n_timeout']} 近处速度误差 {x['near_vel_err']} 21 步以上 {[round(q, 3) for q in x['age21_vel']]}"
              f"（占 {[round(q, 2) for q in x['age21_frac']]}）" + (f" 每步 配上 {au['matched']:.2f} 没有真盘 {au['ghost']:.2f} 重复 {au['dup']:.2f}" if au else ""))
    print(f"  跟踪状态 S = M_tt − M_gp {St['value']:+.3f} [{St['ci'][0]:+.3f}, {St['ci'][1]:+.3f}]  配对 {St['paired'][0]} 比 {St['paired'][1]}  逐种子 {St['per_seed']}")
    for k, name in (("vel", "速度 M_gp_tv − M_gp"), ("young", "年轻 M_gp_ty − M_gp"), ("frame", "坐标 M_gp_tf − M_gp")):
        x = sh[k]
        print(f"  {name:22s} {x['value']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}]  配对 {x['paired'][0]} 比 {x['paired'][1]}  逐种子 {x['per_seed']}")
    x = out["pos_rest"]
    print(f"  （只报告）位置 M_tt − M_gp_tv {x['value']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}]  配对 {x['paired'][0]} 比 {x['paired'][1]}")
    print(f"  主因 {main_ or '无'}")
    print("  下一步：" + "；".join(v["next"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
