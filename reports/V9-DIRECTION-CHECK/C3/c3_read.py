"""阶段 C3 小检查读数（BOARD「阶段 C3 细化」，开跑前定）：只读 results.json，不跑模型。

dirchk-c3-explore 100 个回合 × 3 个种子，6 个盘，七个臂。判据（三个种子合起来，按点值）：
  1. 有效：oracle ≥ 0.90；
  2. K3：H = 3 米内真盘步里被已确认、年龄 ≥ 3 步的跟踪覆盖着的占比，M_c180 − M ≥ +0.10；
  3. 不伤成功率：M_c180 − M ≥ −0.02；
  4. 去结构化柱子：M_c180_vpn ≥ 0.95 × M_c180。
区间同 C1-c：按回合整簇重抽样，4000 次，随机种子 0（c1f_read.diff），只作描述。
另一个用法：c3_read.py consist <新目录> <B-I2R2/dev>：一台相机这条路的一致性核对（M、种子 0、逐回合结局）。
用法：c3_read.py <C3 目录>；reading.json 写在同一目录。
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "C1"))

import c1f_read as F  # noqa: E402

M = F.M
REF90, REF180 = "struct90m_lk180_w15", "struct180m_lk180_w15"
MC, MV, MCV = M + "_c180", M + "_vpn", M + "_c180_vpn"
ARMS = ("oracle", REF90, REF180, M, MC, MV, MCV)
READOUT = {"gdir": "t11g-c1", "gcdir": "t11c1b-c1-confirm", "vdir": "t11e1b", "v4dir": "None", "pdir": "a3b", "bdir": "t11c1b-c1"}
N_EP = 100
T5 = HERE.parent / "T5"


def consist(new_dir, ref_dir):
    new, ref = (json.loads((Path(d) / "results.json").read_text()) for d in (new_dir, ref_dir))
    a = new["args"]
    if (a.get("episodes_from"), a.get("arms"), a.get("seeds"), str(a.get("episodes"))) != ("b2-dev", M, "0", "100"):
        raise SystemExit("一致性核对要 b2-dev、只跑 M、种子 0、100 个回合")
    on = next(r for r in new["runs"] if r["seed"] == 0)[M]["outcomes"]
    oref = next(r for r in ref["runs"] if r["seed"] == 0)[M]["outcomes"][:100]
    nd = sum(x != y for x, y in zip(on, oref))
    rep = [line for line in (Path(new_dir) / "log.txt").read_text().splitlines() if "复现" in line]
    print(f"一致性：{M} 种子 0 的 100 个回合与 {ref_dir} 不同的有 {nd} 个；{rep[0] if rep else '没有复现记录'}")
    return 0 if nd == 0 and rep and "逐回合相同" in rep[0] else 1


def main() -> int:
    if sys.argv[1] == "consist":
        return consist(sys.argv[2], sys.argv[3])
    d = Path(sys.argv[1])
    res = json.loads((d / "results.json").read_text())
    a, runs = res["args"], sorted(res["runs"], key=lambda r: r["seed"])
    bad = []
    if a.get("episodes_from") != "c3-explore" or str(a.get("n_disks")) != "6":
        bad.append("要 c3-explore、6 个盘")
    if set(str(a.get("arms")).split(",")) != set(ARMS):
        bad.append("臂要是 " + ",".join(ARMS))
    if any(str(a.get(k)) != v for k, v in READOUT.items()):
        bad.append("读出目录不对")
    if [r["seed"] for r in runs] != [0, 1, 2]:
        bad.append("要三个种子")
    if any(x not in r or len(r[x]["outcomes"]) != N_EP for r in runs for x in ARMS):
        bad.append(f"每个种子每个臂要 {N_EP} 个回合")
    breg = {r["seed"]: r["bnet_sha256"] for r in json.loads((T5 / "t11c1b-c1" / "results.json").read_text())["runs"]}
    preg = {r["seed"]: r["pnet_sha256"] for r in json.loads((T5 / "a3b" / "results.json").read_text())["runs"]}
    if any(r.get("bnet_sha256") != breg[r["seed"]] or r.get("pnet_sha256") != preg[r["seed"]] for r in runs):
        bad.append("连通块网络或柱子网络不是登记的")
    if bad:
        raise SystemExit(f"{d}：" + "；".join(bad))
    S = {x: F.mat(runs, x) for x in ARMS}
    succ = {x: float(S[x].mean()) for x in ARMS}

    def h_aged(x):
        return sum(r[x]["trk_aged_n"] for r in runs) / max(sum(r[x]["near_n"] for r in runs), 1)
    H = {x: h_aged(x) for x in ARMS if x != "oracle"}
    c = {"c1_valid": succ["oracle"] >= 0.90, "c2_k3": H[MC] - H[M] >= 0.10, "c3_noharm": succ[MC] - succ[M] >= -0.02,
         "c4_pillars": succ[MCV] >= 0.95 * succ[MC]}
    c = {k: bool(v) for k, v in c.items()}
    passed = all(c.values())
    if not c["c1_valid"]:
        nxt = "无效：oracle 不到 0.90，报告用户"
    elif passed:
        nxt = "都过：写 C3 预登记稿进登记段（新分区 300 × 3），报告用户"
    else:
        nxt = "；".join(x for x, ok in (("第 2 或第 3 条不过：查接缝与跟踪，走修复循环", c["c2_k3"] and c["c3_noharm"]),
                                         ("第 4 条不过：查位姿误差与地图，走修复循环", c["c4_pillars"])) if not ok) + "；报告用户"

    def stats(x):
        oc = [o for r in runs for o in r[x]["outcomes"]]
        out = {"success": succ[x], "per_seed": [r[x]["outcomes"].count("success") for r in runs],
               "collision": oc.count("collision"), "timeout": oc.count("timeout"),
               "near_vel_err": [r[x]["near_vel_err_median"] for r in runs], "cover3": [r[x].get("cover3") for r in runs],
               "by_age": [r[x].get("by_age") for r in runs], "h_aged": H.get(x)}
        for k in ("pose_err_mean", "pose_fix_per_ep", "audit", "seam"):
            if all(k in r[x] for r in runs):
                out[k] = [r[x][k] for r in runs]
        return out
    v = {"arms": {x: stats(x) for x in ARMS}, "H": H, "criteria": c, "pass": passed, "next": nxt,
         "diffs": {f"{p} − {q}": F.diff(S[p], S[q]) for p, q in ((MC, M), (MCV, MC), (MV, M), (MCV, M), (REF180, REF90), (MC, REF180))},
         "ratio_c4": succ[MCV] / max(succ[MC], 1e-9)}
    (d / "reading.json").write_text(json.dumps(v, ensure_ascii=False, indent=1))
    print("阶段 C3 小检查（dirchk-c3-explore 100 个回合 × 3 个种子，6 个盘）")
    for x in ARMS:
        st = v["arms"][x]
        f3 = lambda z: "—" if z is None else f"{z:.3f}"  # noqa: E731
        print(f"  {x:42s} 成功 {st['success']:.3f}（{' / '.join(map(str, st['per_seed']))}）撞上 {st['collision']} 超时 {st['timeout']}"
              f" 近处速度误差 {' / '.join(f3(z) for z in st['near_vel_err'])} cover3 {' / '.join(f3(z) for z in st['cover3'])}"
              + (f" H {st['h_aged']:.3f}" if st["h_aged"] is not None else "")
              + (f" 位姿误差 {' / '.join(f3(z) for z in st['pose_err_mean'])}" if "pose_err_mean" in st else ""))
        if "seam" in st:
            sm = st["seam"]
            print("      接缝：" + "；".join(f"合并 {z['n_merge']} / {z['steps']} 步，3 米内误差 接缝 {f3(z['err3_seam'])}（{z['n3_seam']}）其余 "
                                         f"{f3(z['err3_rest'])}（{z['n3_rest']}）" for z in sm))
        if "audit" in st and all(st["audit"]):
            au = st["audit"]
            print("      每步跟踪：配上 " + " / ".join(f"{z['matched']:.2f}" for z in au) + "，幽灵 " + " / ".join(f"{z['ghost']:.2f}" for z in au)
                  + "，重复 " + " / ".join(f"{z['dup']:.2f}" for z in au))
    for k, x in v["diffs"].items():
        print(f"  {k:62s} {F.fmt(x)}")
    print(f"  1 有效 oracle {succ['oracle']:.3f} ≥ 0.90 → {c['c1_valid']}")
    print(f"  2 K3 H {H[MC]:.3f} − {H[M]:.3f} = {H[MC] - H[M]:+.3f} ≥ +0.10 → {c['c2_k3']}")
    print(f"  3 不伤 {succ[MC] - succ[M]:+.3f} ≥ −0.02 → {c['c3_noharm']}")
    print(f"  4 柱子 {succ[MCV]:.3f} / {succ[MC]:.3f} = {v['ratio_c4']:.3f} ≥ 0.95 → {c['c4_pillars']}")
    print(f"  {'都过' if passed else '没都过'}；下一步：{nxt}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
