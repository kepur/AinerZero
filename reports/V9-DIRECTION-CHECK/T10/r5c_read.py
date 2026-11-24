"""修复 R5-c 诊断（方向验证板「修复 R5-c 细化」）的读数：多余的跟踪（重复的、没有真盘的）用自己看得到的量能不能分出来。
回合同 R5-b 的子集（`dirchk-r3-eval` 每种子 200 个），只跑 full_gc_bc_at30 加 --feat；每步规划前每条已确认跟踪一行（t11e2.FEAT_COLS）。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/r5c_read.py --r4 reports/V9-DIRECTION-CHECK/T10/r4-confirm/results.json \
        --r5c reports/V9-DIRECTION-CHECK/T10/r5c-feat --out reports/V9-DIRECTION-CHECK/T10/r5c-feat/reading.json
"""
from __future__ import annotations

import argparse
import itertools
import json
from pathlib import Path

import numpy as np

BC = "full_gc_bc_at30"
SAFE = 0.85                       # SAFE_MAIN：rel 小于它的跟踪可能挡到某个候选
MAX_RM_MATCHED = 0.05             # 去掉相关的配上跟踪步不超过 5%
HALF = 0.5
RULES = {}                        # 名字 → 条件（列名 → 数组），规划不看满足条件的已确认跟踪
for K in (2, 3, 5, 8, 12, 20, 30):
    RULES[f"A_{K}"] = (lambda K: lambda c: c["since"] >= K)(K)
for f in (0.25, 0.5, 0.75):
    RULES[f"V_{f}"] = (lambda f: lambda c: (c["since"] >= 3) & (c["frac"] >= f))(f)
for s in (0.2, 0.3, 0.5, 0.8):
    RULES[f"S_{s}"] = (lambda s: lambda c: c["spread"] >= s)(s)
for n in (2, 3, 4):
    RULES[f"N_{n}"] = (lambda n: lambda c: (c["hits"] <= n) & (c["since"] >= 1))(n)
SINCE_BINS = ((0, 0), (1, 2), (3, 7), (8, 19), (20, 10 ** 9))


