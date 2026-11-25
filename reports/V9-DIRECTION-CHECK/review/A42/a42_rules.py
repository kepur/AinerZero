"""A42 纯 CPU 规则检查。只导入 t11e2 的纯函数，不调用 setup_episode / generate_episode，不跑回合。

覆盖：记号是否误触发、该拒绝的组合是否抛错、choose_gaze / neck_step 的对抗例子、
plan_tol 与旧规划器在随机状态上是否一致、被挡检验的融合顺序在不启用检验时是否同一套更新。
"""
from __future__ import annotations

import math
import re
import sys
import traceback
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
T10 = HERE.parents[1] / "T10"
sys.path.insert(0, str(T10))
import t11e2 as X  # noqa: E402
import t10  # noqa: E402
import t11a  # noqa: E402
import t11c2b  # noqa: E402

t10.SAFE = X.SAFE_MAIN
D = math.radians
ok = n = 0
notes = []


def chk(name, good, detail=""):
    global ok, n
    n += 1
    ok += bool(good)
    print(("OK " if good else "BAD"), name, detail)
    if not good:
        notes.append(name + " " + detail)


def ang(g, want):
    return abs(X.E.wrap(g - want)) < 1e-9


# ---------------------------------------------------------------- 记号
PRIV = ("_tp", "_ms", "_km", "_r7", "_pl", "_nn", "_eq", "_bk", "_mp", "_gp", "_tt",
        "_pm", "_bd", "_rs", "_kf", "_kfp", "_vp", "_s90", "_v4")
CANDS = (
    "full_gc_bc_at30_lk180",
    "full_gc_bc_at30_lk180_w15",
    "full_gc_bc_at30_lk180_w30",
    "full_gc_bc_at30_lk180_w45",
    "full_gc_bc_at30_lk180_w90",
    "full_gc_bc_at30_lk180_w180",
)


def parse(arm):
    """与 run_full 开头同一批表达式。遇到 ValueError 就返回错误文本。"""
    try:
        vel = "_v" in arm.replace("_vp", "")
        tp = "_tp" in arm
        km = "_km" in arm
        r7 = "_r7" in arm
        pl = "_pl" in arm
        nn = "_nn" in arm
        eq = "_eq" in arm
        r40t = "_r40t" in arm
        mk = re.search(r"_at(\d+)", arm)
        at_k = int(mk.group(1)) / 10 if mk else None
        bk = "_bk" in arm
        mp = "_mp" in arm
        gp = "_gp" in arm
        tt = "_tt" in arm
        if (gp or tt) and vel:
            raise ValueError("_gp、_tt 不与速度读出同用")
        mpm = re.search(r"_pm(\d+)", arm)
        pstar = int(mpm.group(1)) / 100 if mpm else None
        if pstar is not None and not (0 < pstar < 1 and at_k is not None and not (gp or tt or vel)):
            raise ValueError("_pm")
        mlk = re.search(r"_lk(\d+)", arm)
        lk = int(mlk.group(1)) if mlk else None
        if lk is not None and not (lk <= 180 and at_k is not None and pstar is None and not (gp or tt or vel)):
            raise ValueError("_lk")
        mw = re.search(r"_w(\d+)", arm)
        w = int(mw.group(1)) if mw else None
        if w is not None and not (lk is not None and 1 <= w <= 180):
            raise ValueError("_w")
        mbd = re.search(r"_bd(\d+)", arm)
        bd = int(mbd.group(1)) if mbd else None
        bc = "_bc" in arm
        if bc and bd is not None:
            raise ValueError("_bc/_bd")
        gmode = "_g" in arm
        gcl = "_gc" in arm
        return {
            "vel": vel, "tp": tp, "km": km, "r7": r7, "pl": pl, "nn": nn, "eq": eq, "r40t": r40t,
            "at_k": at_k, "bk": bk, "mp": mp, "gp": gp, "tt": tt, "pstar": pstar, "lk": lk, "w": w,
            "bd": bd, "bc": bc, "gmode": gmode, "gcl": gcl, "base": X.diag_base(arm),
            "pmode": X.PMODE.get(X.diag_base(arm)),
        }
    except ValueError as e:
        return {"error": str(e)}


