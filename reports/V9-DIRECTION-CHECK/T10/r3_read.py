"""修复 R3 诊断（方向验证板「修复 R3 细化」）的读数：目标附近位姿误差的长尾，主要来自被真柱子挡住（_bk），
还是来自自建地图的误差（_mp）。新臂都带 R2 的自适应容差 _at30，在 `dirchk-r1-eval` 上与 R1（full_gc、full_gc_tp、struct90m）、
R2 诊断（full_gc_at30、full_gc_tp_r40t）逐回合配对。区间按回合整簇重抽样（三个种子的同一回合一起抽），4000 次，随机种子 0。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/r3_read.py --r1 reports/V9-DIRECTION-CHECK/T10/r1-gap/results.json \
        --r2 reports/V9-DIRECTION-CHECK/T10/r2-diag/results.json --r3 reports/V9-DIRECTION-CHECK/T10/r3-diag/results.json \
        --out reports/V9-DIRECTION-CHECK/T10/r3-diag/reading.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

N_BOOT, BOOT_SEED = 4000, 0
BK, MP, MB = "full_gc_bk_at30", "full_gc_mp_at30", "full_gc_mp_bk_at30"
FG3 = "full_gc@r3"                                          # R3 重跑的 full_gc（带记录），应与 R1 的逐回合相同
SRC = {"B": BK, "M": MP, "MB": MB}
NAMES = {"B": "被挡", "M": "自建地图的误差", "MB": "两项合起来"}


def load(path, arms, rename=None):
    runs = {r["seed"]: r for r in json.loads(Path(path).read_text())["runs"]}
    rename = rename or {}
    m = {rename.get(a, a): np.array([[o == "success" for o in runs[s][a]["outcomes"]] for s in sorted(runs)], float) for a in arms}
    return runs, m


def boot(f, m, n):
    rng = np.random.default_rng(BOOT_SEED)
    v = []
    for _ in range(N_BOOT):
        i = rng.integers(0, n, n)
        v.append(f({k: x[:, i] for k, x in m.items()}))
    lo, hi = np.percentile(v, [2.5, 97.5])
    return float(lo), float(hi)


def unblocked_check(r_bk, arm_bk, r_ref, arm_ref, seeds):
    """_bk 只在被挡那一步起作用：带 _bk 的臂一次没被挡的回合，与去掉 _bk 的臂逐步相同，结局必须相同。"""
    out = {}
    for s in seeds:
        u = [i for i, e in enumerate(r_bk[s][arm_bk]["ep_end"]) if e[3] == 0]
        out[s] = {"n_unblocked": len(u), "mismatch": [i for i in u if r_bk[s][arm_bk]["outcomes"][i] != r_ref[s][arm_ref]["outcomes"][i]]}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--r1", type=Path, required=True)
    ap.add_argument("--r2", type=Path, required=True)
    ap.add_argument("--r3", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    r1, m1 = load(args.r1, ["struct90m", "full_gc", "full_gc_tp"])
    r2, m2 = load(args.r2, ["full_gc_at30", "full_gc_tp_r40t"])
    r3, m3 = load(args.r3, ["full_gc", BK, MP, MB], {"full_gc": FG3})
    if not (sorted(r1) == sorted(r2) == sorted(r3)):
        raise RuntimeError("种子不同")
    seeds = sorted(r1)
    m = m1 | m2 | m3
    n = m["full_gc"].shape[1]
    if any(x.shape != m["full_gc"].shape for x in m.values()):
        raise RuntimeError("回合数不一致")
    out = {}
    same = {s: r3[s]["full_gc"]["outcomes"] == r1[s]["full_gc"]["outcomes"] for s in seeds}
    out["fg_equals_r1"] = same
    out["bk_vs_at30_unblocked"] = unblocked_check(r3, BK, r2, "full_gc_at30", seeds)
    out["mb_vs_mp_unblocked"] = unblocked_check(r3, MB, r3, MP, seeds)
    ok = all(same.values()) and not any(x["mismatch"] for c in ("bk_vs_at30_unblocked", "mb_vs_mp_unblocked") for x in out[c].values())
    s_ = {a: float(x.mean()) for a, x in m.items()}
    src = {"struct90m": r1, "full_gc": r1, "full_gc_tp": r1, "full_gc_at30": r2, "full_gc_tp_r40t": r2, FG3: r3, BK: r3, MP: r3, MB: r3}
    key = {FG3: "full_gc"}
    fail = {a: {k: float(np.mean([src[a][q][key.get(a, a)][k] for q in seeds])) for k in ("collision", "timeout")} for a in m}

    def diff(a, b):
        w = int(((m[a] == 1) & (m[b] == 0)).sum()); l_ = int(((m[a] == 0) & (m[b] == 1)).sum())
        return {"a": a, "b": b, "value": s_[a] - s_[b], "ci": boot(lambda q: q[a].mean() - q[b].mean(), m, n), "paired": [w, l_],
                "timeout_delta": fail[a]["timeout"] - fail[b]["timeout"]}

    out |= {"success": s_, "fail": fail, "gap": s_["struct90m"] - s_["full_gc"]}
    out["pose_tol_total"] = diff("full_gc_tp_r40t", "full_gc")
    half = 0.5 * out["pose_tol_total"]["value"]
    out["half_pose_tol"] = half
    out["items"] = {}
    for k, a in SRC.items():
        x = diff(a, "full_gc")
        x["main"] = bool(x["value"] >= half and x["ci"][0] > 0)
        out["items"][k] = x
    out["report"] = {"bk_vs_at30": diff(BK, "full_gc_at30"), "mp_vs_at30": diff(MP, "full_gc_at30"),
                     "tp40_vs_MB": diff("full_gc_tp_r40t", MB)}
    out["blk"] = {a: [r3[q][key.get(a, a)].get("blk") for q in seeds] for a in (FG3, BK, MP, MB)}
    out["pose_cal"] = {a: [r3[q][key.get(a, a)].get("pose_cal") for q in seeds] for a in (FG3, BK, MP, MB)}
    eb = np.array([[e[3] for e in r3[q]["full_gc"]["ep_end"]] for q in seeds])
    out["by_blocks"] = {lab: {"n": int(sel.sum()), **{a: (float(m[a][sel].mean()) if sel.any() else None)
                                                       for a in ("struct90m", "full_gc", "full_gc_at30", BK, MP, MB)}}
                        for lab, sel in (("0", eb == 0), ("1+", eb >= 1))}
    it = out["items"]
    if not ok:
        reading = "核对没过：R3 的 full_gc 与 R1 不是逐回合相同，或没被挡的回合上带 _bk 的臂结局不同；先找原因，这次读数作废"
    elif it["M"]["main"] and it["B"]["main"]:
        reading = "被挡、自建地图的误差单独都到位姿连同容差的一半：两项都修，先修地图（细化柱子位置或位姿与柱子联合滤波），再处理被挡"
    elif it["M"]["main"]:
        reading = "自建地图的误差是主要来源：下一步改地图估计（细化柱子位置或位姿与柱子联合滤波），让 P 准、误差小，再在新回合上确认"
    elif it["B"]["main"]:
        reading = "被挡是主要来源：下一步只用已有的观测处理被挡（新息检验发现被挡就退回或放大 P），再在新回合上确认"
    elif it["MB"]["main"]:
        reading = "单项都不到一半，两项合起来才到：叠加，两项都修"
    else:
        reading = "两项合起来也不到位姿连同容差的一半：估计位姿下这份差距拆不出主要来源，报告用户再定"
    out["reading"] = reading
    fmt = lambda x: f"{x['value']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}]，配对 {x['paired'][0]} 比 {x['paired'][1]}，超时 {x['timeout_delta']:+.3f}"  # noqa: E731
    print("R3 的 full_gc 与 R1 逐回合相同：" + "，".join(f"种子 {q} {'是' if v else '否'}" for q, v in same.items()))
    for c, lab in (("bk_vs_at30_unblocked", f"{BK} 对 full_gc_at30"), ("mb_vs_mp_unblocked", f"{MB} 对 {MP}")):
        print(f"没被挡的回合上 {lab} 结局相同：" + "，".join(
            f"种子 {q} {x['n_unblocked']} 个、不同 {len(x['mismatch'])}" for q, x in out[c].items()))
    print(f"总差距 struct90m − full_gc {out['gap']:+.3f}；位姿连同容差 {fmt(out['pose_tol_total'])}，一半 {half:.3f}")
    for k, x in it.items():
        print(f"  {NAMES[k]} {x['a']} − full_gc：{fmt(x)}" + ("　← 主要来源" if x["main"] else ""))
    for k, x in out["report"].items():
        print(f"  （只报告）{x['a']} − {x['b']}：{fmt(x)}")
    for lab, x in out["by_blocks"].items():
        if x["n"]:
            print(f"  full_gc 被挡 {lab} 次的回合（{x['n']}）：" + "，".join(f"{a} {x[a]:.3f}" for a in
                                                                         ("struct90m", "full_gc", "full_gc_at30", BK, MP, MB)))
    for a in m:
        print(f"  {a}：成功 {s_[a]:.3f} 撞上 {fail[a]['collision']:.3f} 超时 {fail[a]['timeout']:.3f}")
    print("读法 →", reading)
    if args.out:
        args.out.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
