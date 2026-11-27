"""阶段 C1-e 诊断读数（BOARD「阶段 C1-e 诊断」，开跑前定）：读 c1g_diag.py 的 results.json。

12 个盘、两种外观平均。R(b, g) 召回，F(b, g) 每帧多余检测（n_fp / 帧数）；11 是种子 1 原样，00、22 是另两个种子原样。
- 种子 1 的差：ΔR = 均值(R00, R22) − R11，ΔF = F11 − 均值(F00, F22)。
- 都小（ΔR < 0.01 且 ΔF < 0.05）：静止画面上种子 1 不差，下一步在回路的检测流上诊断。
- 否则对超过门限的那一项看换哪段收回：
  换回归 = 连通块仍是 1、回归换成 0 或 2（10、12 的均值）；换连通块 = 连通块换成 0 或 2、回归仍是 1（01、21 的均值）；
  收回 = (换后 − 11) / 差（F 取反号）。≥ 0.5 的那段判为原因；两段都 ≥ 0.5 记两段；都不到记「两段配合」。
- 漏检类别：种子 1 比另两个多出来的漏检（按真盘数归一）里占 ≥ 50% 的类；没有就记混合。多余检测同样按六类。
用法：c1g_read.py <c1g 目录>
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

import numpy as np

KINDS = ("DEFAULT", "SHIFT_ALL")
DR_MIN, DF_MIN, REC_MIN, SHARE_MIN = 0.01, 0.05, 0.5, 0.5


def main() -> int:
    d = Path(sys.argv[1])
    res = json.loads((d / "results.json").read_text())
    C, FN, FP = res["combos"], res["fn_kinds"], res["fp_kinds"]
    R = {k: float(np.mean([C[k][f"12 {a}"]["recall5"] for a in KINDS])) for k in C}
    F = {k: float(np.mean([C[k][f"12 {a}"]["n_fp"] / C[k][f"12 {a}"]["n_frames"] for a in KINDS])) for k in C}
    P = {k: float(np.mean([C[k][f"12 {a}"]["precision"] for a in KINDS])) for k in C}
    R6 = {k: float(np.mean([C[k][f"6 {a}"]["recall5"] for a in KINDS])) for k in C}

    def per_true(k, src, c):
        return float(np.mean([C[k][f"12 {a}"][src][c] / C[k][f"12 {a}"]["n_true5"] for a in KINDS]))

    def per_frame(k, src, c):
        return float(np.mean([C[k][f"12 {a}"][src][c] / C[k][f"12 {a}"]["n_frames"] for a in KINDS]))

    out = {"R": R, "F": F, "P": P, "R6": R6}
    dR = (R["00"] + R["22"]) / 2 - R["11"]
    dF = F["11"] - (F["00"] + F["22"]) / 2
    out["dR"], out["dF"] = dR, dF
    print("12 个盘（两种外观平均）；行 = 连通块的种子，列 = 回归网络的种子")
    for name, M_, fmt in (("召回", R, "{:.3f}"), ("每帧多余检测", F, "{:.3f}"), ("精度", P, "{:.3f}"), ("6 个盘召回", R6, "{:.3f}")):
        print(f"  {name}：")
        for b in "012":
            print(f"    s{b}  " + "  ".join(fmt.format(M_[b + g]) for g in "012"))
    print(f"种子 1 的差：召回 ΔR = {dR:+.4f}，每帧多余检测 ΔF = {dF:+.4f}")
    if dR < DR_MIN and dF < DF_MIN:
        out["cause"], out["next"] = None, "静止画面上种子 1 不差：下一步在回路的检测流上诊断"
    else:
        cause = {}
        for key, val, M_, sign in (("recall", dR, R, 1), ("extra", dF, F, -1)):
            if (key == "recall" and val < DR_MIN) or (key == "extra" and val < DF_MIN):
                continue
            rg = sign * ((M_["10"] + M_["12"]) / 2 - M_["11"]) / val
            rb = sign * ((M_["01"] + M_["21"]) / 2 - M_["11"]) / val
            st = [s for s, x in (("回归", rg), ("连通块", rb)) if x >= REC_MIN] or ["两段配合"]
            cause[key] = {"recover_gnet": rg, "recover_blob": rb, "stage": st}
            print(f"  {'召回' if key == 'recall' else '多余检测'}：换回归收回 {rg:.0%}，换连通块收回 {rb:.0%} → {'、'.join(st)}")
        ex_fn = {c: per_true("11", "fn5", c) - (per_true("00", "fn5", c) + per_true("22", "fn5", c)) / 2 for c in FN}
        ex_fp = {c: per_frame("11", "fp", c) - (per_frame("00", "fp", c) + per_frame("22", "fp", c)) / 2 for c in FP}
        for nm, ex in (("漏检", ex_fn), ("多余检测", ex_fp)):
            tot = sum(v for v in ex.values() if v > 0)
            top = max(ex, key=ex.get)
            kind = top if tot > 0 and ex[top] / tot >= SHARE_MIN else "混合"
            out[f"type_{'fn' if nm == '漏检' else 'fp'}"] = {"excess": ex, "top": kind}
            print(f"  种子 1 多出来的{nm}（{'每个真盘' if nm == '漏检' else '每帧'}）：" + "，".join(f"{c} {v:+.4f}" for c, v in ex.items())
                  + f" → {kind}")
        out["cause"] = cause
        stages = {s for c in cause.values() for s in c["stage"]}
        out["next"] = ("修盘心回归网络（续训做法另写，三个种子同一做法）" if stages == {"回归"} else
                       "修连通块网络（在 6 + 12 个盘上续训，三个种子同一做法）" if stages == {"连通块"} else
                       "两段都要看：先修收回多的那段，另写做法")
    print(f"下一步：{out['next']}")
    (d / "reading.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