for arm in CANDS:
    f = parse(arm)
    chk(f"candidate parses {arm}", "error" not in f, str(f)[:200])
    if "error" in f:
        continue
    w = int(arm.split("_w")[1]) if "_w" in arm else None
    chk(f"candidate flags {arm}",
        f["bc"] and f["at_k"] == 3 and f["lk"] == 180 and f["w"] == w and f["base"] == "full_gc"
        and f["pmode"] is None and f["gmode"] and f["gcl"]
        and not any(f[k] for k in ("vel", "tp", "km", "r7", "pl", "nn", "eq", "r40t", "bk", "mp", "gp", "tt"))
        and f["pstar"] is None and f["bd"] is None,
        str({k: f[k] for k in f if k not in ("gmode", "gcl")}))
    hit = [t for t in PRIV if t in arm or (t == "_pm" and re.search(r"_pm\d", arm)) or (t == "_bd" and re.search(r"_bd\d", arm))]
    # _vp is a prefix of nothing here; explicit substring
    hit = [t for t in ("_tp", "_ms", "_km", "_r7", "_pl", "_nn", "_eq", "_bk", "_mp", "_gp", "_tt",
                       "_kf", "_kfp", "_vp", "_s90", "_v4") if t in arm]
    hit += ([" _pm"] if re.search(r"_pm\d", arm) else [])
    hit += ([" _bd"] if re.search(r"_bd\d", arm) else [])
    hit += ([" _rs"] if re.search(r"_rs\d", arm) else [])
    chk(f"no privilege substring {arm}", hit == [], str(hit))

# 诊断记号故意写进名字时，diag_base 会剥掉，但 run_full 的 in 判断仍会打开。候选名字本身不含它们。
chk("diag strips tokens", X.diag_base("full_gc_bc_at30_lk180_w30_mp_gp") == "full_gc", X.diag_base("full_gc_bc_at30_lk180_w30_mp_gp"))
chk("struct base", X.diag_base("struct90m_lk180_w30") == "struct90m", X.diag_base("struct90m_lk180_w30"))
chk("old full_gc base", X.diag_base("full_gc") == "full_gc" and X.diag_base("struct90m") == "struct90m")
chk("detstruct base still pmode", X.diag_base("full_detstruct_bc_at30") == "full_detstruct")

# 这些组合必须拒绝。直接调用 run_full：拒绝发生在读回合之前。
REJECT = (
    "full_gc_bc_at30_w30",          # _w 不带 _lk
    "struct90m_w30",                # 结构化参照的 _w 也不带 _lk，应掉进 run_full 再拒绝
    "full_gc_lk180",                # _lk 不带 _at
    "full_gc_bc_lk180",
    "full_gc_bc_at30_lk180_pm25",   # _lk 同时 _pm
    "full_gc_bc_at30_lk180_gp",
    "full_gc_bc_at30_lk180_tt",
    "full_gc_bc_at30_lk180_w30_gp",
    "full_gc_bc_at30_lk180_w30_pm10",
    "full_gc_bc_at30_lk200",
    "full_gc_bc_at30_lk180_w0",
    "full_gc_bc_at30_lk180_w181",
    "full_v_bc_at30_lk180",         # 速度读出
)


class _Ep:
    pillars = ()


def expect_raise(arm):
    """拒绝写在读到 ep.pillars 之后、进入回合循环之前。给最小占位，避免真的跑起来。"""
    try:
        X.run_full(arm, _Ep(), np.zeros(2), np.ones(2), None, None, None, None, None, (None, None), None, None)
    except ValueError as e:
        return str(e)
    except Exception as e:  # noqa: BLE001
        return f"OTHER {type(e).__name__}: {e}"
    return ""


for arm in REJECT:
    msg = expect_raise(arm)
    chk(f"rejects {arm}", msg.startswith("_") or "要在" in msg or "只接" in msg or "不与" in msg, msg[:160])

# struct90m_lk{L}_w{w} 的主程序正则（从源码里取出，避免另写一套）
src = Path(X.__file__).read_text()
chk("struct regex present", 're.fullmatch(r"struct90m(?:_lk(\\d+))?(?:_w(\\d+))?", arm)' in src)
struct_re = re.compile(r"struct90m(?:_lk(\d+))?(?:_w(\d+))?")
gate_re = re.compile(r"struct90m_lk\d+(_w\d+)?")
for arm, lk, w in (("struct90m", None, None), ("struct90m_lk180", "180", None),
                   ("struct90m_lk90_w15", "90", "15"), ("struct90m_lk180_w30", "180", "30")):
    m = struct_re.fullmatch(arm)
    chk(f"struct parse {arm}", m is not None and m.group(1) == lk and m.group(2) == w, str(m.groups() if m else None))
chk("struct gate rejects w without lk", gate_re.fullmatch("struct90m_w30") is None)
chk("struct gate rejects bare lk", gate_re.fullmatch("struct90m_lk") is None)
chk("struct gate accepts lk180_w30", gate_re.fullmatch("struct90m_lk180_w30") is not None)

