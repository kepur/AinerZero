"""C3R final 的作者独立复算：不导入 judge_c3，从 results.json 自己数成功、H 和四条门。
- 点值用整数与 Fraction；H 另用逐回合 h_ep 求和、以及 cover3 × (1 − 年龄 < 3 占比) 交叉；
- 区间换一个随机数发生器（random.Random(20261129)），10000 次按回合整簇重抽样；
- 另核对：参数、种子、回合数、连通块与柱子网络哈希、逐回合 H 计数与合计、每个种子的成功数。
用法（仓库根目录）：.venv/bin/python reports/V9-DIRECTION-CHECK/C3R/final_recheck.py
"""
from fractions import Fraction
import json
from pathlib import Path
import random

DC = Path(__file__).resolve().parents[1]
res = json.loads((DC / "C3R" / "final" / "results.json").read_text())
ver = json.loads((DC / "C3R" / "final" / "verdict.json").read_text())
runs = sorted(res["runs"], key=lambda r: r["seed"])
M = "full_gc_bc_at30_lk180_w15"
MC, MV, MCV = M + "_c180", M + "_vpn", M + "_c180_vpn"
R90, R180 = "struct90m_lk180_w15", "struct180m_lk180_w15"
arms = ["oracle", R90, R180, M, MC, MV, MCV]
a = res["args"]
print("参数", {k: a.get(k) for k in ("episodes_from", "episodes", "seeds", "n_disks", "freeze", "gdir", "gcdir", "vdir", "pdir", "bdir", "readout")})
assert a["episodes_from"] == "c3-final" and str(a["n_disks"]) == "6" and [r["seed"] for r in runs] == [0, 1, 2]
assert set(a["arms"].split(",")) == set(arms) and str(a["freeze"]).endswith("C3R/FREEZE.json")
breg = {r["seed"]: r["bnet_sha256"] for r in json.loads((DC / "T5" / "t11c1b-c1" / "results.json").read_text())["runs"]}
preg = {r["seed"]: r["pnet_sha256"] for r in json.loads((DC / "T5" / "a3b" / "results.json").read_text())["runs"]}
print("连通块、柱子网络哈希与登记一致", all(r["bnet_sha256"] == breg[r["seed"]] and r["pnet_sha256"] == preg[r["seed"]] for r in runs))
N_EP = len(runs[0]["oracle"]["outcomes"])
assert all(len(r[x]["outcomes"]) == N_EP == 300 for r in runs for x in arms)
S = {x: [[1 if o == "success" else 0 for o in r[x]["outcomes"]] for r in runs] for x in arms}
cnt = {x: sum(map(sum, S[x])) for x in arms}
N = 3 * N_EP
for x in arms:
    oc = [o for r in runs for o in r[x]["outcomes"]]
    print(f"{x:38s} 成功 {cnt[x]}/{N} = {cnt[x]/N:.4f}  各种子 {[sum(s) for s in S[x]]}  撞上 {oc.count('collision')} 超时 {oc.count('timeout')}")
H, Hep = {}, {}
for x in arms[1:]:
    he = [r[x]["h_ep"] for r in runs]
    nn = sum(p[0] for e in he for p in e)
    na = sum(p[1] for e in he for p in e)
    assert (nn, na) == (sum(r[x]["near_n"] for r in runs), sum(r[x]["trk_aged_n"] for r in runs)), x
    assert all(0 <= p[1] <= p[0] for e in he for p in e)
    alt = sum(r[x]["cover3"] * (1 - r[x]["by_age"]["0-2"]["frac"]) * r[x]["near_n"] for r in runs) / nn
    H[x], Hep[x] = Fraction(na, nn), he
    print(f"H {x:36s} {na}/{nn} = {float(H[x]):.4f}（交叉 {alt:.4f}）")
