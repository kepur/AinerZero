"""阶段 C1-d 第 2a 步的读数（BOARD「阶段 C1-d 第 2 步细化」的选法，开跑前定）：只读 results.json，不跑模型。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/C1/c1e_read.py reports/V9-DIRECTION-CHECK/C1/c1c reports/V9-DIRECTION-CHECK/C1/c1e [更多回放目录 …]
第一个目录是 C1-c（核对 M 的逐回合结局）；之后的回放目录可以有几个（合起来那一轮另跑），各目录的 base 要逐回合相同。
第四轮（回放里有 base:ls 列）另读上限：base:ls、base:lsp 与 base:matched 比的相对降，取大的（BOARD「阶段 C1-d 第 2a 步第四轮」）。
第五轮（候选里有 ROUND5 的）：w… 各自收回了上限的几成（相对降 / 上限），没有够格的就报告用户（BOARD「阶段 C1-d 第 2a 步第五轮」）。
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

import numpy as np

M = "full_gc_bc_at30_lk180_w15"
N_BOOT = 4000
REL_MIN, COMBO_MIN = 0.10, 0.05
# 修法改哪处：q 与 y 都改速度过程噪声，p 改位置过程噪声，r、m、j 都改更新，s 改滤波预测的盘盘项，c 改快要接触时的速度噪声，
# w、b、h、f 都改预报用的速度（第五轮）
COMP = {"q": "qv", "y": "qv", "p": "qp", "n": "n", "r": "rm", "m": "rm", "j": "rm", "k": "k", "s": "s", "d": "d", "c": "c", "l": "l",
        "w": "ls", "b": "ls", "h": "ls", "f": "ls"}
ORDER = "qpycjwbhfnrmksdl"
DIAG = ("tf_ideal", "zsyn", "zng")                     # 诊断回放（用真值），不进候选
MULTI = ("q02m", "q02c20", "q02c40", "q01c40", "q02c40j6", "q02c40d50",   # 事先列出的多项候选（第二、三、四轮），与单项一样可以够格
         "q01m", "q01j6", "q01j4", "q02j4", "q01j6d50",
         "w9b", "w14b", "w9bh20", "w9bf", "w14bf", "w9bfd50")
ROUND2 = ("q03", "q02", "q01", "p3", "y10", "s", "d50", "q02m")
ROUND3 = ("c20", "c40", "q02c20", "q02c40", "q01c40", "j6", "q02c40j6", "q02c40d50")
ROUND5 = ("w9b", "w14b", "w9", "w9bh20", "w9bf", "w14bf", "w9bfd50")
BOUND_GO, BOUND_MIN = 0.18, 0.10                       # 第四轮上限：≥ 18% 回路里约合 +0.03（按 tv 离线 −49% 对回路 +0.081 线性折算，粗略）


def toks(name):
    out, i = [], 0
    while i < len(name):
        j = i + 1
        while j < len(name) and name[j].isdigit():
            j += 1
        out.append(name[i:j]); i = j
    return out


def comps(name):
    return {COMP[t[0]] for t in toks(name)}


def combine(a, b):
    return "".join(sorted(toks(a) + toks(b), key=lambda t: ORDER.index(t[0])))


def main() -> int:
    c1c = json.loads((Path(sys.argv[1]) / "results.json").read_text())
    ref_out = {r["seed"]: r[M]["outcomes"] for r in c1c["runs"]}
    V, base_ep, n_ep, wcov = {}, None, None, {}
    for d in sys.argv[2:]:
        res = json.loads((Path(d) / "results.json").read_text())
        runs = sorted(res["runs"], key=lambda r: r["seed"])
        if [r["seed"] for r in runs] != [0, 1, 2]:
            raise SystemExit(f"{d}：要三个种子")
        for r in runs:
            got = r[M]["outcomes"]
            if got != ref_out[r["seed"]][:len(got)]:
                raise SystemExit(f"{d} 种子 {r['seed']}：M 的逐回合结局与 C1-c 不同，检测流不是同一个回路录的")
            if r["replay"]["episodes"] != list(range(len(got))):
                raise SystemExit(f"{d}：回放的回合不是前 {len(got)} 个")
        n_ep = len(runs[0][M]["outcomes"])
        bep = [r["replay"]["results"]["base"]["joint"]["ep"] for r in runs]
        if base_ep is None:
            base_ep = bep
        elif bep != base_ep:
            raise SystemExit(f"{d}：base 的回放与第一个回放目录不同")
        for r in runs:
            for name, c in r["replay"].get("w_cover", {}).items():
                t_ = wcov.setdefault(name, [0, 0]); t_[0] += c[0]; t_[1] += c[1]
        for name in runs[0]["replay"]["variants"]:
            for col in runs[0]["replay"]["results"][name]:
                key = name if col == "joint" else f"base:{col}"
                V[key] = [r["replay"]["results"][name][col] for r in runs]
    if any(len(x["ep"]) != n_ep for v in V.values() for x in v):
        raise SystemExit("各臂回合数不同")
    C = {k: np.array([x["ep"] for x in v], float) for k, v in V.items()}   # [种子, 回合, (次数, 偏离)]
    rate = {k: float(c[..., 1].sum() / c[..., 0].sum()) for k, c in C.items()}
    rng = np.random.default_rng(0)
    idxs = [rng.integers(0, n_ep, n_ep) for _ in range(N_BOOT)]

    def diff(a, b="base"):
        vals = [C[a][:, ix, 1].sum() / C[a][:, ix, 0].sum() - C[b][:, ix, 1].sum() / C[b][:, ix, 0].sum() for ix in idxs]
        lo, hi = np.percentile(vals, [2.5, 97.5])
        return {"value": rate[a] - rate[b], "ci": [float(lo), float(hi)], "rel": 1 - rate[a] / rate[b]}

    out = {"n_ep": n_ep, "rate": rate, "per_seed": {k: [x["miss_rate"] for x in v] for k, v in V.items()},
           "verr_median": {k: [x["verr_median"] for x in v] for k, v in V.items()},
           "by_age": {k: [x["by_age"] for x in v] for k, v in V.items()},
           "by_contact": {k: [x["by_contact"] for x in v] for k, v in V.items()}, "diff": {}}
    for k in V:
        if k != "base":
            out["diff"][k] = diff(k)
    red = {k: out["diff"][k]["rel"] for k in ("base:tv", "base:ty", "tf_ideal") if k in out["diff"]}
    out["consistent"] = bool(len(red) == 3 and red["base:tv"] > red["base:ty"] > red["tf_ideal"])
    if "base:matched" in rate and "base:tv" in rate:
        out["interaction_share"] = rate["base"] - rate["base:matched"]
        out["velocity_share"] = rate["base:matched"] - rate["base:tv"]
    cands = [k for k in V if k != "base" and not k.startswith("base:") and k not in DIAG]
    singles = [k for k in cands if len(toks(k)) == 1 or k in MULTI]
    ok = sorted([k for k in singles if out["diff"][k]["rel"] >= REL_MIN and out["diff"][k]["ci"][1] < 0], key=lambda k: -out["diff"][k]["rel"])
    out["eligible"] = ok
    pick, combo, nxt = (ok[0] if ok else None), None, None
    if len(ok) >= 2:
        second = next((k for k in ok[1:] if not comps(k) & comps(ok[0])), None)
        if second is not None:
            combo = combine(ok[0], second)
            if combo in V:
                if rate[combo] <= (1 - COMBO_MIN) * rate[ok[0]]:
                    pick = combo
                out["combo_result"] = {"combo": combo, "rate": rate[combo], "best_single_rate": rate[ok[0]],
                                       "rel_vs_best": 1 - rate[combo] / rate[ok[0]]}
            else:
                nxt = f"离线再跑合起来的 {combo}（base,{ok[0]},{combo}），再读"
    out["pick"], out["combo"] = pick, combo
    r4 = "base:ls" in V
    if r4:
        out["bound"] = {c: diff(f"base:{c}", "base:matched") for c in ("ls", "lsp")}
        out["bound_rel"] = max(v["rel"] for v in out["bound"].values())
        for k in V:                                   # 按状态的偏离率（各种子按样本数合起来；只在第四轮记）
            if "by_regime" in V[k][0]:
                reg = {}
                for x in V[k]:
                    for g, c in x["by_regime"].items():
                        t_ = reg.setdefault(g, [0, 0]); t_[0] += c["n"]; t_[1] += round(c["n"] * c["miss_rate"])
                out.setdefault("by_regime", {})[k] = {g: v[1] / v[0] for g, v in sorted(reg.items())}
    r3 = any(k in V for k in ROUND3)
    r5 = any(k in V for k in ROUND5)
    if r5:
        if not r4:
            raise SystemExit("第五轮要有上限列 base:ls")
        out["w_cover"] = {k: v[0] / v[1] for k, v in wcov.items() if v[1]}
        out["recovered"] = {k: out["diff"][k]["rel"] / out["bound_rel"] for k in V if k in ROUND5}
    fallback = (f"第三轮离线没有够格的：第 2b 步只回路检查 {M}_fxl" if r3 else
                "第二轮也都不够格：报告用户" if any(k in V for k in ROUND2) else "都不够格：转修年轻跟踪的速度初始化（同样先离线筛）")
    go = f"第 2b 步：回路检查 {M}_fx{pick}、{M}_fxl、{M}_fx{pick}l" if (r3 and not r4) else f"第 2b 步：回路检查 {M}_fx{pick}"
    if r4:
        R = out["bound_rel"]
        fallback = (f"第四轮离线没有够格的；上限相对降 {R:.1%} ≥ {BOUND_GO:.0%}：第五轮做不用真值的分段最小二乘速度（先离线筛）" if R >= BOUND_GO else
                    f"第四轮离线没有够格的；上限相对降 {R:.1%}，在 {BOUND_MIN:.0%} 与 {BOUND_GO:.0%} 之间：第五轮照做不用真值的分段最小二乘速度，"
                    "但上限本身在回路里可能也到不了 +0.03" if R >= BOUND_MIN else
                    f"第四轮离线没有够格的；上限也只降 {R:.1%} < {BOUND_MIN:.0%}：从这条检测流把速度估准也到不了门，报告用户")
    if r5:
        fallback = (f"第五轮离线没有够格的：不用真值的分段最小二乘最多收回上限（{out['bound_rel']:.1%}）的 "
                    f"{max(out['recovered'].values()):.0%}，报告用户")
    out["next"] = (nxt or (go if pick else fallback))
    (Path(sys.argv[-1]) / "reading.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(f"前 {n_ep} 个回合 × 3 个种子；M 的逐回合结局与 C1-c 相同；偏离：3 米内配上的真盘，12 步里最大误差 > 0.3")
    for k in V:
        d = out["diff"].get(k)
        ag = {g: round(float(np.mean([s[g]["miss_rate"] for s in out["by_age"][k] if g in s])), 3) for g in ("0-10", "11-20", "21+")}
        ct = {g: round(float(np.mean([s[g]["miss_rate"] for s in out["by_contact"][k] if g in s])), 3) for g in ("none", "wall_pillar", "disk")}
        print(f"  {k:14s} 偏离率 {rate[k]:.4f}（逐种子 " + " / ".join(f"{x:.3f}" for x in out["per_seed"][k]) + "）"
              + (f"  差 {d['value']:+.4f} [{d['ci'][0]:+.4f}, {d['ci'][1]:+.4f}] 相对降 {d['rel']:+.1%}" if d else "")
              + "  速度误差中位 " + " / ".join(f"{x:.3f}" for x in out["verr_median"][k]) + f"  按年龄 {ag}  按碰撞 {ct}")
    if "by_regime" in out:
        print("  按状态的偏离率（coast / recent / steady）：")
        for k, v in out["by_regime"].items():
            print(f"    {k:14s} " + " / ".join(f"{v.get(g, float('nan')):.3f}" for g in ("coast", "recent", "steady")))
    if r4:
        print("  上限（与 base:matched 比）：" + "；".join(f"{c} 差 {v['value']:+.4f} [{v['ci'][0]:+.4f}, {v['ci'][1]:+.4f}] 相对降 {v['rel']:+.1%}"
                                                    for c, v in out["bound"].items()) + f"；取 {out['bound_rel']:.1%}")
    if r5:
        print("  第五轮：收回上限的几成 " + "，".join(f"{k} {v:+.0%}" for k, v in out["recovered"].items())
              + "；预报里用拟合速度的占比 " + "，".join(f"{k} {v:.2f}" for k, v in out["w_cover"].items()))
    if "interaction_share" in out:
        print(f"  互相作用那一份（原样 − 配上推）{out['interaction_share']:+.4f}；纯速度（配上推 − 配上推加真速度）{out['velocity_share']:+.4f}")
    print(f"  度量可信（降幅 tv > ty > tf_ideal）：{out['consistent']}（" + "，".join(f"{k} {v:+.1%}" for k, v in red.items()) + "）")
    print(f"  够格：{ok or '无'}；合起来：{combo or '无'}" + (f"（比最好的单项相对降 {out['combo_result']['rel_vs_best']:+.1%}）" if "combo_result" in out else ""))
    print(f"  选：{pick or '无'}；下一步：{out['next']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