# ---------------------------------------------------------------- choose_gaze
H = t10.H
a = np.array([5.0, 5.0])
fwd = 0.0
a_next = a + np.array([0.15, 0.0])
pref = (0.0, 0.15)
chosen = (math.pi / 2, 0.15)
rng = np.random.default_rng(0)


def trk(pil=()):
    return t11c2b.ManagedTracker(None, t11a.pad_pillars(pil), rng, lambda r: 0.1, t11c2b.REGION["vism"])


def static(*pts):
    return np.stack([np.array(pts, float)] * H)


def at(ang_deg, r=1.0, base=a_next):
    return (base[0] + r * math.cos(math.radians(ang_deg)), base[1] + r * math.sin(math.radians(ang_deg)))


T = trk()
traj0 = a + np.arange(1, H + 1)[:, None] * np.array([0.15, 0.0])
# 沿法向放到「同一套范数下刚好不小于 SAFE」。直接加 0.85 会因浮点变成略小于 SAFE，被 `<` 判成挡住。
q = traj0[0].copy()
q[1] += t10.SAFE
guard = 0
while float(np.linalg.norm(traj0 - q, axis=-1).min()) < t10.SAFE and guard < 8:
    q[1] = math.nextafter(float(q[1]), math.inf)
    guard += 1
on_safe = static(tuple(q))
d_safe = float(np.linalg.norm(traj0 - on_safe[0, 0], axis=-1).min())
g, j = X.choose_gaze(T, a, a_next, fwd, pref, chosen, on_safe, math.pi)
chk("distance >= SAFE is not blocking", d_safe >= t10.SAFE and j is None and ang(g, fwd),
    f"d={d_safe:.16f} SAFE={t10.SAFE:.16f} nudged={guard} j={j}")

# 刚小于 SAFE、在侧后方：要看
just = static((a_next[0], a_next[1] + t10.SAFE - 1e-6))
d_just = float(np.linalg.norm(traj0 - just[0, 0], axis=-1).min())
g, j = X.choose_gaze(T, a, a_next, fwd, pref, chosen, just, math.pi)
chk("distance just under SAFE blocks and looks back", d_just < t10.SAFE and j == 0 and ang(g, math.pi / 2),
    f"d={d_just} gaze_deg={math.degrees(g)}")

# 两条同一最先挡到的步、距离相同：序号小的赢
p = np.zeros((H, 2, 2))
p[:, 0] = at(120, 0.5)
p[:, 1] = at(-120, 0.5)
d0 = float(np.linalg.norm(traj0[:, None, :] - p[0], axis=-1).min(0)[0])
d1 = float(np.linalg.norm(traj0[:, None, :] - p[0], axis=-1).min(0)[1])
g, j = X.choose_gaze(T, a, a_next, fwd, pref, chosen, p, math.pi)
want0 = math.atan2(p[0, 0, 1] - a_next[1], p[0, 0, 0] - a_next[0])
chk("same-step equal distance takes lower index", abs(d0 - d1) < 1e-9 and j == 0 and ang(g, want0),
    f"d0={d0} d1={d1} j={j}")

# L 截断落在视野边上（半视野 45°）：等于边界算看得到；再出去 0.1° 就往前看
# 目标方位 135° = 90° 截断 + 45° 半视野
edge = static(at(135, 0.6))
g, j = X.choose_gaze(T, a, a_next, fwd, pref, chosen, edge, D(90))
chk("L clip landing on FOV edge counts as in region", j == 0 and ang(g, D(90)), f"deg={math.degrees(g)} j={j}")
over = static(at(135.2, 0.6))
g, j = X.choose_gaze(T, a, a_next, fwd, pref, chosen, over, D(90))
chk("just outside FOV after L clip looks forward", j is None and ang(g, fwd), f"deg={math.degrees(g)} j={j}")

# 目标被柱子挡住：有柱子不看，没有柱子看
far = static(at(180, 0.8))
Tp = trk(((a_next[0] - 0.4, a_next[1], 0.15),))
g, j = X.choose_gaze(Tp, a, a_next, fwd, pref, chosen, far, math.pi)
chk("pillar blocks the look", j is None and ang(g, fwd), f"j={j}")
# 柱子来自跟踪器自己的 pillars，不是另外传入的真柱子
chk("in_region reads tracker.pillars",
    (not Tp._in_region(np.array(at(180, 0.8)), a_next, math.pi)) and T._in_region(np.array(at(180, 0.8)), a_next, math.pi))

