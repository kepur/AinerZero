"""阶段 C1-d 第 2a 步第三轮诊断的读数（BOARD「阶段 C1-d 第 2a 步第三轮诊断」的读法，开跑前定）：只读 results.json，不跑模型。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/C1/c1e3_read.py reports/V9-DIRECTION-CHECK/C1/c1c reports/V9-DIRECTION-CHECK/C1/c1e reports/V9-DIRECTION-CHECK/C1/c1e3
第一个目录是 C1-c（核对 M 的逐回合结局），第二个是第一轮回放（核对 base 逐项相同），第三个是这一轮。
速度那一份 = matched 列的偏离次数 − tv 列的偏离次数（同一批配上的跟踪，只差速度换成真的），按状态分开：
- coast：离上次被检测更新 ≥ 3 步；recent：不是 coast、真盘离上次接触 ≤ 15 步；steady：其余。
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

M = "full_gc_bc_at30_lk180_w15"
REGIMES = ("coast", "recent", "steady")
OLD_KEYS = ("n", "miss", "miss_rate", "emax_median", "e6_median", "e12_median", "verr_median", "emax_p90", "by_age", "by_contact", "ep")
MAIN_MIN = 0.5
NEXT = {"coast": "第三轮修看：让相机去看 3 米内跟踪着、却好几步没被检测更新的盘（不改滤波参数）",
        "recent": "第三轮修碰撞后的速度恢复：接触触发的速度重散布、双模型",
        "steady": "第三轮修稳态估计器：成员数、确定性更新、窗口最小二乘速度"}


def runs_of(d):
    res = json.loads((Path(d) / "results.json").read_text())
    runs = sorted(res["runs"], key=lambda r: r["seed"])
    if [r["seed"] for r in runs] != [0, 1, 2]:
        raise SystemExit(f"{d}：要三个种子")
    return runs


def main() -> int:
    c1c, r1, r3 = (runs_of(d) for d in sys.argv[1:4])
    for a, b in zip(r3, c1c):
        got = a[M]["outcomes"]
        if got != b[M]["outcomes"][:len(got)]:
            raise SystemExit(f"种子 {a['seed']}：M 的逐回合结局与 C1-c 不同")
    for a, b in zip(r3, r1):
        if a["replay"]["episodes"] != b["replay"]["episodes"]:
            raise SystemExit("回放的回合与第一轮不同")
        for col in ("joint", "matched", "tv", "ty"):
            x, y = a["replay"]["results"]["base"][col], b["replay"]["results"]["base"][col]
            if any(x[k] != y[k] for k in OLD_KEYS):
                raise SystemExit(f"种子 {a['seed']} base:{col} 与第一轮不同：加分组改动了回放")
    out = {"n_ep": len(r3[0][M]["outcomes"]), "groups": {}}
    for key in ("by_regime", "by_since_contact", "by_since_update"):
        names = sorted({g for r in r3 for col in ("matched", "tv") for g in r["replay"]["results"]["base"][col][key]})
        tab = {}
        for g in names:
            row = {}
            for col in ("matched", "tv"):
                cells = [r["replay"]["results"]["base"][col][key].get(g) for r in r3]
                n = sum(c["n"] for c in cells if c)
                miss = sum(round(c["n"] * c["miss_rate"]) for c in cells if c)
                row[col] = {"n": n, "miss": miss, "miss_rate": miss / n if n else None,
                            "verr_median_per_seed": [c["verr_median"] if c else None for c in cells]}
            if row["matched"]["n"] != row["tv"]["n"]:
                raise SystemExit(f"{key}:{g} 两列样本数不同")
            row["vel_part"] = row["matched"]["miss"] - row["tv"]["miss"]
            tab[g] = row
        tot_n = sum(v["matched"]["n"] for v in tab.values())
        tot_r = sum(v["vel_part"] for v in tab.values())
        for v in tab.values():
            v["sample_share"] = v["matched"]["n"] / tot_n
            v["vel_share"] = v["vel_part"] / tot_r
        out["groups"][key] = tab
    reg = out["groups"]["by_regime"]
    if set(reg) - set(REGIMES):
        raise SystemExit(f"状态名不对：{sorted(reg)}")
    order = sorted(REGIMES, key=lambda g: -(reg[g]["vel_share"] if g in reg else 0.0))
    top = order[0]
    out["main"] = top if reg[top]["vel_share"] >= MAIN_MIN else None
    out["next"] = NEXT[top] if out["main"] else f"混合：取最大的两份 {order[0]}、{order[1]}，第三轮各出修法"
    (Path(sys.argv[3]) / "reading.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(f"前 {out['n_ep']} 个回合 × 3 个种子；M 的逐回合结局与 C1-c 相同；base 各列与第一轮逐项相同")
    print("速度那一份 = matched 偏离次数 − tv 偏离次数（同一批配上的跟踪，只把速度换成真的）")
    for key, tab in out["groups"].items():
        print(f" {key}")
        for g, v in tab.items():
            print(f"  {g:7s} 样本占 {v['sample_share']:.3f}  偏离率 matched {v['matched']['miss_rate']:.3f} → tv {v['tv']['miss_rate']:.3f}"
                  f"  速度那一份占 {v['vel_share']:+.3f}（{v['vel_part']} 次）  速度误差中位 "
                  + " / ".join("—" if x is None else f"{x:.3f}" for x in v["matched"]["verr_median_per_seed"]))
    print(f"  主因（速度那一份 ≥ {MAIN_MIN:.0%}）：{out['main'] or '无'}；下一步：{out['next']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
