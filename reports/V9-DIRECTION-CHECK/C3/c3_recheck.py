"""C3 小检查的独立复算：不导入 c1f_read，自己数成功、H（另用 cover3×(1−年龄<3 占比) 交叉）、四条判据，换随机种子 10000 次重抽样。用法：c3_recheck.py results.json reading.json"""
import json, sys, random
res = json.load(open(sys.argv[1]))
runs = sorted(res["runs"], key=lambda r: r["seed"])
M = "full_gc_bc_at30_lk180_w15"
arms = ["oracle", "struct90m_lk180_w15", "struct180m_lk180_w15", M, M+"_c180", M+"_vpn", M+"_c180_vpn"]
S = {}
for a in arms:
    S[a] = [[1 if o == "success" else 0 for o in r[a]["outcomes"]] for r in runs]
    n = sum(map(sum, S[a])); tot = sum(map(len, S[a]))
    print(f"{a:40s} {n}/{tot} = {n/tot:.4f} per seed {[sum(x) for x in S[a]]}")
H = {}
for a in arms[1:]:
    na = sum(r[a]["trk_aged_n"] for r in runs); nn = sum(r[a]["near_n"] for r in runs)
    alt = sum(r[a]["cover3"] * (1 - r[a]["by_age"]["0-2"]["frac"]) * r[a]["near_n"] for r in runs) / nn
    H[a] = na / nn
    print(f"H {a:40s} {na}/{nn} = {H[a]:.4f}  (cover3×(1−age<3) 交叉 {alt:.4f})")
succ = {a: sum(map(sum, S[a])) / 300 for a in arms}
print("c1", succ["oracle"] >= 0.90, "c2", round(H[M+"_c180"] - H[M], 4), H[M+"_c180"] - H[M] >= 0.10,
      "c3", round(succ[M+"_c180"] - succ[M], 4), succ[M+"_c180"] - succ[M] >= -0.02,
      "c4", round(succ[M+"_c180_vpn"] / succ[M+"_c180"], 4), succ[M+"_c180_vpn"] >= 0.95 * succ[M+"_c180"])
rnd = random.Random(20261128)
def boot(p, q, B=10000):
    vals = []
    for _ in range(B):
        idx = [rnd.randrange(100) for _ in range(100)]
        vals.append(sum(S[p][s][i] - S[q][s][i] for s in range(3) for i in idx) / 300)
    vals.sort(); w = sum(S[p][s][i] > S[q][s][i] for s in range(3) for i in range(100)); l = sum(S[p][s][i] < S[q][s][i] for s in range(3) for i in range(100))
    return f"{(succ[p]-succ[q]):+.4f} [{vals[int(0.025*B)]:+.3f}, {vals[int(0.975*B)]:+.3f}] {w}:{l}"
for p, q in ((M+"_c180", M), (M+"_c180_vpn", M+"_c180"), (M+"_vpn", M), (M+"_c180_vpn", M), ("struct180m_lk180_w15", "struct90m_lk180_w15"), (M+"_c180", "struct180m_lk180_w15")):
    print(f"{p} − {q}: {boot(p, q)}")
rd = json.load(open(sys.argv[2]))
print("reading.json 判据", rd["criteria"], rd["pass"])
