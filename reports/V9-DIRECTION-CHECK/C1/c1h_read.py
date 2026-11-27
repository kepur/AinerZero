"""阶段 C1-e 修复的回路检查读数（BOARD「阶段 C1-e 修复」，开跑前定）：只读 results.json，不跑模型。

M 换成续训的连通块网络（t11e2 --bdir t11c1b-c1），c1-diag 300 个回合 × 3 个种子，与 C1-c 的 M 逐回合配对：
- 过：增益 ≥ +0.03，且下界 > 0；不过：报告用户。
- 另报（描述）：逐种子差、配对胜负、与 C1-c 参照 struct90m 的差、每步配上 / 幽灵 / 重复跟踪、近处速度误差、撞上（其中前一步被跟踪着）。
区间同 C1-c：按回合整簇重抽样，4000 次，随机种子 0。
用法：c1h_read.py <C1-c 目录> <回路检查目录>
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

import c1f_read as F  # noqa: E402

M, REF = F.M, F.REF
BDIR = "t11c1b-c1"


def main() -> int:
    c1c_dir, d = Path(sys.argv[1]), Path(sys.argv[2])
    cr = sorted(json.loads((c1c_dir / "results.json").read_text())["runs"], key=lambda r: r["seed"])
    res = json.loads((d / "results.json").read_text())
    runs = sorted(res["runs"], key=lambda r: r["seed"])
    a = res["args"]
    if [r["seed"] for r in runs] != [0, 1, 2] or a.get("episodes_from") != "c1-diag" or str(a.get("n_disks")) != "12":
        raise SystemExit(f"{d}：要 c1-diag、12 个盘、三个种子")
    if a.get("bdir") != BDIR or any(r.get("bdir") != BDIR for r in runs):
        raise SystemExit(f"{d}：连通块网络不是 {BDIR}")
    if any(len(r[M]["outcomes"]) != len(c[M]["outcomes"]) for r, c in zip(runs, cr)):
        raise SystemExit(f"{d}：回合数与 C1-c 不同")
    g = F.diff(F.mat(runs, M), F.mat(cr, M))
    gr = F.diff(F.mat(cr, REF), F.mat(runs, M))
    ok = bool(g["value"] >= 0.03 and g["ci"][0] > 0)
    out = {"gain": g, "ref_minus_new": gr, "pass": ok, "new": F.stats(runs, M), "old": F.stats(cr, M), "ref": F.stats(cr, REF),
           "audit_new": [r[M].get("audit") for r in runs], "audit_old": [c[M].get("audit") for c in cr]}
    print(f"c1-diag {len(runs[0][M]['outcomes'])} 个回合 × 3 个种子；M 换连通块网络 {BDIR}，与 C1-c 配对")
    F.show(f"{REF}（C1-c）", out["ref"])
    F.show(f"{M}（C1-c，旧连通块）", out["old"])
    F.show(f"{M}（新连通块）", out["new"])
    print(f"  增益 新 − 旧 {F.fmt(g)}")
    print(f"  参照 − 新 {F.fmt(gr)}")
    for nm, au in (("旧", out["audit_old"]), ("新", out["audit_new"])):
        if all(au):
            print(f"  每步跟踪（{nm}，逐种子）：配上 " + " / ".join(f"{x['matched']:.2f}" for x in au)
                  + "，幽灵 " + " / ".join(f"{x['ghost']:.2f}" for x in au) + "，重复 " + " / ".join(f"{x['dup']:.2f}" for x in au))
    out["next"] = ("过：再定新回合确认（12 个盘 c1-fix，6 个盘的读出另写），由一级写进板里再跑" if ok else "不过：报告用户")
    print(f"判定：{'过' if ok else '不过'}（增益 ≥ +0.03 且下界 > 0）；下一步：{out['next']}")
    (d / "reading.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