g = {
    "G1": (Fraction(cnt["oracle"], N), Fraction(cnt["oracle"], N) >= Fraction(9, 10)),
    "G2": (H[MC] - H[M], H[MC] - H[M] >= Fraction(1, 10)),
    "G3": (Fraction(cnt[MC] - cnt[M], N), Fraction(cnt[MC] - cnt[M], N) >= Fraction(-2, 100)),
    "G4": (Fraction(cnt[MCV], cnt[MC]), Fraction(cnt[MCV], cnt[MC]) >= Fraction(95, 100)),
}
rnd = random.Random(20261129)
B = 10000
IDX = [[rnd.randrange(N_EP) for _ in range(N_EP)] for _ in range(B)]   # 所有统计量共用同一批抽样


def pct(vals):
    vals = sorted(vals)
    return vals[int(0.025 * B)], vals[int(0.975 * B) - 1]


def ci_diff(p, q):
    return pct([sum(S[p][s][i] - S[q][s][i] for s in range(3) for i in idx) / N for idx in IDX])


def ci_ratio(p, q):
    return pct([sum(S[p][s][i] for s in range(3) for i in idx) / max(sum(S[q][s][i] for s in range(3) for i in idx), 1) for idx in IDX])


def ci_h(p, q=None):
    def h(x, idx):
        return sum(Hep[x][s][i][1] for s in range(3) for i in idx) / sum(Hep[x][s][i][0] for s in range(3) for i in idx)
    return pct([h(p, idx) - (h(q, idx) if q else 0) for idx in IDX])


def pair(p, q):
    return (sum(S[p][s][i] > S[q][s][i] for s in range(3) for i in range(N_EP)),
            sum(S[p][s][i] < S[q][s][i] for s in range(3) for i in range(N_EP)))


lo4 = ci_ratio(MCV, MC)
ci = {"G2": ci_h(MC, M), "G3": ci_diff(MC, M), "G4": lo4}
g4_pass = g["G4"][1] and lo4[0] >= 0.90
print()
for k, (v, ok) in g.items():
    if k == "G4":
        ok = g4_pass
    c = f" [{ci[k][0]:+.4f}, {ci[k][1]:+.4f}]" if k in ci else ""
    print(f"{k} {float(v):+.4f}{c} → {'过' if ok else '不过'}；judge_c3 {ver['gates'][[n for n in ver['gates'] if n.startswith(k)][0]]['value']:+.4f} "
          f"{'过' if ver['gates'][[n for n in ver['gates'] if n.startswith(k)][0]]['pass'] else '不过'}")
print("G3 配对", pair(MC, M), "G4 配对", pair(MCV, MC))
print()
for p, q in ((MCV, MC), (MV, M), (MCV, M), (R180, R90), (MC, R180), (M, R90)):
    lo, hi = ci_diff(p, q)
    print(f"[只报告] {p} − {q}: {float(Fraction(cnt[p] - cnt[q], N)):+.4f} [{lo:+.3f}, {hi:+.3f}] 配对 {pair(p, q)}")
lo, hi = ci_h(R180, R90)
print(f"[只报告] H {R180} − {R90}: {float(H[R180] - H[R90]):+.4f} [{lo:+.3f}, {hi:+.3f}]")
print(f"[只报告] MC / struct180m {cnt[MC] / cnt[R180]:.4f}；各臂 / oracle", {x: round(cnt[x] / cnt['oracle'], 4) for x in arms[1:]})
for s in range(3):
    print(f"种子 {s}：MC − M {sum(S[MC][s]) - sum(S[M][s]):+d}，MCV / MC {sum(S[MCV][s]) / sum(S[MC][s]):.4f}，H 差 "
          f"{sum(p[1] for p in Hep[MC][s]) / sum(p[0] for p in Hep[MC][s]) - sum(p[1] for p in Hep[M][s]) / sum(p[0] for p in Hep[M][s]):+.4f}")
same = all([g[k][1] if k != "G4" else g4_pass for k in g] == [ver["gates"][n]["pass"] for n in ver["gates"]] for _ in [0])
same = same and all(abs(float(g[k][0]) - ver["gates"][n]["value"]) < 1e-12 for k, n in zip(g, ver["gates"]))
print("\n点值与过 / 不过和 verdict.json 逐项一致" if same else "\n与 verdict.json 不一致", "；四条都过" if all([g["G1"][1], g["G2"][1], g["G3"][1], g4_pass]) else "；有门不过")
