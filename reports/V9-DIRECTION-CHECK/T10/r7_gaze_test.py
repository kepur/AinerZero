"""修复 R7 的规则单元检查（choose_gaze）：没挡、挡的在前方、侧面、后方、L 截断、被柱子挡、两条取先挡到的、不挡的不看。
用法（仓库根目录）：.venv/bin/python reports/V9-DIRECTION-CHECK/T10/r7_gaze_test.py"""
import math, sys
import numpy as np
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
import t11e2 as X, t10, t11a, t11c2b
t10.SAFE = X.SAFE_MAIN
rng = np.random.default_rng(0)
def trk(pil=()):
    return t11c2b.ManagedTracker(None, t11a.pad_pillars(pil), rng, lambda r: 0.1, t11c2b.REGION["vism"])
H = t10.H
a = np.array([5.0, 5.0]); fwd = 0.0; a_next = a + np.array([0.15, 0.0])
pref = (0.0, 0.15)            # 想往东走
chosen = (math.pi / 2, 0.15)  # 实际选了往北
def static(*pts):             # 静止的盘：每步同一位置
    return np.stack([np.array(pts, float)] * H)
def at(ang_deg, r=1.0, base=a_next):
    return (base[0] + r * math.cos(math.radians(ang_deg)), base[1] + r * math.sin(math.radians(ang_deg)))
T = trk(); ok = 0; n = 0
def chk(name, got, want):
    global ok, n
    n += 1
    g, j = got
    good = (j == want[1]) and (abs(X.E.wrap(g - want[0])) < 1e-9)
    ok += good
    print(("OK " if good else "BAD"), name, round(math.degrees(g), 3), j, "want", round(math.degrees(want[0]), 3), want[1])
# 1 选的就是想走的
chk("same", X.choose_gaze(T, a, a_next, fwd, pref, pref, static(at(0, 0.8)), math.pi), (fwd, None))
# 2 没有跟踪
chk("empty", X.choose_gaze(T, a, a_next, fwd, pref, chosen, np.zeros((H, 0, 2)), math.pi), (fwd, None))
# 3 挡路的在正前方（往前看就看得到）
chk("ahead", X.choose_gaze(T, a, a_next, fwd, pref, chosen, static((6.0, 5.0)), math.pi), (fwd, None))
# 4 挡路的在左侧约 100°（离 c0 轨迹 < 0.85），L=180 转过去，L=45 截断后看不到 → 往前，L=90 截断到 90° 看得到（离 90° 差 10°，半视野 45°）
side = static(at(100, 0.6))
want = math.atan2(side[0, 0, 1] - a_next[1], side[0, 0, 0] - a_next[0])
chk("side L180", X.choose_gaze(T, a, a_next, fwd, pref, chosen, side, math.pi), (want, 0))
chk("side L45", X.choose_gaze(T, a, a_next, fwd, pref, chosen, side, math.radians(45)), (fwd, None))
chk("side L90", X.choose_gaze(T, a, a_next, fwd, pref, chosen, side, math.radians(90)), (math.radians(90), 0))
# 5 正后方
back = static(at(180, 0.5))
chk("back L90", X.choose_gaze(T, a, a_next, fwd, pref, chosen, back, math.radians(90)), (fwd, None))
chk("back L180", X.choose_gaze(T, a, a_next, fwd, pref, chosen, back, math.pi), (math.pi, 0))
# 6 被柱子挡住
Tp = trk(((a_next[0] - 0.4, a_next[1], 0.15),))
far_back = static(at(180, 0.8))
traj0 = a + np.arange(1, H + 1)[:, None] * np.array([0.15, 0.0])
print("  far_back 离 c0 轨迹", float(np.linalg.norm(traj0 - far_back[0, 0], axis=-1).min()))
chk("pillar", X.choose_gaze(Tp, a, a_next, fwd, pref, chosen, far_back, math.pi), (fwd, None))
chk("no pillar", X.choose_gaze(T, a, a_next, fwd, pref, chosen, far_back, math.pi), (math.pi, 0))
# 7 L=0 永远往前
chk("L0", X.choose_gaze(T, a, a_next, fwd, pref, chosen, back, 0.0), (fwd, None))
# 8 两条挡路的：先挡到的那条（第 1 步就挡的在后方，第 8 步才挡的在侧面）
p2 = np.zeros((H, 2, 2)); p2[:, 0] = at(100, 0.6) ; p2[:, 1] = at(180, 0.5)
p2[:, 0] = (traj0[7][0], traj0[7][1] + 0.8)        # 侧面那条只在第 8 步附近挡
p2[:6, 0] = (traj0[7][0], traj0[7][1] + 3.0)
chk("earliest", X.choose_gaze(T, a, a_next, fwd, pref, chosen, p2, math.pi), (math.pi, 1))
# 9 不挡 c0 的不看
chk("not blocking", X.choose_gaze(T, a, a_next, fwd, pref, chosen, static(at(180, 3.0)), math.pi), (fwd, None))
print(f"{ok}/{n}")
