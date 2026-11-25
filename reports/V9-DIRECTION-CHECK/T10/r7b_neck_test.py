"""修复 R7-b 的规则单元检查（neck_step）：转得到、被截断、往回转、跨 ±180°、不走时保持、w = 180 等于不限。
用法（仓库根目录）：.venv/bin/python reports/V9-DIRECTION-CHECK/T10/r7b_neck_test.py"""
import math
import sys

import numpy as np

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
import t11e2 as X  # noqa: E402

D = math.radians
ok = n = 0


def chk(name, got, want):
    global ok, n
    n += 1
    (n2, cam), (wn, wc) = got, want
    good = abs(X.E.wrap(n2 - wn)) < 1e-9 and abs(X.E.wrap(cam - wc)) < 1e-9
    ok += good
    print(("OK " if good else "BAD"), name, round(math.degrees(n2), 3), round(math.degrees(cam), 3),
          "want", round(math.degrees(wn), 3), round(math.degrees(wc), 3))


# 1 往前看、脖子已是 0：不动
chk("fwd stay", X.neck_step(0.0, D(30), D(30), D(45)), (0.0, D(30)))
# 2 想看左 60°，w = 45：只转到 45°
chk("clip left", X.neck_step(0.0, 0.0, D(60), D(45)), (D(45), D(45)))
# 3 想看左 60°，w = 90：转到
chk("reach left", X.neck_step(0.0, 0.0, D(60), D(90)), (D(60), D(60)))
# 4 想看右 120°，w = 30：转 −30°
chk("clip right", X.neck_step(0.0, 0.0, D(-120), D(30)), (D(-30), D(-30)))
# 5 脖子在 45°，往前看：往回转 30°（w = 30）
chk("return", X.neck_step(D(45), 0.0, 0.0, D(30)), (D(15), D(15)))
# 6 身体转了 90°（走的方向变了），脖子角保持：相机 = 新身体 + 脖子
chk("body turns", X.neck_step(D(20), D(90), D(110), D(15)), (D(20), D(110)))
# 7 跨 ±180°：脖子 170°，想看 −170°（即再转 20° 过 180°），w = 45：走短的一边到 −170°
chk("wrap", X.neck_step(D(170), 0.0, D(-170), D(45)), (D(-170), D(-170)))
# 8 不走：gaze 是原相机朝向（R7 的 fwd），身体不变 → 保持
chk("no move keep", X.neck_step(D(40), D(10), D(50), D(15)), (D(40), D(50)))
# 9 w = 180 等于不限：任意目标都转到
rng = np.random.default_rng(0)
bad = 0
for _ in range(2000):
    nb, b, g = rng.uniform(-math.pi, math.pi, 3)
    n2, cam = X.neck_step(nb, b, g, math.pi)
    bad += abs(X.E.wrap(cam - g)) > 1e-9
n += 1
ok += bad == 0
print(("OK " if bad == 0 else "BAD"), "w180 == unlimited on 2000 random states", bad)
# 10 每步变化不超过 w（随机）
bad = 0
for _ in range(2000):
    nb, b, g = rng.uniform(-math.pi, math.pi, 3)
    w = rng.uniform(D(1), D(179))
    n2, _ = X.neck_step(nb, b, g, w)
    bad += abs(X.E.wrap(n2 - nb)) > w + 1e-9
n += 1
ok += bad == 0
print(("OK " if bad == 0 else "BAD"), "neck change <= w on 2000 random states", bad)
print(f"{ok}/{n}")
raise SystemExit(0 if ok == n else 1)
