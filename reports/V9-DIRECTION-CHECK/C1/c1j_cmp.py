"""阶段 C1-b 新链重查的另报（BOARD「阶段 C1-b 新链重查」，开跑前定）：只读 results.json，不跑模型。

读法本身由 c1b_read.py 原样算；这里只做核对和描述：
- 核对：新目录的参数照 C1-b，只换检测链（--gcdir t11c1b-c1-confirm --bdir t11c1b-c1），连通块哈希与 T5/t11c1b-c1 登记的相同；
- 一致性：oracle、struct90m_lk180_w15 不用视觉检测，逐回合结局应与 C1-b 相同（不当门）；
- 检测链有关的三个臂新链 − C1-b 的逐回合配对差（区间同 C1-c：按回合整簇重抽样，4000 次，随机种子 0）；
- 两次的读法与反事实 10 步误差中位并排。
用法：c1j_cmp.py <C1-b 目录> <新链目录>；compare.json 写在新链目录。
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import c1f_read as F  # noqa: E402

M = F.M
ARMS = ("oracle", "struct90m_lk180_w15", M, M + "_prior", M + "_phys")
NO_DET = ARMS[:2]
BDIR, GC_NEW, GC_OLD = "t11c1b-c1", "t11c1b-c1-confirm", "t11g-c1-confirm"
SAME = ("episodes_from", "n_disks", "seeds", "arms", "episodes", "samples", "steps", "n_train_self", "n_cal", "vdir", "gdir", "v4dir", "pdir")


def main() -> int:
    od, nd = Path(sys.argv[1]), Path(sys.argv[2])
    old, new = (json.loads((d / "results.json").read_text()) for d in (od, nd))
    ro, rn = (sorted(x["runs"], key=lambda r: r["seed"]) for x in (old, new))
    ao, an = old["args"], new["args"]
    bad = [k for k in SAME if str(ao.get(k)) != str(an.get(k))]
    if bad:
        raise SystemExit("参数与 C1-b 不同：" + "、".join(bad))
    if (ao.get("gcdir"), str(ao.get("bdir"))) != (GC_OLD, "None") or (an.get("gcdir"), an.get("bdir")) != (GC_NEW, BDIR):
        raise SystemExit(f"检测链不对：C1-b 要 --gcdir {GC_OLD}、不换连通块；新链要 --gcdir {GC_NEW} --bdir {BDIR}")
    if an.get("episodes_from") != "c1-explore" or str(an.get("n_disks")) != "12" or set(str(an.get("arms")).split(",")) != set(ARMS):
        raise SystemExit("要 c1-explore、12 个盘、C1-b 的五个臂")
    if [r["seed"] for r in ro] != [0, 1, 2] or [r["seed"] for r in rn] != [0, 1, 2]:
        raise SystemExit("要三个种子")
    if any(a not in r for rs in (ro, rn) for r in rs for a in ARMS):
        raise SystemExit("结果里缺臂")
    if any(len(r[a]["outcomes"]) != 100 for rs in (ro, rn) for r in rs for a in ARMS):
        raise SystemExit("每个种子要 100 个回合")
    reg = {r["seed"]: r["bnet_sha256"] for r in json.loads((HERE.parent / "T5" / BDIR / "results.json").read_text())["runs"]}
    if any(r.get("bdir") != BDIR or r.get("bnet_sha256") != reg[r["seed"]] for r in rn) or any("bdir" in r for r in ro):
        raise SystemExit(f"连通块网络不对：新链要是登记的 {BDIR}，C1-b 不该换")
    same = {a: {"n_diff": int(sum(x != y for r, q in zip(ro, rn) for x, y in zip(r[a]["outcomes"], q[a]["outcomes"])))}
            for a in NO_DET}
    for a in NO_DET:
        same[a]["identical"] = same[a]["n_diff"] == 0
    delta = {a: F.diff(F.mat(rn, a), F.mat(ro, a)) for a in ARMS[2:]}
    rd = {k: json.loads((d / "reading.json").read_text()) for k, d in (("old", od), ("new", nd))}
    side = {k: {"arms": {a: {f: x["arms"][a][f] for f in ("n_success", "success", "collision", "timeout", "near_vel_err")} | (
                {"det": x["arms"][a]["det"]} if "det" in x["arms"][a] else {}) for a in ARMS},
                "learned_minus_prior": x["learned_minus_prior"], "phys_minus_prior": x["phys_minus_prior"],
                "phys_minus_learned": x["phys_minus_learned"], "main_over_struct": x["main_over_struct"],
                "cf_disk_share": x["cf_disk_share"], "cf": x["cf"], "verdict": x["verdict"]} for k, x in rd.items()}
    out = {"consistency": same, "new_minus_old": delta, "side_by_side": side}
    (nd / "compare.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print("阶段 C1-b 新链重查：dirchk-c1-explore 100 个回合 × 3 个种子，12 个盘；新链与 C1-b 逐回合配对")
    for a in NO_DET:
        print(f"  一致性 {a:38s} 与 C1-b 不同的回合 {same[a]['n_diff']} → {'相同' if same[a]['identical'] else '不同，要查'}")
    print("  臂（C1-b → 新链）：")
    for a in ARMS:
        o, n = side["old"]["arms"][a], side["new"]["arms"][a]
        f3 = lambda v: "—" if v is None else f"{v:.3f}"  # noqa: E731
        print(f"    {a:38s} 成功 {o['n_success']} → {n['n_success']}  撞上 {o['collision']:.3f} → {n['collision']:.3f}"
              f"  超时 {o['timeout']:.3f} → {n['timeout']:.3f}  近处速度误差 {f3(o['near_vel_err'])} → {f3(n['near_vel_err'])}"
              + (f"  检测 3 米内 p90 {o['det']['p90_within3']:.3f} → {n['det']['p90_within3']:.3f}，跳动中位 {o['det']['jitter_median']:.2f} → {n['det']['jitter_median']:.2f}"
                 if "det" in o and "det" in n else ""))
    for a, x in delta.items():
        print(f"  新链 − C1-b {a:38s} {F.fmt(x)}")
    for k in ("learned_minus_prior", "phys_minus_prior", "phys_minus_learned"):
        o, n = side["old"][k], side["new"][k]
        print(f"  {k:20s} C1-b {o['value']:+.3f} [{o['ci'][0]:+.3f}, {o['ci'][1]:+.3f}] {o['paired'][0]} 比 {o['paired'][1]}"
              f"  →  新链 {n['value']:+.3f} [{n['ci'][0]:+.3f}, {n['ci'][1]:+.3f}] {n['paired'][0]} 比 {n['paired'][1]}")
    print(f"  M / struct90m_lk180_w15 {side['old']['main_over_struct']:.3f} → {side['new']['main_over_struct']:.3f}；"
          f"反事实盘盘碰撞占比 {side['old']['cf_disk_share']:.3f} → {side['new']['cf_disk_share']:.3f}")
    for k in sorted(set(side["old"]["cf"]) | set(side["new"]["cf"])):
        o, n = side["old"]["cf"].get(k), side["new"]["cf"].get(k)
        print(f"  反事实 {k:20s} 10 步误差中位 {o['median_mean'] if o else float('nan'):.3f} → {n['median_mean'] if n else float('nan'):.3f}")
    print(f"  读法：C1-b「{side['old']['verdict']['reading']}」→ 新链「{side['new']['verdict']['reading']}」")
    return 0


if __name__ == "__main__":
    sys.exit(main())