def rates(mask, rel_extra, rel_matched):
    return float(mask[rel_extra].mean()) if rel_extra.any() else 0.0, float(mask[rel_matched].mean()) if rel_matched.any() else 0.0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--r4", type=Path, required=True)
    ap.add_argument("--r5c", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    r4 = {r["seed"]: r for r in json.loads(args.r4.read_text())["runs"]}
    d = json.loads((args.r5c / "results.json").read_text())
    if d["args"]["episodes_from"] != "r3":
        raise RuntimeError("不是 dirchk-r3-eval")
    runs = {r["seed"]: r for r in d["runs"]}
    out = {"check": {}}
    ok = True
    for s, r in runs.items():                                # 核对：结局与 R4 确认段逐回合相同
        bad = sum(r[BC]["outcomes"][k] != r4[s][BC]["outcomes"][i] for k, i in enumerate(r["subset"]))
        out["check"][str(s)] = int(bad)
        ok &= bad == 0
    out["check_ok"] = bool(ok)
    z = np.load(args.r5c / "feats.npz")
    cols = [str(x) for x in z["cols"]]
    data = z["data"]
    if [str(a) for a in z["arms"]][int(data[0, cols.index("arm")])] != BC or len(set(data[:, cols.index("arm")])) != 1:
        raise RuntimeError("feats.npz 不只是 full_gc_bc_at30")
    c = {k: data[:, q] for q, k in enumerate(cols)}
    rel = c["rel"] < SAFE
    extra, matched = c["lab"] >= 1, c["lab"] == 0
    rel_extra, rel_matched = rel & extra, rel & matched
    out["n_rows"] = int(len(data))
    out["n"] = {"relevant": int(rel.sum()), "relevant_extra": int(rel_extra.sum()), "relevant_matched": int(rel_matched.sum()),
                "extra_all": int(extra.sum()), "matched_all": int(matched.sum()),
                "relevant_dup": int((rel & (c["lab"] == 1)).sum()), "relevant_ghost": int((rel & (c["lab"] == 2)).sum())}
    false_born = (c["born_true"] == 0) & (c["ever"] == 0)
    comp = {}                                                 # 组成（只报告）
    for name, sel in (("relevant_extra", rel_extra), ("all_extra", extra), ("relevant_matched", rel_matched)):
        n = max(int(sel.sum()), 1)
        comp[name] = {"false_born": float((sel & false_born).sum() / n), "stale": float((sel & ~false_born).sum() / n),
                      "in_region": float((sel & (c["inreg"] == 1)).sum() / n),
                      "since": {f"{lo}-{hi if hi < 10 ** 9 else ''}": float((sel & (c["since"] >= lo) & (c["since"] <= hi)).sum() / n)
                                for lo, hi in SINCE_BINS},
                      "since_q": [float(x) for x in np.percentile(c["since"][sel], [25, 50, 75, 90])] if sel.any() else None,
                      "spread_q": [float(x) for x in np.percentile(c["spread"][sel], [25, 50, 75, 90])] if sel.any() else None,
                      "hits_q": [float(x) for x in np.percentile(c["hits"][sel], [25, 50, 75, 90])] if sel.any() else None}
    out["composition"] = comp
    single = {}
    masks = {}
    for name, f in RULES.items():
        m = f(c)
        masks[name] = m
        re_, rm_ = rates(m, rel_extra, rel_matched)
        per_seed = {}
        for s in sorted(runs):
            q = c["seed"] == s
            per_seed[str(s)] = rates(m, rel_extra & q, rel_matched & q)
        single[name] = {"rm_extra": re_, "rm_matched": rm_, "eligible": rm_ <= MAX_RM_MATCHED, "per_seed": per_seed,
                        "rm_extra_all": float(m[extra].mean()), "rm_matched_all": float(m[matched].mean())}
    out["single"] = single
    elig = [k for k, v in single.items() if v["eligible"]]
    order = list(RULES)
    best = max(elig, key=lambda k: (single[k]["rm_extra"], -single[k]["rm_matched"], -order.index(k)), default=None)
    chosen, pair = None, None
    if best is not None and single[best]["rm_extra"] >= HALF:
        chosen = {"rule": best, **{k: single[best][k] for k in ("rm_extra", "rm_matched", "per_seed")}}
    else:
        pairs = []
        for a, b in itertools.combinations(elig, 2):
            m = masks[a] | masks[b]
            re_, rm_ = rates(m, rel_extra, rel_matched)
            if rm_ <= MAX_RM_MATCHED:
                pairs.append((re_, -rm_, a, b))
        if pairs:
            re_, nrm, a, b = max(pairs, key=lambda x: (x[0], x[1], -order.index(x[2]), -order.index(x[3])))
            pair = {"rule": f"{a} 或 {b}", "rm_extra": re_, "rm_matched": -nrm}
            if re_ >= HALF:
                m = masks[a] | masks[b]
                pair["per_seed"] = {str(s): rates(m, rel_extra & (c["seed"] == s), rel_matched & (c["seed"] == s)) for s in sorted(runs)}
                chosen = pair
    out["best_single"] = best
    out["best_pair"] = pair
    out["chosen"] = chosen
    if not ok:
        reading = "核对没过：结局与 R4 确认段不是逐回合相同；先找原因，这次读数作废"
    elif chosen is not None:
        reading = (f"选出的规则 {chosen['rule']} 去掉相关的多余跟踪步 {chosen['rm_extra']:.2f}、配上的 {chosen['rm_matched']:.3f}："
                   "修复 R6 用这条规则，先在 T11d-2 的回合上冒烟，再到新回合 `dirchk-r4-eval` 确认；R6 的判据另写")
    else:
        reading = "不到一半：自己看得到的量分不开多余的跟踪，报告用户再定"
    out["reading"] = reading
    print("核对（结局对 R4 确认段，不同的回合数）：" + "，".join(f"种子 {k} {v}" for k, v in out["check"].items()))
    print("跟踪步：" + "，".join(f"{k} {v}" for k, v in out["n"].items()))
    for name, x in comp.items():
        print(f"  组成 {name}：假出生 {x['false_born']:.2f}，过时 {x['stale']:.2f}，均值在区域里 {x['in_region']:.2f}；since "
              + "，".join(f"{k} {v:.2f}" for k, v in x["since"].items()) + f"；since 四分位 {x['since_q']}，散布 {x['spread_q']}，命中 {x['hits_q']}")
    for name, x in single.items():
        print(f"  {name}：去掉相关的多余 {x['rm_extra']:.3f}、配上 {x['rm_matched']:.3f}" + ("" if x["eligible"] else "（超 5%）")
              + "；各种子 " + "；".join(f"{s} {a:.2f}/{b:.3f}" for s, (a, b) in x["per_seed"].items()))
    if pair:
        print(f"  两条的「或」最好：{pair['rule']}，去掉相关的多余 {pair['rm_extra']:.3f}、配上 {pair['rm_matched']:.3f}")
    print("读法 →", reading)
    if args.out:
        args.out.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
