"""C3R 冒烟核对：smoke-explore/ 与 C3/c3-smoke/ 逐回合比（除了用时 sec 与新加的 h_ep，各臂字段应全相同），并核对 h_ep 之和等于合计。
用法（仓库根目录）：.venv/bin/python reports/V9-DIRECTION-CHECK/C3R/smoke_compare.py"""
import json
from pathlib import Path
import sys

DC = Path(__file__).resolve().parents[1]
a = json.loads((DC / "C3R" / "smoke-explore" / "results.json").read_text())
b = json.loads((DC / "C3" / "c3-smoke" / "results.json").read_text())
ra, rb = a["runs"][0], b["runs"][0]
bad = 0
for x in a["args"]["arms"].split(","):
    same = ra[x]["outcomes"] == rb[x]["outcomes"]
    diffk = [k for k in set(ra[x]) | set(rb[x]) if k not in ("sec", "h_ep") and ra[x].get(k) != rb[x].get(k)]
    s0, s1 = sum(p[0] for p in ra[x]["h_ep"]), sum(p[1] for p in ra[x]["h_ep"])
    ok_h = (s0, s1) == (ra[x]["near_n"], ra[x]["trk_aged_n"])
    print(f"{x:40s} 结局相同 {same}；其余字段不同 {sorted(diffk)}；h_ep 之和 ({s0}, {s1}) 对合计 ({ra[x]['near_n']}, {ra[x]['trk_aged_n']}) {'一致' if ok_h else '不一致'}")
    bad += (not same) + len(diffk) + (not ok_h)
print("复现", ra.get("repro_t11d2_full_first20"), "；不一致项", bad)
sys.exit(1 if bad else 0)
