"""阶段 C1-d 第 2b、2c 步的读数（BOARD「阶段 C1-d 第 2 步细化」的判据，开跑前定）：只读 results.json，不跑模型。

用法（仓库根目录）：
    第 2b 步：.venv/bin/python reports/V9-DIRECTION-CHECK/C1/c1f_read.py dev reports/V9-DIRECTION-CHECK/C1/c1c <2b 目录>
    第 2c 步：.venv/bin/python reports/V9-DIRECTION-CHECK/C1/c1f_read.py confirm <12 个盘的目录> <6 个盘的目录>
2c 的 M′ 是结果里唯一的修法臂（M_fx…）。2b 可以有几个修法臂（第三轮：M_fx{X}、M_fxl、M_fx{X}l），各自与 C1-c 的 M 配对：
- 过：增益 ≥ +0.03 且下界 > 0；
- 选：过了的里面增益最大的单项；合起来的（选项串里同时有 X 与 l）也过、而且比过了的最好单项增益再高 ≥ 0.02 时取合起来的；
- 都不过：只有一个修法臂时照第一轮的写法；几个时报告用户。
区间同 C1-c：按回合整簇重抽样，4000 次，随机种子 0。
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

import numpy as np

M = "full_gc_bc_at30_lk180_w15"
REF = "struct90m_lk180_w15"
N_BOOT = 4000


def load(d, arms_needed, mode, n_disks, multi=False):
    res = json.loads((Path(d) / "results.json").read_text())
    runs = sorted(res["runs"], key=lambda r: r["seed"])
    if [r["seed"] for r in runs] != [0, 1, 2]:
        raise SystemExit(f"{d}：要三个种子")
    if res["args"].get("episodes_from") != mode or str(res["args"].get("n_disks")) != str(n_disks):
        raise SystemExit(f"{d}：不是 {mode}、{n_disks} 个盘")
    fx = sorted({a for r in runs for a in r if isinstance(r[a], dict) and a.startswith(M + "_fx")})
    if (not fx if multi else len(fx) != 1) or any(a not in r for a in fx for r in runs):
        raise SystemExit(f"{d}：要{'至少' if multi else '正好'}一个修法臂，三个种子都有")
    for a in arms_needed:
        if any(a not in r for r in runs):
            raise SystemExit(f"{d}：缺 {a}")
    return runs, (fx if multi else fx[0])


def mat(runs, a):
    return np.array([[o == "success" for o in r[a]["outcomes"]] for r in runs], float)


def diff(Sa, Sb):
    n_ep = Sa.shape[1]
    rng = np.random.default_rng(0)
    vals = []
    for _ in range(N_BOOT):
        idx = rng.integers(0, n_ep, n_ep)
        vals.append(Sa[:, idx].mean() - Sb[:, idx].mean())
    lo, hi = np.percentile(vals, [2.5, 97.5])
    return {"value": float(Sa.mean() - Sb.mean()), "ci": [float(lo), float(hi)],
            "per_seed": [int(x) for x in (Sa.sum(1) - Sb.sum(1))],
            "paired": [int(((Sa == 1) & (Sb == 0)).sum()), int(((Sa == 0) & (Sb == 1)).sum())]}


def stats(runs, a):
    oc = [o for r in runs for o in r[a]["outcomes"]]
    hit = [x for r in runs for x in r[a]["coll_hit_tracked"] if x is not None]
    pm = [r[a].get("pred_miss") for r in runs]
    return {"success": oc.count("success") / len(oc), "per_seed": [r[a]["outcomes"].count("success") for r in runs],
            "collision": oc.count("collision"), "hit_tracked": int(sum(hit)), "timeout": oc.count("timeout"),
            "near_vel_err": [r[a]["near_vel_err_median"] for r in runs], "pred_miss": pm}


def show(name, x):
    print(f"  {name:44s} 成功 {x['success']:.3f}（{' / '.join(map(str, x['per_seed']))}）撞上 {x['collision']}（被跟踪着 {x['hit_tracked']}）"
          f" 超时 {x['timeout']} 近处速度误差 " + " / ".join(f"{v:.3f}" for v in x["near_vel_err"])
          + (" 预测偏离率 " + " / ".join(f"{v:.4f}" for v in x["pred_miss"]) if all(v is not None for v in x["pred_miss"]) else ""))


def fmt(x):
    return f"{x['value']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}]  配对 {x['paired'][0]} 比 {x['paired'][1]}  逐种子 {x['per_seed']}"


def dev_multi(cr, runs, fxs, out_dir):
    g = {a: diff(mat(runs, a), mat(cr, M)) for a in fxs}
    ok = {a: bool(g[a]["value"] >= 0.03 and g[a]["ci"][0] > 0) for a in fxs}
    opt = {a: a[len(M) + 3:] for a in fxs}
    combo = [a for a in fxs if opt[a].endswith("l") and len(opt[a]) > 1]
    singles = [a for a in fxs if a not in combo]
    sp = sorted([a for a in singles if ok[a]], key=lambda a: -g[a]["value"])
    pick = sp[0] if sp else None
    for a in combo:
        if ok[a] and (pick is None or g[a]["value"] >= g[pick]["value"] + 0.02):
            pick = a
    v = {"arms_fx": fxs, "gain": g, "pass": ok, "pick": pick,
         "next": f"第 2c 步：新回合确认 {pick}" if pick else "都不过：报告用户",
         "arms": {a: stats(r_, a) for a, r_ in [(M, cr)] + [(a, runs) for a in fxs]}}
    (Path(out_dir) / "reading.json").write_text(json.dumps(v, ensure_ascii=False, indent=1))
    print("第 2b 步（c1-diag 300 × 3，M 取自 C1-c；几个修法臂各自与 M 配对）")
    for a in [M] + fxs:
        show(a, v["arms"][a])
    for a in fxs:
        print(f"  {a[len(M):]:12s} − M {fmt(g[a])}  过（≥ +0.03 且下界 > 0）：{ok[a]}")
    print(f"  选：{pick or '无'}；下一步：{v['next']}")
    return 0


def main() -> int:
    mode = sys.argv[1]
    if mode == "dev":
        c1c = json.loads((Path(sys.argv[2]) / "results.json").read_text())
        cr = sorted(c1c["runs"], key=lambda r: r["seed"])
        runs, fxs = load(sys.argv[3], [], "c1-diag", 12, multi=True)
        if any(len(runs[0][a]["outcomes"]) != len(cr[0][M]["outcomes"]) for a in fxs):
            raise SystemExit("回合数与 C1-c 不同")
        if len(fxs) > 1:
            return dev_multi(cr, runs, fxs, sys.argv[3])
        fx = fxs[0]
        d = diff(mat(runs, fx), mat(cr, M))
        v = {"arm": fx, "gain": d, "pass": bool(d["value"] >= 0.03 and d["ci"][0] > 0),
             "arms": {M: stats(cr, M), fx: stats(runs, fx)}}
        v["next"] = f"第 2c 步：新回合确认 {fx}" if v["pass"] else "不过：取离线排名的下一个够格修法回到 2b（最多再试两次，之后报告用户）"
        (Path(sys.argv[3]) / "reading.json").write_text(json.dumps(v, ensure_ascii=False, indent=1))
        print(f"第 2b 步（c1-diag 300 × 3，M 取自 C1-c）")
        show(M, v["arms"][M]); show(fx, v["arms"][fx])
        print(f"  M′ − M {fmt(d)}")
        print(f"  过（≥ +0.03 且下界 > 0）：{v['pass']}；下一步：{v['next']}")
        return 0
    if mode != "confirm":
        raise SystemExit("模式是 dev 或 confirm")
    r12, fx = load(sys.argv[2], [REF, M], "c1-fix", 12)
    r6, fx6 = load(sys.argv[3], [M], "c1-fix6", 6)
    if fx6 != fx:
        raise SystemExit("12 个盘和 6 个盘的修法臂不同")
    g12, g6, gap = diff(mat(r12, fx), mat(r12, M)), diff(mat(r6, fx), mat(r6, M)), diff(mat(r12, REF), mat(r12, fx))
    gap0 = diff(mat(r12, REF), mat(r12, M))
    c1 = bool(g12["value"] >= 0.03 and g12["ci"][0] > 0 and sum(x > 0 for x in g12["per_seed"]) >= 2)
    c2 = bool(g6["value"] >= -0.02)
    v = {"arm": fx, "gain12": g12, "gain6": g6, "gap_ref_minus_fix": gap, "gap_ref_minus_M": gap0, "c1": c1, "c2": c2, "pass": c1 and c2,
         "gap_closed": bool(gap["value"] <= 0.02),
         "arms12": {a: stats(r12, a) for a in (REF, M, fx)}, "arms6": {a: stats(r6, a) for a in (M, fx)}}
    v["next"] = "成立：报告用户" if v["pass"] else "不成立：按规矩 5 回到 2a，换下一个修法"
    (Path(sys.argv[2]) / "reading.json").write_text(json.dumps(v, ensure_ascii=False, indent=1))
    print("第 2c 步（新回合 dirchk-c1-fix 12 个盘、dirchk-c1-fix-n6 6 个盘，各 300 × 3）")
    for a in (REF, M, fx):
        show(f"12 盘 {a}", v["arms12"][a])
    for a in (M, fx):
        show(f"6 盘 {a}", v["arms6"][a])
    print(f"  1 12 个盘 M′ − M {fmt(g12)} → {c1}")
    print(f"  2 6 个盘 M′ − M {fmt(g6)} → {c2}")
    print(f"  另报 参照 − M′ {fmt(gap)}（≤ 0.02 算收口：{v['gap_closed']}）；参照 − M {fmt(gap0)}")
    print(f"  {'成立' if v['pass'] else '不成立'}；下一步：{v['next']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
