"""阶段 C1-e 第 2c 步读数（BOARD「阶段 C1-e 第 2c 步」，开跑前定）：新回合确认。只读 results.json，不跑模型。

四个目录，各 300 个回合 × 3 个种子，旧链与新链在同一批回合上逐回合配对：
- 12old：dirchk-c1-fix（12 个盘），参照 struct90m_lk180_w15 与 M，旧链（T11c-1b + T11g-c1，--gcdir t11g-c1-confirm）；
- 12new：同一批回合，只跑 M，新链（--bdir t11c1b-c1 --gcdir t11c1b-c1-confirm）；
- 6old：dirchk-c1-fix-n6（6 个盘），M，阶段 B 重做的读出（T11c-1b + T11g-b，--gcdir t11g3）；
- 6new：同一批回合，M，新链（--gdir t11g-c1 --gcdir t11c1b-c1-confirm --bdir t11c1b-c1），6 个盘的训练与校准照阶段 B 重做。
成立（两条都要）：
  1. 12 个盘 新 − 旧 ≥ +0.03，区间下界 > 0，三个种子里至少两个为正；
  2. 6 个盘 新 − 旧 ≥ −0.02（点估计）。
另报：参照 − 新（≤ 0.02 算差距收口）、参照 − 旧、逐种子差、配对胜负、撞上（其中前一步被跟踪着）、近处速度误差、预测偏离率、每步配上 / 幽灵 / 重复跟踪。
区间同 C1-c：按回合整簇重抽样，4000 次，随机种子 0（c1f_read.diff）。
用法：c1i_read.py <12old> <12new> <6old> <6new>；reading.json 写在 12new 目录。
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import c1f_read as F  # noqa: E402

M, REF = F.M, F.REF
BDIR, GC_NEW = "t11c1b-c1", "t11c1b-c1-confirm"
N_EP = 300
SPEC = {   # 回合来源、盘数、(gdir, gcdir, bdir)、臂
    "12old": ("c1-fix", "12", ("t11g-c1", "t11g-c1-confirm", None), {REF, M}),
    "12new": ("c1-fix", "12", ("t11g-c1", GC_NEW, BDIR), {M}),
    "6old": ("c1-fix6", "6", ("t11g-b", "t11g3", None), {M}),
    "6new": ("c1-fix6", "6", ("t11g-c1", GC_NEW, BDIR), {M}),
}


def load(d, key):
    res = json.loads((Path(d) / "results.json").read_text())
    runs = sorted(res["runs"], key=lambda r: r["seed"])
    a = res["args"]
    mode, nd, (gd, gc, bd), arms = SPEC[key]
    bad = []
    if [r["seed"] for r in runs] != [0, 1, 2]:
        bad.append("要三个种子")
    if a.get("episodes_from") != mode or str(a.get("n_disks")) != nd:
        bad.append(f"要 {mode}、{nd} 个盘")
    if (a.get("gdir"), a.get("gcdir"), str(a.get("bdir"))) != (gd, gc, str(bd)):
        bad.append(f"读出要是 --gdir {gd} --gcdir {gc} --bdir {bd}")
    if set(str(a.get("arms")).split(",")) != arms:
        bad.append("臂要是 " + ",".join(sorted(arms)))
    if any(x not in r for r in runs for x in arms):
        bad.append("结果里缺臂")
    elif any(len(r[x]["outcomes"]) != N_EP for r in runs for x in arms):
        bad.append(f"每个种子要 {N_EP} 个回合")
    if bd is None and any("bdir" in r for r in runs):
        bad.append("旧链不该换连通块网络")
    if bd is not None:
        reg = {r["seed"]: r["bnet_sha256"] for r in json.loads((HERE.parent / "T5" / bd / "results.json").read_text())["runs"]}
        if any(r.get("bdir") != bd or r.get("bnet_sha256") != reg[r["seed"]] for r in runs):
            bad.append(f"连通块网络不是登记的 {bd}")
    if bad:
        raise SystemExit(f"{d}（{key}）：" + "；".join(bad))
    return runs


def main() -> int:
    o12, n12, o6, n6 = (load(d, k) for d, k in zip(sys.argv[1:5], SPEC))
    g12 = F.diff(F.mat(n12, M), F.mat(o12, M))
    g6 = F.diff(F.mat(n6, M), F.mat(o6, M))
    gap = F.diff(F.mat(o12, REF), F.mat(n12, M))
    gap0 = F.diff(F.mat(o12, REF), F.mat(o12, M))
    c1 = bool(g12["value"] >= 0.03 and g12["ci"][0] > 0 and sum(x > 0 for x in g12["per_seed"]) >= 2)
    c2 = bool(g6["value"] >= -0.02)
    v = {"gain12": g12, "gain6": g6, "gap_ref_minus_new": gap, "gap_ref_minus_old": gap0, "c1": c1, "c2": c2, "pass": c1 and c2,
         "gap_closed": bool(gap["value"] <= 0.02),
         "arms12": {"ref": F.stats(o12, REF), "old": F.stats(o12, M), "new": F.stats(n12, M)},
         "arms6": {"old": F.stats(o6, M), "new": F.stats(n6, M)},
         "audit": {k: [r[M].get("audit") for r in rs] for k, rs in (("12old", o12), ("12new", n12), ("6old", o6), ("6new", n6))}}
    v["next"] = ("成立：报告用户（检测链换成 T11c-1b-c1 + T11g-c1）" if v["pass"] else
                 "不成立：报告用户（附解码时跨块合并的候选；第 2 条不过时另附拆分：只换回归网络的 6 个盘回路）")
    (Path(sys.argv[2]) / "reading.json").write_text(json.dumps(v, ensure_ascii=False, indent=1))
    print("阶段 C1-e 第 2c 步（新回合 dirchk-c1-fix 12 个盘、dirchk-c1-fix-n6 6 个盘，各 300 × 3；新旧检测链逐回合配对）")
    F.show(f"12 盘 {REF}", v["arms12"]["ref"])
    F.show("12 盘 M 旧链", v["arms12"]["old"])
    F.show("12 盘 M 新链", v["arms12"]["new"])
    F.show("6 盘 M 旧（阶段 B 重做）", v["arms6"]["old"])
    F.show("6 盘 M 新链", v["arms6"]["new"])
    print(f"  1 12 个盘 新 − 旧 {F.fmt(g12)} → {c1}")
    print(f"  2 6 个盘 新 − 旧 {F.fmt(g6)} → {c2}")
    print(f"  另报 参照 − 新 {F.fmt(gap)}（≤ 0.02 算收口：{v['gap_closed']}）；参照 − 旧 {F.fmt(gap0)}")
    for k, au in v["audit"].items():
        if all(au):
            print(f"  每步跟踪（{k}，逐种子）：配上 " + " / ".join(f"{x['matched']:.2f}" for x in au)
                  + "，幽灵 " + " / ".join(f"{x['ghost']:.2f}" for x in au) + "，重复 " + " / ".join(f"{x['dup']:.2f}" for x in au))
    print(f"  {'成立' if v['pass'] else '不成立'}；下一步：{v['next']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