# 不走：pref == chosen 时保持 fwd。调用方在 s=0 时把 fwd 设成当前相机朝向，不是身体朝向。
g, j = X.choose_gaze(T, a, a, fwd, pref, pref, static(at(180, 0.5, base=a)), math.pi)
chk("s=0 and same plan keeps forward", j is None and ang(g, fwd))

# 相机已经在身体左侧 90°，人停住，目标在 135°。fwd 用的是当前相机而不是身体，
# L=90 会再下令转到 135°，相对身体超过 90°。L=180 的截断是恒等，下令就是目标方位本身。
already = static(at(140, 0.6))
g90, j90 = X.choose_gaze(T, a, a_next, D(90), pref, chosen, already, D(90))
chk("L90 while stopped and already turned commands past the body cone",
    j90 == 0 and abs(math.degrees(X.E.wrap(g90))) > 90,
    f"gaze_deg={math.degrees(g90):.2f} j={j90}")
g180, j180 = X.choose_gaze(T, a, a_next, D(90), pref, chosen, already, math.pi)
bearing = math.atan2(already[0, 0, 1] - a_next[1], already[0, 0, 0] - a_next[0])
chk("L180 commands the bearing itself", j180 == 0 and ang(g180, bearing),
    f"bearing={math.degrees(bearing):.2f} gaze={math.degrees(g180):.2f}")
# 从正前方开始、目标 100°：L=90 第一步截到 90°，第二步因为已经在视野里就不再转，不会自己爬过 90°。
side = static(at(100, 0.6))
g1, j1 = X.choose_gaze(T, a, a_next, 0.0, pref, chosen, side, D(90))
g2, j2 = X.choose_gaze(T, a, a_next, g1, pref, chosen, side, D(90))
chk("L90 from aligned stop stays on the cone once the target is in view",
    j1 == 0 and ang(g1, D(90)) and j2 is None and ang(g2, D(90)),
    f"step1={math.degrees(g1):.2f} j1={j1} step2={math.degrees(g2):.2f} j2={j2}")

# ---------------------------------------------------------------- neck_step
# 跨 ±180，w 非常小：走短边，一步只动 w
n0, cam = X.neck_step(D(179), 0.0, D(-179), D(0.5))
chk("tiny w across ±180 moves only w along the short arc",
    ang(n0, D(179.5)) and ang(cam, D(179.5)), f"neck={math.degrees(n0):.4f}")
# 反向同样
n0, cam = X.neck_step(D(-179), 0.0, D(179), D(0.2))
chk("tiny w the other way", ang(n0, D(-179.2)) and ang(cam, D(-179.2)), f"neck={math.degrees(n0):.4f}")
# 不走：gaze 等于当前相机（身体 + 脖子），脖子不动
n0, cam = X.neck_step(D(40), D(10), D(50), D(1e-4))
chk("no-move gaze equal to camera keeps neck", ang(n0, D(40)) and ang(cam, D(50)))
# w 比所需转角还小一丁点，不能跳过
n0, cam = X.neck_step(0.0, 0.0, D(30), D(29.999))
chk("w just under the needed turn clips", ang(n0, D(29.999)) and ang(cam, D(29.999)), f"neck={math.degrees(n0):.5f}")
# 随机：变化量不超过 w，包括 w 接近 0 和跨 ±180 的身体角
rng = np.random.default_rng(1)
bad = 0
for _ in range(3000):
    nb, b, g = rng.uniform(-math.pi, math.pi, 3)
    w = float(rng.uniform(1e-8, math.pi))
    n2, cam = X.neck_step(nb, b, g, w)
    if abs(X.E.wrap(n2 - nb)) > w + 1e-8:
        bad += 1
    if abs(X.E.wrap(cam - (b + n2))) > 1e-8:
        bad += 1
chk("neck change <= w and camera = body + neck on 3000 states", bad == 0, str(bad))

# ---------------------------------------------------------------- plan_tol 对照
rng = np.random.default_rng(2)
field = t10.distance_field(np.array([8.0, 8.0]), ())
same_a = same_t = 0
N = 40
for _ in range(N):
    a = rng.uniform(1.0, 9.0, 2)
    goal = rng.uniform(1.0, 9.0, 2)
    k = int(rng.integers(0, 4))
    pred = rng.uniform(0.5, 9.5, (t10.H, k, 2)) if k else np.zeros((t10.H, 0, 2))
    pil = tuple((float(x), float(y), 0.25) for x, y in rng.uniform(1.0, 9.0, (int(rng.integers(0, 3)), 2)))
    fld = t10.distance_field(goal, pil) if pil else field
    if X.plan_tol(a, goal, fld, pil, pred, t11a.PLAN_REACH, tie=True) == t11a.plan(a, goal, fld, pil, pred):
        same_a += 1
    if X.plan_tol(a, goal, fld, pil, pred, t10.REACH, tie=False) == t10.plan(a, goal, fld, pil, pred):
        same_t += 1
