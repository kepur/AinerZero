"""阶段 C1-c 的读数（BOARD「阶段 C1-c 细化」的读法，开跑前定）：只读 results.json，不跑模型。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/C1/c1c_read.py reports/V9-DIRECTION-CHECK/C1/c1c
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

import numpy as np

M = "full_gc_bc_at30_lk180_w15"
REF = "struct90m_lk180_w15"
GP, TT, DS = M + "_gp", M + "_tt", "full_detstruct_bc_at30_lk180_w15"
ARMS = (REF, M, GP, TT, DS)
N_BOOT = 4000
NEXT = {"sel": "跟踪取舍是主因：查挤的时候多余和重复的跟踪从哪来，再定修跟踪管理的规则",
        "state": "跟踪状态是主因：修跟踪的配对与状态估计",
        "det": "检测是主因：看漏检、被并、误检各占多少，再定修检测器还是跟踪被挡的盘",
        "rest": "其余是主因：看撞上的盘有没有被跟踪"}


def main() -> int:
    d = Path(sys.argv[1])
    res = json.loads((d / "results.json").read_text())
    runs = sorted(res["runs"], key=lambda r: r["seed"])
    if [r["seed"] for r in runs] != [0, 1, 2] or any(a not in r for r in runs for a in ARMS):
        raise SystemExit("results.json 不齐：要三个种子、五个臂")
    S = {a: np.array([[o == "success" for o in r[a]["outcomes"]] for r in runs], float) for a in ARMS}
    n_ep = S[M].shape[1]
    if any(S[a].shape != (3, n_ep) for a in ARMS):
        raise SystemExit("各臂回合数不同")
    n_cell = S[M].size
    cnt = {a: int(S[a].sum()) for a in ARMS}
    out = {"n_disks": res["args"].get("n_disks"), "episodes_from": res["args"].get("episodes_from"), "n_cell": n_cell, "arms": {}}
    for a in ARMS:
        oc = [o for r in runs for o in r[a]["outcomes"]]
        hit = [x for r in runs for x in r[a]["coll_hit_tracked"] if x is not None]
        x = {"success": cnt[a] / n_cell, "n_success": cnt[a], "n_collision": oc.count("collision"), "n_timeout": oc.count("timeout"),
             "collision_hit_tracked": int(sum(hit)), "collision_hit_untracked": int(len(hit) - sum(hit)),
             "sec": [r[a]["sec"] for r in runs]}
        if len(hit) != x["n_collision"]:
            raise SystemExit(f"{a} 撞上的记录数不对")
        if all(r[a].get("audit") for r in runs):
            x["audit"] = {k: float(np.mean([r[a]["audit"][k] for r in runs])) for k in ("conf", "matched", "ghost", "dup", "true_in_region")}
        de = [r[a].get("det_err") for r in runs]
        if all(de) and de[0].get("p90_within3") is not None:
            x["det_p90_within3"] = float(np.mean([e["p90_within3"] for e in de]))
        out["arms"][a] = x

    def diff(a, b):
        w = int(((S[a] == 1) & (S[b] == 0)).sum()); l = int(((S[a] == 0) & (S[b] == 1)).sum())
        rng = np.random.default_rng(0)
        vals = []
        for _ in range(N_BOOT):
            idx = rng.integers(0, n_ep, n_ep)
            vals.append(S[a][:, idx].mean() - S[b][:, idx].mean())
        lo, hi = np.percentile(vals, [2.5, 97.5])
        return {"value": (cnt[a] - cnt[b]) / n_cell, "ci": [float(lo), float(hi)], "paired": [w, l]}

    G = out["gap"] = diff(REF, M)
    sh = out["shares"] = {"sel": diff(GP, M), "state": diff(TT, GP), "rest": diff(REF, TT), "det": diff(DS, M)}
    v = {"reproduced": G["value"] >= 0.03 and G["ci"][0] > 0}
    v["main"] = [k for k in ("sel", "state", "det", "rest") if sh[k]["value"] >= G["value"] / 2 and sh[k]["ci"][0] > 0]
    if not v["reproduced"]:
        v["reading"] = "这批回合复现不出差距；报告用户再定"
    elif v["main"]:
        v["reading"] = "；".join(NEXT[k] for k in v["main"]) + "；报告用户再定"
    else:
        v["reading"] = "都不到一半：是几项叠在一起；报告用户再定"
    out["verdict"] = v
    (d / "reading.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(f"盘数 {out['n_disks']}，{out['episodes_from']}，{n_cell} 格")
    for a in ARMS:
        x = out["arms"][a]
        au = x.get("audit")
        print(f"  {a:36s} 成功 {x['n_success']:3d} = {x['success']:.3f}  撞上 {x['n_collision']}（盘被跟踪着 {x['collision_hit_tracked']}，没有 {x['collision_hit_untracked']}）"
              f"  超时 {x['n_timeout']}" + (f"  检测 3 米内 p90 {x['det_p90_within3']:.3f}" if "det_p90_within3" in x else "")
              + (f"  每步 已确认 {au['conf']:.2f} 配上 {au['matched']:.2f} 没有真盘 {au['ghost']:.2f} 重复 {au['dup']:.2f} 区域里真盘 {au['true_in_region']:.2f}" if au else "")
              + f"  用时 {x['sec']}")
    print(f"  总差 G = {REF} − M {G['value']:+.3f} [{G['ci'][0]:+.3f}, {G['ci'][1]:+.3f}]  配对 {G['paired'][0]} 比 {G['paired'][1]}")
    for k, name in (("sel", "跟踪取舍 M_gp − M"), ("state", "跟踪状态 M_tt − M_gp"), ("rest", "其余 参照 − M_tt"), ("det", "检测 M_ds − M")):
        x = sh[k]
        print(f"  {name:20s} {x['value']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}]  配对 {x['paired'][0]} 比 {x['paired'][1]}")
    print(f"  复现 {v['reproduced']}；主因 {v['main'] or '无'}")
    print(f"  读法：{v['reading']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