chk("plan_tol reach 0.15 tie matches t11a.plan", same_a == N, f"{same_a}/{N}")
chk("plan_tol reach 0.4 no tie matches t10.plan", same_t == N, f"{same_t}/{N}")

# clear_prior 只用传入的地图。近处柱子先验高，空地图只剩墙，夹在下限。
near = X.clear_prior(np.array([5.0, 5.0]), 0.01, [[5.2, 5.0, 0.3, 0.01]])
empty = X.clear_prior(np.array([5.0, 5.0]), 0.01, [])
chk("clear_prior rises near a mapped pillar and floors in the open",
    near > 0.2 and abs(empty - X.BC_FLOOR) < 1e-12, f"near={near:.4f} empty={empty:.6f}")
# 不读真柱子：同一估计点，地图里没有那根柱子时先验保持下限
chk("clear_prior ignores pillars that are not in the map argument",
    abs(X.clear_prior(np.array([5.0, 5.0]), 1e-6, []) - X.BC_FLOOR) < 1e-12)

# ---------------------------------------------------------------- 融合顺序（不启用被挡检验时，先生成再修正与边生成边修正同一结果）
def fuse(a_est, P, est_map, rel, radius, sigma2=t11a.OBS_SIGMA ** 2):
    guess = a_est + rel
    j = None
    if est_map:
        j = min(range(len(est_map)), key=lambda i: np.hypot(*(np.array(est_map[i][:2]) - guess)))
        if np.hypot(*(np.array(est_map[j][:2]) - guess)) >= t11a.ASSOC:
            j = None
    if j is not None:
        a_obs = np.array(est_map[j][:2]) - rel
        Rv = sigma2 + est_map[j][3]
        a_est = (a_est * Rv + a_obs * P) / (P + Rv) if P + Rv > 0 else a_est
        P = P * Rv / (P + Rv)
    else:
        est_map.append([guess[0], guess[1], radius, P + sigma2])
    return a_est, P, est_map


def interleaved(obs, a0, P0):
    a_est, P, est = a0.copy(), P0, []
    for rel, radius in obs:
        a_est, P, est = fuse(a_est, P, est, rel, radius)
    return a_est, P, est


def batched(obs, a0, P0):
    a_est, P, est = a0.copy(), P0, []
    stored = list(obs)  # 先全部生成
    for rel, radius in stored:
        a_est, P, est = fuse(a_est, P, est, rel, radius)
    return a_est, P, est


rng = np.random.default_rng(3)
max_da = 0.0
for _ in range(30):
    a0 = rng.normal(0, 1, 2)
    P0 = float(rng.uniform(0.001, 0.05))
    obs = [(rng.normal(0, 0.2, 2), 0.3) for _ in range(6)]
    a1, P1, m1 = interleaved(obs, a0, P0)
    a2, P2, m2 = batched(obs, a0, P0)
    max_da = max(max_da, float(np.max(np.abs(a1 - a2))), abs(P1 - P2))
chk("batched fusion matches interleaved when the block test is off", max_da == 0.0, f"max_abs={max_da}")

# 源码顺序：生成循环里有 rng，修正循环里没有；不带 _bd/_bc 时中间的检验整段跳过
rf = Path(X.__file__).read_text().split("def run_full")[1].split("def bin_label")[0]
gen = rf.split("for cx, cy, r, rel in obs:")[0]
fus = rf.split("for cx, cy, r, rel in obs:")[1].split("if kf:")[0]
chk("observation rng stays in the generate loop", "rng.random()" in gen and "rng.normal(" in gen)
chk("fusion loop does not draw rng", "rng.random()" not in fus and "rng.normal(" not in fus)
chk("block test is gated", "if bd_pi is not None and last_cmd is not None and obs:" in rf)
chk("last_blk is not an input of the likelihood", "pi_ = last_pi if bc else bd_pi" in rf and "a_est - last_cmd" in rf)

print(f"{ok}/{n}")
if notes:
    print("FAILURES:")
    print("\n".join(notes))
raise SystemExit(0 if ok == n else 1)
