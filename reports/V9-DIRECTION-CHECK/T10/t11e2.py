"""T11e-2（方向验证板，探索，不算证据）：检测器的速度读出接进合跑，在新回合上验证。

速度读出来自 T11e-1b（T5/t11e1b/ckpt/detv-s{seed}，可用 --vdir 换），σ_v(r) 用它在校准集上的拟合，再加里程计噪声 (0.02 / 0.1)²。
跟踪器同 T11c-2b 的轨迹管理，另加：有读数的检测用 4 维观测（位置 + 速度）更新；新轨迹有读数时初始速度取读出值加扰动。
相邻两帧朝向变化超过 0.3、或第一帧，不用读数。
带 _v4 的臂（T11e-1e，--v4dir）：t−3…t 四帧朝向都不变时用 4 帧读出，否则（或 4 帧读出说 t−3 帧看不到时）按上面退回两帧读出。
臂：struct90m（参照）、full（T11d-2 做法）、full_v（主臂）、full_v_shift、full_v_prior、full_prior；SAFE 都是 0.85。
另报回路内反事实预测误差：同一跟踪状态下分别用学到的模型和手写规则预测 10 步，按该盘这 10 步里有没有盘盘碰撞分开。
T11f 定位上限臂（只在 T11d-2 的回合上做诊断）：full_p50（配对上的视觉检测误差减半）、full_pstruct（配对上的换成真值 + 0.05）、
full_detstruct（整个换成结构化检测），见 BOARD.md 的 T11f 细化。
T11g-2（--gdir，带 _g 的臂）：检测换成盘心回归（T5/t11g），连通块仍由原检测器给出，σ(r) 在校准集上按 T11c-2b 的做法重拟合。
阶段 C1-e（--bdir t11c1b-c1，只在 C1 的回合和 c1-fix6 上）：连通块网络换成续训的 T11c-1b-c1，--gcdir 要是它的确认 t11c1b-c1-confirm；
  回归网络、速度读出仍按 T11c-1b 的结构建（权重照各自目录），σ(r) 照原做法用新连通块网络在校准集上重拟合。
  c1-fix6 上换新检测链时要配 --gdir t11g-c1；开跑时的 T11d-2 复现仍用原连通块网络（只核对抄写的循环）。
阶段 C3（--episodes-from c3-explore，带 _c180 的臂）：云台上两台与现在相同的 90° 相机，朝云台方向偏 ±45°，合起来 180°；
  检测器不重训，跨相机去重；视觉柱子（_vpn）可与被挡检测（_bc）同用。struct180m_lk{L}_w{w} 是 180° 结构化参照。
  登记段（--episodes-from c3-final，预登记 C3R/PREREG.md）：七个臂齐、300 个回合、种子 0,1,2，只能带 --freeze 跑。
开跑时先在 T11d-2 的前 20 个回合上用本文件抄写的 full 循环复现 T11d-2（种子 0），不一致就停。
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T11e-2 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/t11e2.py --out reports/V9-DIRECTION-CHECK/T10/t11e2
"""
from __future__ import annotations

import argparse
import dataclasses
import fcntl
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import time

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "T5"))

import t10  # noqa: E402
from t10 import G, L, Mo, W  # noqa: E402
import t5  # noqa: E402
import t11a  # noqa: E402
import t11b2  # noqa: E402
import t11c1b  # noqa: E402
import t11c1c  # noqa: E402
import t11c2  # noqa: E402
import t11c2b  # noqa: E402
import t11d  # noqa: E402
import t11d2  # noqa: E402
import t11e1 as E  # noqa: E402
import t11e1e as E4  # noqa: E402  （导入时经 t11e1b 把 E 的一步缩放设成 0.02 / 0.01；main 仍按登记的 scales 逐种子设）
import t11c1  # noqa: E402
import t11g as TG  # noqa: E402
import t11g3 as TG3  # noqa: E402
import a3_pillar as A3  # noqa: E402
from ainerzero.v9.experiments.s4.assign import hungarian  # noqa: E402

ARMS = ("struct90m", "full", "full_v", "full_v_shift", "full_v_prior", "full_prior")
SAFE_MAIN = 0.85
EVAL_NS = "dirchk-t11e-eval"
MAX_DH = 0.3
CF_H = 10
REPRO_N = 20
AGE_EDGES = (0, 3, 6, 11, 21)
PMODE = {"full_p50": "p50", "full_pstruct": "pstruct", "full_detstruct": "detstruct"}
CF_ARMS = ("full", "full_v", "full_v4", "full_pstruct", "full_detstruct", "full_g", "full_gc")
T11G3_NS = "dirchk-t11g3-eval"
A3_NS = "dirchk-a3-eval"
B_DEV_NS, B_FINAL_NS = "dirchk-b-dev", "dirchk-b-final"
A3C_NS = "dirchk-a3c-eval"
R1_NS = "dirchk-r1-eval"                                 # 修复 R1：拆 struct90m − full_gc 的诊断回合（BOARD「修复 R1 细化」）
R2_NS = "dirchk-r2-eval"                                 # 修复 R2：到达容差的确认段（BOARD「修复 R2 细化」）
R3_NS = "dirchk-r3-eval"                                 # 修复 R4：被挡检测的确认段（BOARD「修复 R4 细化」）
R4_NS = "dirchk-r4-eval"                                 # 修复 R6：按成员分布规划的确认段（BOARD「修复 R6 细化」）；R7 用了它
R5_NS = "dirchk-r5-eval"                                 # 修复 R7-b：转速上限的确认段（BOARD「修复 R7-b 细化」）
# 阶段 B 重做（B-I2R2/PREREG.md）：dev 与登记 final 两个新命名空间；只许跑登记的九个臂，final 要齐九个。
B2_DEV_NS, B2_FINAL_NS = "dirchk-b2-dev", "dirchk-b2-final"
B2_MAIN = "full_gc_bc_at30_lk180_w15"
B2_ARMS = ("oracle", "struct90m", "struct90m_lk180_w15", "full", "full_gc", "full_bc_at30_lk180_w15",
           B2_MAIN, B2_MAIN + "_shift", B2_MAIN + "_prior")
STAGE_B = ("b-dev", "b-final", "b2-dev", "b2-final")
# 阶段 C1（BOARD「阶段 C1 细化」，探索）：盘数 --n-disks（6 → 12），新命名空间；12 个盘用板上写的名字，别的盘数加后缀 -n{盘数}。
# 随世界取数据的环节在新世界上重做：动力学训练世界、σ(r) 校准集；检测器、距离校准、速度读出冻结。
# _phys：诊断上限臂，过程模型与预测用模拟器的真实物理（真值依赖，不是系统臂）。
C1_EXPLORE_NS, C1_TRAIN_NS, C1_CAL_NS = "dirchk-c1-explore", "dirchk-c1-train", "dirchk-c1-cal"
C1_SEED0 = 20261136
C1_DISKS = (10, 12)
C1_ARMS = ("oracle", "struct90m_lk180_w15", B2_MAIN, B2_MAIN + "_prior", B2_MAIN + "_phys")
# 阶段 C1-c（BOARD「阶段 C1-c 细化」，诊断）：12 个盘时 M 离结构化参照的差距在哪。新命名空间，训练世界与校准集同 C1-b。
C1_DIAG_NS, C1_DIAG_SEED0 = "dirchk-c1-diag", 20261137
C1D_ARMS = ("struct90m_lk180_w15", B2_MAIN, B2_MAIN + "_gp", B2_MAIN + "_tt", "full_detstruct_bc_at30_lk180_w15")
C1D2_ARMS = (B2_MAIN + "_gp_tv", B2_MAIN + "_gp_ty", B2_MAIN + "_gp_tf")   # 阶段 C1-d 第 1 步：拆跟踪状态这一份
TY_AGE = 10                                            # C1-d：_ty 只换出生不到 11 步（0–10 步）的跟踪
# 阶段 C1-d 第 2 步（BOARD「阶段 C1-d 第 2 步细化」）：修法候选 M_fx{选项}，选项可叠：q{n}（q_vel = n / 100）、n（观测噪声不加位姿方差）、
# r（离群更新降权）、m（机动放宽，与 r 二选一）、k（已知修正平移）、d{n}（合并均值相距 < n / 100 的跟踪）；
# 第 2a 步第二轮另加：p{n}（q_pos = n / 1000）、y{n}（出生不超过 n 步的跟踪滤波预测不加速度过程噪声）、
# s（滤波预测里每条跟踪单独推，不用盘盘项；预报仍一起推）。
# 第 2a 步第五轮另加（BOARD「阶段 C1-d 第 2a 步第五轮」）：w{n}（预报的速度换成自己分段的最小二乘，残差 d² > n 断段）、
# b（模型预测到这条跟踪接触时也断段，要配 w）、h{n}（分段只留最近 n 步，要配 w）、
# f（拟合速度与滤波速度按方差加权合起来，分段有 2 个点就用；要配 w）。
FX_RE = re.compile(r"_fx((?:q\d+|p\d+|y\d+|c\d+|j\d+|w\d+|h\d+|b|f|n|r|m|k|s|l|d\d+)+)$")
FX_TOK = re.compile(r"q\d+|p\d+|y\d+|c\d+|j\d+|w\d+|h\d+|b|f|n|r|m|k|s|l|d\d+")
LS_NMIN = 3                                            # 第五轮 w：分段里至少 3 个点才用拟合速度，否则用滤波的（同第四轮上限列 ls）
CONTACT_DV = 0.05                                      # 第 2a 步第三轮 c：滤波预测里有成员的速度被模型改了 > 0.05（反弹或盘盘项）算「预测到接触」
REPLAY_DIAG = ("zsyn", "zng")                          # 第 2a 步第二轮的诊断回放（用真值换检测，只作诊断，见 C1/c1e_replay.py）
ROBUST_D2, MANEUVER_SV = 9.21, 0.3                     # 二维 99% 的马氏距离平方；机动放宽给速度成员加的标准差
PM_R, PM_THR = 3.0, 0.3                                # 预测偏离率：真盘离自己 3 米内，12 步里最大误差 > 0.3
C1_FIX_NS, C1_FIX_SEED0 = "dirchk-c1-fix", 20261138    # 第 2c 步的新回合；6 个盘为 dirchk-c1-fix-n6（阶段 B 重做的设置）
STREAM = None                                          # 第 2a 步：为列表时 run_full 每个回合追加一个列表，每步记跟踪器的输入（只记录）
C1_MODES = ("c1-explore", "c1-diag", "c1-fix")
# 阶段 C3（BOARD「阶段 C3 细化」，探索）：视野 90° → 180°。两台与现在相同的相机装在同一个云台上，朝云台方向偏 RIG_OFFS；
# 每台用自己的前一帧，检测转到云台系后跨相机去重（盘 < MERGE_DISC 取平均，柱子 < MERGE_PIL 按 patch 数加权）。
# 世界与训练、校准同阶段 B 重做（6 个盘），盘的检测链是 C1-e 的新链，柱子网络是 A3（a3b），按它自己登记的起点建。
C3_EXPLORE_NS, C3_SEED0 = "dirchk-c3-explore", 20261139
C3_FINAL_NS, C3_FINAL_SEED0 = "dirchk-c3-final", 20261140      # 登记段（C3R/PREREG.md）
C3_MODES = ("c3-explore", "c3-final")
C3_ARMS = ("oracle", "struct90m_lk180_w15", "struct180m_lk180_w15", B2_MAIN, B2_MAIN + "_c180", B2_MAIN + "_vpn", B2_MAIN + "_c180_vpn")
C3_READOUT = ("t11g-c1", "t11c1b-c1-confirm", "t11e1b", None, "a3b", "t11c1b-c1")   # gdir、gcdir、vdir、v4dir、pdir、bdir
RIG_OFFS = (math.pi / 4, -math.pi / 4)
RIG_REGION = (math.pi / 2, 5.0)                        # 跟踪器可靠区：180°、5 米（一台相机是 t11c2b.REGION["vism"]）
MERGE_DISC, MERGE_PIL = 0.45, 1.0
SEAM_B = math.radians(10)                              # 只记录：接缝两侧 10° 内的检测另报误差


def c1_ns(base, n_disks):
    return base if n_disks == 12 else f"{base}-n{n_disks}"
# 修复 R4（被挡检测，只用已有的观测）：_bd{n}，先验 π = n / 1000。上一步走了 cmd 时，这一步的结构化柱子观测按自建地图合成一个位姿观测，
# 比「走了」（均值 a_est，方差 P + R）和「被挡」（均值 a_est − cmd，方差 P − 0.02² + R）两个假设的似然，得后验 p0；
# 再把两个假设按 p0 合成一个高斯（均值加权，方差含两均值之差），然后照常做位姿修正。
# 修复 R4-b：_bc，同 _bd，但先验每步按余隙算：规划只保证估计的终点在柱子（半径 + 0.3）外，真被挡要误差大过余隙。
# 每根自建地图里的柱子给 Φ((r + 0.3 − d) / √(P + 柱子方差))，四面场地边给 Φ((0.3 − 离边距离) / √P)，
# 先验 = 1 − ∏(1 − 各项)，夹在 [BC_FLOOR, 0.999]；BC_FLOOR 留给还没进地图的柱子。
BC_FLOOR = 0.001


def _phi(z):
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def clear_prior(a, P, est_map):
    """修复 R4-b：指令终点 a（估计）被挡的先验，只用自建地图 [cx, cy, r, 方差]、P 与已知的场地大小。"""
    q = 1.0
    for m in est_map:
        d = math.hypot(a[0] - m[0], a[1] - m[1])
        q *= 1.0 - _phi((m[2] + t10.A_R - d) / math.sqrt(max(P + m[3], 1e-12)))
    sp = math.sqrt(max(P, 1e-12))
    for x in (a[0], a[1]):
        q *= (1.0 - _phi((t10.A_R - x) / sp)) * (1.0 - _phi((x - (W.ARENA - t10.A_R)) / sp))
    return min(0.999, max(BC_FLOOR, 1.0 - q))
def blocked_update(pairs, a_est, P, last_cmd, pi_):
    """修复 R4 的被挡检验（阶段 C3 抽成函数，结构化与视觉柱子共用，算式与次序照原样）。
    pairs：[(地图柱心, 相对位移 rel, 方差)]，按观测次序。返回 (a_est, P, p0, 记录 [p0, 配对数, |cmd|, |新息|, √S1, 对数似然比, 先验])，
    没有配对时返回 None。"""
    ao, iv, n_a = np.zeros(2), 0.0, 0
    for m_xy, rel, rv in pairs:
        ao += (np.array(m_xy) - rel) / rv; iv += 1.0 / rv; n_a += 1
    if not iv > 0:
        return None
    a_bar, Rb = ao / iv, 1.0 / iv
    P0 = max(P - t11a.MOTION_SIGMA ** 2, 0.0)
    S1, S0 = P + Rb, P0 + Rb
    d1, d0 = float(np.sum((a_bar - a_est) ** 2)), float(np.sum((a_bar - (a_est - last_cmd)) ** 2))
    llr = (-d0 / (2 * S0) - math.log(S0)) - (-d1 / (2 * S1) - math.log(S1))   # 对数似然比：被挡对走了（二维各向同性）
    lo = math.log(pi_ / (1 - pi_)) + llr
    p0 = 1.0 / (1.0 + math.exp(-lo)) if lo > -700 else 0.0
    c2 = float(np.sum(last_cmd ** 2))
    a_est = a_est - p0 * last_cmd
    P = (1 - p0) * P + p0 * P0 + p0 * (1 - p0) * c2 / 2   # 两个假设合成一个高斯，每轴方差
    return a_est, P, p0, [p0, n_a, math.sqrt(c2), math.sqrt(d1), math.sqrt(S1), llr, pi_]


DIAG_TOKENS = ("_tp", "_ms", "_km", "_r7", "_pl", "_nn", "_eq", "_bk", "_mp")   # 诊断记号，可叠加；去掉后才是定位上限臂（PMODE）的名字
# 修复 R1-c：_pl 规划换成 struct90m 的 t10.plan（到达容差 0.4）；_nn 真实移动不加执行噪声；_eq 与 run_struct 对齐随机数流
# （只许与 _tp、_km 同用：跳过位姿修正那段循环，它在真值位姿下不改变位姿只耗随机数；执行噪声另用一条随机数流；
#   检测不做「减真值位姿加估计位姿」，两者逐位相同），用来逐回合核对差别是否列全


# 修复 R2（到达容差）：_r40t 到达容差固定 0.4、保留平手项；_at{k×10} 到达容差 = clip(0.4 − k·√P, 0.15, 0.4)、保留平手项，
# P 是规划时的位姿方差（每轴）；如 _at25 是 k = 2.5。主系统原来的 t11a.plan 是容差 0.15 加平手项。
REACH_LO, REACH_HI = t11a.PLAN_REACH, t10.REACH


def diag_base(arm: str) -> str:
    for t in DIAG_TOKENS + ("_r40t",):
        arm = arm.replace(t, "")
    return re.sub(r"_(at|bd|rs|pm|lk|w)\d+|_bc|_gp|_tt", "", arm)   # 修复 R5：_bc、_bd{n}、_rs{n}、_gp、_tt 也是诊断记号；R6：_pm{n}；R7：_lk{n}；R7-b：_w{n}


# 修复 R5 诊断（拆剩下的 0.030）：TRACE 为真时，run_full / run_struct 逐步记一行（见 trace_row），不改任何行为、不耗随机数；
# _rs{n}：同一臂换一条随机数流（[seed, i, 13, n]），作零扰动对照，量超时在换噪声后还剩多少。
TRACE = False
# 修复 R5-b 诊断（走得慢在哪）：AUDIT 为真时，每步核对规划看见的盘（已确认的跟踪）与真盘，只记录。
# _gp（理想的跟踪取舍）：规划只看与真盘一对一配上（1.0 米内，估计坐标系）的跟踪，重复的和没有真盘的去掉；跟踪器本身不变。
# _tt（理想的跟踪状态）：同 _gp，配上的跟踪换成真盘此刻的位置与速度，再用同一个模型往前推。
AUDIT = False
MATCH_R = 1.0


def match_tracks(mu, tm, r=MATCH_R):
    """跟踪均值 mu [k, 2] 与真盘 tm [n, 2] 按距离从近到远贪心一对一配，距离 < r。返回 [(跟踪序号, 真盘序号)]。"""
    if not len(mu) or not len(tm):
        return []
    d = np.linalg.norm(mu[:, None, :] - tm[None], axis=-1)
    out, ut, ud = [], set(), set()
    for q in np.argsort(d, axis=None):
        k, j = divmod(int(q), d.shape[1])
        if d[k, j] >= r:
            break
        if k not in ut and j not in ud:
            out.append((k, j)); ut.add(k); ud.add(j)
    return out


def audit_tracks(tracker, tm, a, heading, rec):
    """修复 R5-b：这一步规划看见的盘 = 已确认的跟踪；记 [已确认, 配上, 没有真盘的, 重复的, 跟踪区域里的真盘, 步数]。"""
    ks = tracker.confirmed()
    mu = tracker.P[:, ks].mean(0) if ks else np.zeros((0, 2))
    m = match_tracks(mu, tm)
    near = [k for k in range(len(mu)) if len(tm) and np.linalg.norm(tm - mu[k], axis=-1).min() < MATCH_R]
    ghost = len(mu) - len(near)
    dup = len(near) - len(m)
    inreg = int(sum(bool(tracker._in_region(q, a, heading)) for q in tm))
    au = rec.setdefault("audit", [0, 0, 0, 0, 0, 0])
    for q, x in enumerate((len(ks), len(m), ghost, dup, inreg, 1)):
        au[q] += x
    return m


# 修复 R5-c 诊断（多余的跟踪怎么分出来）：FEAT 为真时（含 AUDIT），每步规划前每条已确认跟踪记一行 FEAT_COLS，只记录、不耗随机数。
# 跟踪的编号挂在出生步上：Tag 是 int 的子类，比较、相减与 int 完全相同，跟踪器删跟踪时它跟着走，不改行为。
FEAT = False
FEAT_COLS = ("t", "uid", "lab", "since", "age", "hits", "inreg", "frac", "spread", "speed", "dist", "rel",
             "born_true", "ever", "d_true")
_UID = [0]


class Tag(int):
    """跟踪的出生步，另带编号 uid、出生时 MATCH_R 内有没有真盘 born_true、以前配上过没有 ever。"""


def tag_births(tracker, tm):
    """给这一步新出生的跟踪（出生步还是普通 int 的）挂上编号。"""
    for k, b in enumerate(tracker.born):
        if type(b) is int:
            x = Tag(b)
            x.uid = _UID[0]; _UID[0] += 1
            mu = tracker.P[:, k].mean(0)
            x.born_true = bool(len(tm) and float(np.linalg.norm(tm - mu, axis=-1).min()) < MATCH_R)
            x.ever = False
            tracker.born[k] = x


def feat_tracks(tracker, tm, a, heading, t, pred, m, rec):
    """修复 R5-c：每条已确认跟踪一行（列见 FEAT_COLS）；lab 0 配上、1 重复、2 没有真盘；m 是 match_tracks 的结果。"""
    ks = tracker.confirmed()
    mk = {k for k, _ in m}
    tnow = tracker.t - 1
    out = rec.setdefault("feat", [])
    for q, k in enumerate(ks):
        Pk = tracker.P[:, k]
        mu = Pk.mean(0)
        dt_ = float(np.linalg.norm(tm - mu, axis=-1).min()) if len(tm) else math.inf
        lab = 0 if q in mk else (1 if dt_ < MATCH_R else 2)
        frac = float(np.mean([tracker._in_region(p, a, heading) for p in Pk]))
        spread = float(np.sqrt(np.mean(np.sum((Pk - mu) ** 2, axis=1))))
        hs = np.arange(1, pred.shape[0] + 1)
        rel = float(np.min(np.linalg.norm(pred[:, q] - a, axis=-1) - t10.A_STEP * hs))
        b = tracker.born[k]
        r = lambda x: round(float(x), 4)  # noqa: E731
        out.append([t, b.uid, lab, tnow - tracker.last[k], tnow - int(b), tracker.hits[k], int(bool(tracker._in_region(mu, a, heading))),
                    r(frac), r(spread), r(np.linalg.norm(tracker.V[:, k].mean(0))), r(np.linalg.norm(mu - a)), r(rel),
                    int(b.born_true), int(b.ever), r(min(dt_, 99.0))])
        if q in mk:
            b.ever = True


def plan_diag(a, goal, field, pillars, pred):
    """修复 R5：规划这一步的候选情况（与 plan_tol / t10.plan 的筛法相同，只计数）：
    (走动候选里整条轨迹不碰柱子的个数, 其中离预测盘 ≥ SAFE 的个数, 原地不碰柱子, 原地离预测盘 ≥ SAFE)。"""
    nf = ns = 0
    stay_f = stay_s = False
    for h, s in t10.CANDS:
        step = np.array([math.cos(h), math.sin(h)]) * s
        traj = a[None] + np.arange(1, t10.H + 1)[:, None] * step[None]
        ok = all(t10.free_point(q, pillars) for q in traj)
        clear = float(np.linalg.norm(traj[:, None, :] - pred, axis=-1).min()) if pred.shape[1] else math.inf
        if s == 0:
            stay_f, stay_s = ok, ok and clear >= t10.SAFE
        elif ok:
            nf += 1
            ns += clear >= t10.SAFE
    return nf, ns, stay_f, stay_s


def trace_row(t, a_true, a_est, P, h, s, goal, tol, diag, n_trk, n_map):
    """[t, 真 x, 真 y, 估 x, 估 y, P, 朝向, 步长, 真离目标, 估离目标, 容差, 走动不碰柱子数, 走动安全数, 原地不碰柱子, 原地安全,
    跟踪轨迹数, 地图柱子数]；被挡与这一步的 p0 在走完后补上。"""
    r = lambda x: round(float(x), 4)  # noqa: E731
    return [t, r(a_true[0]), r(a_true[1]), r(a_est[0]), r(a_est[1]), r(P), r(h), r(s), r(np.linalg.norm(a_true - goal)),
            r(np.linalg.norm(a_est - goal)), r(tol), diag[0], diag[1], int(diag[2]), int(diag[3]), n_trk, n_map]


# 修复 R6（按成员分布规划，_pm{p×100}）：每条已确认跟踪的成员用跟踪器同一个模型往前推 H 步（不加噪声、不耗随机数）；
# 候选 c、跟踪 j 的 f_j = 成员里同一时刻离候选轨迹 < SAFE 的比例，风险 = 1 − Π_j (1 − f_j)；风险 ≤ p* 且不碰柱子才算安全。
def member_pred(tracker, steps):
    """[steps, 成员, 已确认跟踪, 2]。"""
    ks = tracker.confirmed()
    M = tracker.P.shape[0]
    if not ks:
        return np.zeros((steps, M, 0, 2))
    p, v = tracker.P[:, ks], tracker.V[:, ks]
    out = []
    for _ in range(steps):
        p, v = tracker.model(p, v, tracker.pillars)[:2]
        out.append(p)
    return np.stack(out)


def plan_risk(a, goal, field, pillars, mpred, reach, pstar, tie=True):
    """同 plan_tol，安全的判断换成按成员算的风险 ≤ pstar；没有安全的候选时取不碰柱子、风险最小（再按均值余隙大）的。"""
    best, best_score = None, math.inf
    fallback, fallback_key = (0.0, 0.0), (math.inf, math.inf)
    mean = mpred.mean(1) if mpred.shape[2] else None
    for h, s in t10.CANDS:
        step = np.array([math.cos(h), math.sin(h)]) * s
        traj = a[None] + np.arange(1, t10.H + 1)[:, None] * step[None]
        ok = all(t10.free_point(q, pillars) for q in traj)
        if mpred.shape[2]:
            dmin = np.linalg.norm(traj[:, None, None, :] - mpred, axis=-1).min(0)      # [成员, 跟踪]
            f = (dmin < t10.SAFE).mean(0)
            risk = float(1.0 - np.prod(1.0 - f))
            clear = float(np.linalg.norm(traj[:, None, :] - mean, axis=-1).min())
        else:
            risk, clear = 0.0, math.inf
        if ok and (risk, -clear) < fallback_key:
            fallback, fallback_key = (h, s), (risk, -clear)
        if not ok or risk > pstar:
            continue
        rch = np.flatnonzero(np.linalg.norm(traj - goal, axis=-1) < reach)
        score = -1e3 + rch[0] if len(rch) else t10.map_dist(field, traj[-1], goal) + (
            0.01 * float(np.linalg.norm(traj[-1] - goal)) if tie else 0.0)
        if score < best_score:
            best, best_score = (h, s), score
    return best if best is not None else fallback


# 修复 R7（主动去看）：_lk{L} 相机朝向与走的方向分开，最多偏 L 度；_lk0 永远往前看，只作核对。struct90m_lk{L} 是参照。
def choose_gaze(tracker, a, a_next, fwd, pref, chosen, pred, lim, stale=False):
    """下一帧的相机朝向。pref：不看盘规划出的候选 (h0, s0)；chosen：照原样规划出的 (h, s)；
    pred：规划用的均值预测 [H, 已确认跟踪, 2]；fwd：往前看的朝向。返回 (朝向, 看的跟踪在 pred 里的序号或 None)。
    stale（C1-d 第 2a 步第三轮 l）：没有挡路的跟踪要看时，改由 stale_gaze 去看久没更新的近处跟踪；挡路的跟踪已在视野里、或转不过去时照旧往前看。"""
    if tuple(pref) == tuple(chosen) or not pred.shape[1]:
        return stale_gaze(tracker, a, a_next, fwd, chosen, pred, lim) if stale else (fwd, None)
    h0, s0 = pref
    traj = a[None] + np.arange(1, t10.H + 1)[:, None] * (np.array([math.cos(h0), math.sin(h0)]) * s0)[None]
    d = np.linalg.norm(traj[:, None, :] - pred, axis=-1)            # [H, k]
    blk = d < t10.SAFE
    hit = [j for j in range(d.shape[1]) if blk[:, j].any()]
    if not hit:
        return stale_gaze(tracker, a, a_next, fwd, chosen, pred, lim) if stale else (fwd, None)
    j = min(hit, key=lambda j: (int(np.argmax(blk[:, j])), float(d[:, j].min()), j))
    q = pred[0, j]
    if tracker._in_region(q, a_next, fwd):
        return fwd, None
    off = E.wrap(math.atan2(q[1] - a_next[1], q[0] - a_next[0]) - fwd)
    g = fwd + max(-lim, min(lim, off))
    return (g, j) if tracker._in_region(q, a_next, g) else (fwd, None)


STALE_U, STALE_R = 3, 3.0                              # C1-d 第 2a 步第三轮 l：离上次被检测更新 ≥ 3 步、3 米内算「久没更新的近处跟踪」


def stale_gaze(tracker, a, a_next, fwd, chosen, pred, lim):
    """C1-d 第 2a 步第三轮 l（只在回路里）：转头去看 3 米内、离上次被检测更新 ≥ STALE_U 步、又不在往前看的视野里的已确认跟踪。
    按预测路径离自己要走的路（chosen）最近、再按更久没更新、再按序号排，取第一条转得过去（最多偏 lim）而且转过去就在视野里的。
    只用自己的跟踪、地图与估计位姿。返回 (朝向, 序号或 None)。"""
    ks = tracker.confirmed()
    if pred.shape[1] != len(ks):
        raise RuntimeError("l 要求规划预测与已确认跟踪一一对应")
    h, s = chosen
    traj = a[None] + np.arange(1, t10.H + 1)[:, None] * (np.array([math.cos(h), math.sin(h)]) * s)[None]
    cand = []
    for j, k in enumerate(ks):
        q = pred[0, j]
        su = tracker.t - 1 - tracker.last[k]
        if su < STALE_U or np.linalg.norm(q - a_next) > STALE_R or tracker._in_region(q, a_next, fwd):
            continue
        cand.append((float(np.linalg.norm(pred[:, j] - traj, axis=-1).min()), -su, j))
    for _, _, j in sorted(cand):
        q = pred[0, j]
        off = E.wrap(math.atan2(q[1] - a_next[1], q[0] - a_next[0]) - fwd)
        g = fwd + max(-lim, min(lim, off))
        if tracker._in_region(q, a_next, g):
            return g, j
    return fwd, None


# 修复 R7-b（转速上限）：_lk{L}_w{w} 相机相对身体（走的方向）的角度「脖子」每步最多转 w 度；身体照旧每步可任意转。
def neck_step(n, body, gaze, w):
    """n：上一步的脖子角（相机 − 身体）；body：这一步之后的身体朝向；gaze：choose_gaze 给的朝向；w：每步最多转多少（弧度）。
    返回 (新的脖子角, 相机朝向)。往前看时 gaze 即身体朝向（不走时即原相机朝向），脖子朝 0 或原角度转回。"""
    dn = E.wrap(E.wrap(gaze - body) - n)
    n2 = E.wrap(n + max(-w, min(w, dn)))
    return n2, body + n2


def plan_tol(a, goal, field, pillars, pred, reach, tie=True):
    """同 t11a.plan，到达容差换成参数 reach；tie=False 时去掉 0.01 × 直线距离的平手项（reach = 0.4 时即 t10.plan）。"""
    best, best_score = None, math.inf
    fallback, fallback_clear = (0.0, 0.0), -math.inf
    for h, s in t10.CANDS:
        step = np.array([math.cos(h), math.sin(h)]) * s
        traj = a[None] + np.arange(1, t10.H + 1)[:, None] * step[None]
        ok = all(t10.free_point(q, pillars) for q in traj)
        clear = float(np.linalg.norm(traj[:, None, :] - pred, axis=-1).min()) if pred.shape[1] else math.inf
        if ok and clear > fallback_clear:
            fallback, fallback_clear = (h, s), clear
        if not ok or clear < t10.SAFE:
            continue
        rch = np.flatnonzero(np.linalg.norm(traj - goal, axis=-1) < reach)
        score = -1e3 + rch[0] if len(rch) else t10.map_dist(field, traj[-1], goal) + (
            0.01 * float(np.linalg.norm(traj[-1] - goal)) if tie else 0.0)
        if score < best_score:
            best, best_score = (h, s), score
    return best if best is not None else fallback
# 放大计划 A3-c：视觉柱子的建图（_vpm）。新柱子先待定，看到 CONFIRM_P 次才转正，待定的不参与位姿修正和规划，
# 连续 DROP_P 步没再看到就删；新柱子只从 NEW_RANGE 内的检测建，NEW_RANGE–POSE_RANGE 的检测只用来修正和细化；
# 关联上之后按方差加权细化柱子位置。
CONFIRM_P, DROP_P, NEW_RANGE, POSE_RANGE = 3, 10, 4.5, 5.5
# 放大计划 A3-d（_vpn）：同 _vpm，但新柱子可从 POSE_RANGE 内的检测建；待定柱子只在「该看到没看到」时记一次漏看
# （柱心在 90° 视野内、POSE_RANGE 以内、这一步没关联上），漏看 MISS_P 次才删，转出视野的不删。
MISS_P = 3
# 放大计划 A3-e（_vpnf）：同 _vpn，但修正和细化用到 FAR_RANGE 以内的检测（σ_p 超出拟合范围时按最后两档线性外推），
# 新柱子看到 CONFIRM_PF 次就转正。
FAR_RANGE, CONFIRM_PF = 7.0, 2
# 放大计划 A3-f（_kf）：朝向已知时「位姿 + 转正的柱子」是线性系统，用完整协方差的卡尔曼滤波联合估计
# （线性 EKF-SLAM）。待定与漏看规则同 _vpn；柱子转正时用这一次观测加进状态，带上与位姿的协方差。    # 放大计划阶段 B：dev 在冻结前测耗时与波动；final 只在冻结核对通过后生成


class GDetector:
    """T11g：连通块由原检测器给出（与 t11d.vis_detect 相同），位置由定位网络按块内概率加权读盘心，再做 T11g 的距离校准。"""

    def __init__(self, pnet, gnet, appearance, cal_g, decode=TG.raw_G, pilnet=None):
        self.pnet, self.gnet, self.appearance, self.cal_g, self.decode = pnet, gnet, appearance, cal_g, decode
        self.pilnet = pilnet                                 # 放大计划 A3：同一帧上再读柱子
        self.prev = None

    def frame(self, agent, heading, positions, pillars):
        kw = {} if self.appearance is None else {"appearance": self.appearance}
        img, _ = t5.render((float(agent[0]), float(agent[1]), heading), positions, pillars, width=224, height=224, **kw)
        return t5.to_uint8(img)

    def observe(self, a_cam, heading, positions, pillars):
        """渲染一帧，返回 (盘的检测，相机系；柱子检测 [(柱心, 半径, patch 数)]，没有柱子网络时为空)。"""
        import mlx.core as mx
        cur = self.frame(a_cam, heading, positions, pillars)
        prev = self.prev if self.prev is not None else cur
        self.prev = cur
        x = mx.array(t5.to_patches(np.stack([prev, cur])[None]))
        ob, og = np.array(self.pnet(x))[0], np.array(self.gnet(x))[0]
        discs = [d for d, _ in TG.apply_calib(self.decode(ob, og), self.cal_g)]
        pil = A3.raw_P(np.array(self.pilnet(x))[0]) if self.pilnet is not None else []
        return discs, pil

    @staticmethod
    def to_map(discs, a_map, heading):
        c, s = math.cos(heading), math.sin(heading)
        return np.array([(a_map[0] + d[0] * c - d[1] * s, a_map[1] + d[0] * s + d[1] * c) for d in discs]).reshape(-1, 2)

    def __call__(self, a_cam, a_map, heading, positions, pillars):
        return self.to_map(self.observe(a_cam, heading, positions, pillars)[0], a_map, heading)


def _rot(v, c, s):
    return (float(v[0]) * c - float(v[1]) * s, float(v[0]) * s + float(v[1]) * c)


def merge_cross(a, b, r_max, key, combine):
    """阶段 C3：两台相机的检测按 key 的位置一一配对（匈牙利，≤ r_max）后用 combine 合成；返回 (合成后的列表, 合成了几对)。
    没配上的原样保留，先 a 后 b。"""
    if not a or not b:
        return list(a) + list(b), 0
    pa, pb = np.array([key(x) for x in a], float), np.array([key(x) for x in b], float)
    d = np.linalg.norm(pa[:, None, :] - pb[None], axis=-1)
    pairs = [(r, c) for r, c in hungarian(d) if d[r, c] < r_max]
    ua, ub = {r for r, _ in pairs}, {c for _, c in pairs}
    out = [x for i, x in enumerate(a) if i not in ua] + [x for j, x in enumerate(b) if j not in ub]
    return out + [combine(a[r], b[c]) for r, c in sorted(pairs)], len(pairs)


class RigDetector:
    """阶段 C3：云台上两台 GDetector，朝向偏 RIG_OFFS，各用自己的前一帧；检测转到云台系后跨相机去重。
    接口同 GDetector（observe / to_map / __call__），盘的检测与柱子检测都相对云台朝向。last_merge：这一步合并了几个盘（只记录）。"""

    def __init__(self, *args):
        self.cams = [GDetector(*args) for _ in RIG_OFFS]
        self.last_merge = 0

    def observe(self, a_cam, heading, positions, pillars):
        discs, pils = [], []
        for cam, off in zip(self.cams, RIG_OFFS):
            d, pl = cam.observe(a_cam, heading + off, positions, pillars)
            c, s = math.cos(off), math.sin(off)
            discs.append([_rot(x, c, s) for x in d])
            pils.append([(_rot(cen, c, s), float(rad), int(n)) for cen, rad, n in pl])
        md, self.last_merge = merge_cross(discs[0], discs[1], MERGE_DISC, lambda x: x,
                                          lambda x, y: (0.5 * (x[0] + y[0]), 0.5 * (x[1] + y[1])))

        def comb_p(x, y):
            w = x[2] + y[2]
            return (((x[0][0] * x[2] + y[0][0] * y[2]) / w, (x[0][1] * x[2] + y[0][1] * y[2]) / w), (x[1] * x[2] + y[1] * y[2]) / w, w)
        mp, _ = merge_cross(pils[0], pils[1], MERGE_PIL, lambda x: x[0], comb_p)
        return md, mp

    to_map = staticmethod(GDetector.to_map)

    def __call__(self, a_cam, a_map, heading, positions, pillars):
        return self.to_map(self.observe(a_cam, heading, positions, pillars)[0], a_map, heading)


def fit_sigma_g(pnet, gnet, cal_g, cal, decode=TG.raw_G):
    """同 t11c2b.fit_sigma，解码换成 T11g 的盘心回归（decode：TG.raw_G 加权平均，或 TG3.raw_Gc 投票聚类）。"""
    fr, ag, ps, vs = cal
    rs, es = [], []
    for kind in t11c1c.CAL_KINDS:
        ob, og = t11c1c.infer(pnet, fr[kind]), t11c1c.infer(gnet, fr[kind])
        for k in range(len(ob)):
            ego, dist = t11c1c.D.ego_of(ag[k], ps[k])
            ok = [j for j in range(vs.shape[1]) if vs[k, j] >= t11c1.MIN_VIS and dist[j] <= 7.5]
            if not ok:
                continue
            for d, _ in TG.apply_calib(decode(ob[k], og[k]), cal_g):
                j = min(ok, key=lambda j: math.hypot(d[0] - ego[j, 0], d[1] - ego[j, 1]))
                e = math.hypot(d[0] - ego[j, 0], d[1] - ego[j, 1])
                if e <= t11c1c.PAIR_MAX:
                    rs.append(math.hypot(*d)); es.append(e)
    rs, es = np.array(rs), np.array(es)
    centers, sig = [], []
    for lo in np.arange(0, 8.0, t11c2b.SIG_BIN):
        m = (rs >= lo) & (rs < lo + t11c2b.SIG_BIN)
        if m.sum() >= t11c2b.SIG_MIN_PAIRS:
            centers.append(lo + t11c2b.SIG_BIN / 2); sig.append(max(t11c2b.SIG_FLOOR, float(np.median(es[m])) / 1.177))
    return np.array(centers), np.array(sig), len(rs)


def log_det_err(rec, z, truth, a_true, a_est, dh, t=-1, head=None):
    """T11g-2 诊断：检测与 5 米内真盘一一配对（≤ t11c1.MATCH），记 (真值距离, 单帧误差, 与上一帧的朝向差, 盘号, 步, 误差 x, 误差 y)。
    head（阶段 C3，云台朝向）：另在 rec["seam"] 记 (真盘相对云台的方位绝对值, 真值距离, 单帧误差)。不用随机数。"""
    near = [j for j in range(len(truth)) if np.linalg.norm(truth[j] - a_true) <= 5.0]
    if not len(z) or not near:
        return
    tm = (truth - a_true + a_est)[near]
    cost = np.linalg.norm(z[:, None, :] - tm[None], axis=-1)
    for r, c in hungarian(cost):
        if cost[r, c] <= t11c1.MATCH:
            e = z[r] - tm[c]
            rec["det_err"].append((float(np.linalg.norm(truth[near[c]] - a_true)), float(cost[r, c]), float(dh),
                                   int(near[c]), int(t), float(e[0]), float(e[1])))
            if head is not None:
                d_ = truth[near[c]] - a_true
                rec["seam"].append((abs(E.wrap(math.atan2(d_[1], d_[0]) - head)), float(np.linalg.norm(d_)), float(cost[r, c])))


def sharpen(z, tm, mode, rng):
    """与真盘一一配对（匈牙利，≤ t11c1.MATCH）的检测：p50 误差缩一半；pstruct 换成真值 + W.SIGMA 噪声。误检不动。"""
    if not len(z) or not len(tm):
        return z
    d = np.linalg.norm(z[:, None, :] - tm[None], axis=-1)
    out = z.copy()
    for r, c in sorted(hungarian(d)):
        if d[r, c] <= t11c1.MATCH:
            out[r] = tm[c] + (0.5 * (z[r] - tm[c]) if mode == "p50" else rng.normal(0.0, W.SIGMA, 2))
    return out


def setup_episode(i, ns=EVAL_NS, seed0=20261123, n_disks=6):
    """同 t10.setup_episode，只换命名空间与起终点随机数（T11g-3 回路：dirchk-t11g3-eval、[20261124, i]）；阶段 C1 另换盘数。"""
    ep = W.generate_episode(ns, i, n_disks)
    rng = np.random.default_rng([seed0, i])
    pil = ep.pillars
    while True:
        s = rng.uniform(1, 9, 2); g = rng.uniform(1, 9, 2)
        if (t10.free_point(s, pil, 0.2) and t10.free_point(g, pil, 0.2) and np.linalg.norm(s - g) >= 5
                and np.linalg.norm(ep.steps[0].positions - s, axis=-1).min() > 1.0):
            return ep, s, g


class VelDetector:
    """位置：原检测器 + T11c-1c 解码（与 t11d.vis_detect 逐位相同）；速度：读出网络在同一连通块上读 Δr、Δb。"""

    def __init__(self, pnet, vnet, appearance, calib):
        self.pnet, self.vnet, self.appearance = pnet, vnet, appearance
        self.centers, self.offs = calib
        self.prev, self.prev_h = None, None

    def frame(self, agent, heading, positions, pillars):
        kw = {} if self.appearance is None else {"appearance": self.appearance}
        img, _ = t5.render((float(agent[0]), float(agent[1]), heading), positions, pillars, width=224, height=224, **kw)
        return t5.to_uint8(img)

    def __call__(self, a_cam, a_map, heading, positions, pillars, ego_disp):
        import mlx.core as mx
        cur = self.frame(a_cam, heading, positions, pillars)
        first = self.prev is None
        prev, h_prev = (cur, heading) if first else (self.prev, self.prev_h)
        self.prev, self.prev_h = cur, heading
        x = mx.array(t5.to_patches(np.stack([prev, cur])[None]))
        o4 = np.array(self.pnet(x))[0]
        o7 = np.array(self.vnet(x))[0]
        use_v = not first and abs(E.wrap(heading - h_prev)) <= MAX_DH
        z, zv, rr = [], [], []
        c, s = math.cos(heading), math.sin(heading)
        for p, comp, w in E.decode_with_comps(o4, self.centers, self.offs):
            z.append((a_map[0] + p[0] * c - p[1] * s, a_map[1] + p[0] * s + p[1] * c))
            rr.append(float(math.hypot(*p)))
            ro = E.readout(o7, comp, w) if use_v else None
            zv.append(None if ro is None else E.velocity_from(p, heading, h_prev, ro[0], ro[1], ego_disp))
        return np.array(z).reshape(-1, 2), zv, rr


class VelDetector4(VelDetector):
    """位置同 VelDetector（逐位相同）；速度：t−3…t 四帧朝向都与当前相差 ≤ MAX_DH 时用 4 帧读出，
    否则、或 4 帧读出没有读数时，相邻两帧朝向不变就退回 T11e-1b 两帧读出。self.src 记每个检测的来源。"""

    def __init__(self, pnet, vnet, vnet4, mode4, appearance, calib):
        super().__init__(pnet, vnet, appearance, calib)
        self.vnet4, self.mode4 = vnet4, mode4
        self.hist, self.src = [], []

    def __call__(self, a_cam, a_map, heading, positions, pillars, ego_disp):
        import mlx.core as mx
        cur = self.frame(a_cam, heading, positions, pillars)
        self.hist = (self.hist + [(cur, heading, np.asarray(ego_disp, float))])[-E4.NF:]
        first = len(self.hist) == 1
        prev, h_prev = (cur, heading) if first else self.hist[-2][:2]
        x = mx.array(t5.to_patches(np.stack([prev, cur])[None]))
        o4 = np.array(self.pnet(x))[0]
        use4 = len(self.hist) == E4.NF and all(abs(E.wrap(heading - h)) <= MAX_DH for _, h, _ in self.hist[:-1])
        use2 = not first and abs(E.wrap(heading - h_prev)) <= MAX_DH
        o10 = np.array(self.vnet4(mx.array(E4.to_patches4(np.stack([f for f, _, _ in self.hist])[None]))))[0] if use4 else None
        o7 = np.array(self.vnet(x))[0] if use2 else None
        h3 = self.hist[0][1]
        ego3 = sum(e for _, _, e in self.hist[1:]) if use4 else None
        z, zv, rr, self.src = [], [], [], []
        c, s = math.cos(heading), math.sin(heading)
        for p, comp, w in E.decode_with_comps(o4, self.centers, self.offs):
            z.append((a_map[0] + p[0] * c - p[1] * s, a_map[1] + p[0] * s + p[1] * c))
            rr.append(float(math.hypot(*p)))
            v, src = None, None
            if use4:
                if self.mode4 == "v3":
                    ro = E4.readout_ch(o10, comp, w, 7, 8, 9, E4.DR3, E4.DB3)
                    v = None if ro is None else E4.velocity_k(p, heading, h3, ro[0], ro[1], ego3, 3)
                else:
                    ro = E4.readout_ch(o10, comp, w, 4, 5, 6, E.DR_SCALE, E.DB_SCALE)
                    v = None if ro is None else E4.velocity_k(p, heading, h_prev, ro[0], ro[1], ego_disp, 1)
                src = None if v is None else "v4"
            if v is None and use2:
                ro = E.readout(o7, comp, w)
                v = None if ro is None else E.velocity_from(p, heading, h_prev, ro[0], ro[1], ego_disp)
                src = None if v is None else "v2"
            zv.append(v); self.src.append(src)
        return np.array(z).reshape(-1, 2), zv, rr


class ManagedTrackerV(t11c2b.ManagedTracker):
    """t11c2b.ManagedTracker，另收每个检测的速度读数（None 表示没有）与其每轴噪声。"""

    def _update4(self, k, q, v, sig, sigv):
        M = self.P.shape[0]
        X = np.concatenate([self.P[:, k], self.V[:, k]], 1)
        A = X - X.mean(0)
        Pxz = A.T @ A / (M - 1)
        R = np.diag([sig ** 2, sig ** 2, sigv ** 2, sigv ** 2])
        K = Pxz @ np.linalg.inv(Pxz + R)
        obs = np.concatenate([q, v])
        zp = obs + self.rng.normal(0.0, 1.0, (M, 4)) * np.array([sig, sig, sigv, sigv])
        X = X + (zp - X) @ K.T
        self.P[:, k], self.V[:, k] = X[:, :2], X[:, 2:]

    def step(self, z, a, heading, zv=None, sv=None):
        z = np.asarray(z, float).reshape(-1, 2)
        zv = [None] * len(z) if zv is None else zv
        cfg = self.cfg
        if self.P.shape[1]:
            self.P, self.V = t10.FL._predict(self.P, self.V, self.model, self.pillars, cfg, self.rng)
        sig = [self.sigma_fn(float(np.linalg.norm(q - a))) for q in z]
        assign = {}
        if self.P.shape[1] and len(z):
            mu = self.P.mean(0)
            dist = np.linalg.norm(z[:, None, :] - mu[None], axis=-1)
            for r, c in hungarian(dist):
                if dist[r, c] <= max(cfg.gate_base, 3 * sig[r]) + cfg.gate_grow * W.DT * (self.t - self.last[c]):
                    assign[r] = c
        hit = set(assign.values())
        for r in range(len(z)):
            if r in assign:
                k = assign[r]
                if zv[r] is None:
                    self._update(k, z[r], sig[r])
                else:
                    self._update4(k, z[r], np.asarray(zv[r], float), sig[r], sv[r])
                self.last[k] = self.t; self.hits[k] += 1; self.miss[k] = 0
            else:
                M = cfg.members
                newP = z[r] + self.rng.normal(0.0, sig[r], (M, 1, 2))
                if zv[r] is None:
                    ang = self.rng.uniform(0.0, 2 * math.pi, M)
                    spd = self.rng.uniform(*cfg.speed, M)
                    newV = np.stack([np.cos(ang) * spd, np.sin(ang) * spd], 1)[:, None, :]
                else:
                    newV = (np.asarray(zv[r], float) + self.rng.normal(0.0, sv[r], (M, 2)))[:, None, :]
                self.P = np.concatenate([self.P, newP], 1); self.V = np.concatenate([self.V, newV], 1)
                self.last.append(self.t); self.born.append(self.t); self.hits.append(1)
                self.conf.append(False); self.miss.append(0)
        mu = self.P.mean(0) if self.P.shape[1] else np.zeros((0, 2))
        keep = []
        for k in range(self.P.shape[1]):
            if not self.conf[k]:
                if self.hits[k] >= t11c2b.CONFIRM_HITS:
                    self.conf[k] = True
                elif self.t - self.born[k] >= t11c2b.CONFIRM_WINDOW - 1:
                    continue
            elif k not in hit and self._in_region(mu[k], a, heading):
                self.miss[k] += 1
                if self.miss[k] >= t11c2b.DELETE_MISSES:
                    continue
            keep.append(k)
        if len(keep) != self.P.shape[1]:
            self.P, self.V = self.P[:, keep], self.V[:, keep]
            for name in ("last", "born", "hits", "conf", "miss"):
                setattr(self, name, [getattr(self, name)[k] for k in keep])
        self.t += 1


def predicted_contact(V, V2, dv=CONTACT_DV):
    """第 2a 步第三轮 c：滤波预测前后的成员速度 V、V2 [M, n, 2]；哪些跟踪至少有一个成员的速度被模型改了 > dv（墙、柱子反弹或盘盘项）。
    只用自己的跟踪、地图与模型。（冒烟后定：最初按离墙、柱子、别的跟踪的距离判，在真值上标出 34.5% 的盘·步，真接触只有 4.1%，太宽。）"""
    return (np.linalg.norm(np.asarray(V2) - np.asarray(V), axis=-1) > dv).any(0)


def is_fx_arm(arm):
    return arm.startswith(B2_MAIN + "_fx") and FX_RE.search(arm) is not None and FX_RE.search(arm).start() == len(B2_MAIN)


def fx_opts(arm):
    """阶段 C1-d 第 2 步：M_fx{选项} 的跟踪器选项；不是修法臂返回 None。"""
    if "_fx" not in arm:
        return None
    if not is_fx_arm(arm):
        raise ValueError(f"修法记号只接在 {B2_MAIN} 后面、放在最后：{arm}")
    toks = FX_TOK.findall(FX_RE.search(arm).group(1))
    kinds = [t[0] for t in toks]
    if len(set(kinds)) != len(kinds) or sum(k in kinds for k in "rmj") > 1 or ("c" in kinds and "y" in kinds):
        raise ValueError(f"修法选项重复，或 r、m、j 同用，或 c 与 y 同用：{arm}")
    if any(k in kinds for k in "bhf") and "w" not in kinds:
        raise ValueError(f"b、h、f 要配 w：{arm}")
    o = {"q_vel": None, "q_pos": None, "young": None, "solo": False, "nopose": False, "robust": False, "maneuver": False,
         "known": False, "merge_r": None, "contact_v": None, "man_d2": None, "look": False,
         "ls_thr": None, "ls_contact": False, "ls_win": None, "ls_fuse": False}
    for t_ in toks:
        if t_[0] == "q":
            o["q_vel"] = int(t_[1:]) / 100
        elif t_[0] == "p":
            o["q_pos"] = int(t_[1:]) / 1000
        elif t_[0] == "y":
            o["young"] = int(t_[1:])
        elif t_[0] == "d":
            o["merge_r"] = int(t_[1:]) / 100
        elif t_[0] == "c":
            o["contact_v"] = int(t_[1:]) / 100
        elif t_[0] == "j":
            o["maneuver"], o["man_d2"] = True, float(int(t_[1:]))
        elif t_[0] == "w":
            o["ls_thr"] = float(int(t_[1:]))
        elif t_[0] == "h":
            o["ls_win"] = int(t_[1:])
        else:
            o[{"n": "nopose", "r": "robust", "m": "maneuver", "k": "known", "s": "solo", "l": "look", "b": "ls_contact", "f": "ls_fuse"}[t_]] = True
    if (o["q_vel"] is not None and not 0 < o["q_vel"] <= 1) or (o["merge_r"] is not None and not 0 < o["merge_r"] < 0.6) \
            or (o["q_pos"] is not None and not 0 <= o["q_pos"] <= 0.1) or (o["young"] is not None and not 1 <= o["young"] <= 30) \
            or (o["contact_v"] is not None and not 0 < o["contact_v"] <= 1) or (o["man_d2"] is not None and not 1 <= o["man_d2"] <= 30) \
            or (o["ls_thr"] is not None and not 1 <= o["ls_thr"] <= 30) or (o["ls_win"] is not None and not 3 <= o["ls_win"] <= 60):
        raise ValueError(f"q、c 要在 (0, 1]、d 要在 (0, 0.6)、p 要在 [0, 0.1]、y、j、w 要在 [1, 30]、h 要在 [3, 60] 内：{arm}")
    return o


class LsBorn(int):
    """第五轮 w：带编号 uid 的出生步。跟踪删、并时 born 随之重排，编号跟着走，对上 ls_seg 里这条跟踪的当前分段。"""


def ls_line(seg, t, dt):
    """seg：[(步, 位置 [2], σ²)]，至少 2 个点；按 p = c0 + v (步 − t) dt 做最小二乘（不加权，同第四轮上限列 ls）。
    返回 (c0, v, c0 的每轴方差, v 的每轴方差)；方差按分段里 σ² 的均值算。"""
    tau = (np.array([q[0] for q in seg], float) - t) * dt
    A = np.stack([np.ones_like(tau), tau], 1)
    coef = np.linalg.lstsq(A, np.stack([q[1] for q in seg]), rcond=None)[0]
    tb, s2 = tau.mean(), float(np.mean([q[2] for q in seg]))
    sxx = float(((tau - tb) ** 2).sum())
    return coef[0], coef[1], s2 * (1.0 / len(tau) + tb ** 2 / sxx), s2 / sxx


def ls_break(seg, t, q, s2, thr, dt):
    """新检测 q（这一步 t，σ² = s2）离当前分段的直线太远就断段：d² = |q − ĉ|² /(s2 + ĉ 的方差) > thr；分段不到 2 个点不判。"""
    if len(seg) < 2:
        return False
    c0, _, var, _ = ls_line(seg, t, dt)
    r = np.asarray(q, float) - c0
    return float(r @ r) / (s2 + var) > thr


class TrackerFix(t11c2b.ManagedTracker):
    """阶段 C1-d 第 2 步的修法候选：t11c2b.ManagedTracker 加 fx_opts 的选项；选项全关时与原样逐位相同。
    第五轮 w 只改预报（predict）用的速度，滤波状态、关联与轨迹管理照旧，也不耗随机数。"""

    def __init__(self, model, pillars, rng, sigma_fn, region, opts):
        cfg = t10.FL.FilterConfig()
        if opts["q_vel"] is not None:
            cfg = dataclasses.replace(cfg, q_vel=opts["q_vel"])
        if opts["q_pos"] is not None:
            cfg = dataclasses.replace(cfg, q_pos=opts["q_pos"])
        super().__init__(model, pillars, rng, sigma_fn, region, cfg)
        self.opts = opts
        if opts["ls_thr"] is not None and FEAT:
            raise RuntimeError("w 与 FEAT 不同用：都给出生步挂编号")
        self.ls_seg, self._ls_uid, self.ls_used = {}, 0, [0, 0]   # 第五轮 w：各跟踪的当前分段；预报里用拟合速度的次数、总次数
        self._ls_now, self._ls_pc = [], None

    def _filter_model(self, base, q_vel):
        """滤波预测（只在 step 里用）：s 时每条跟踪单独推（不用盘盘项）；y 时年轻跟踪不加速度过程噪声，其余加 q_vel；
        c 时模型预测到接触的跟踪（predicted_contact）速度过程噪声换成 c，其余加 q_vel。
        规划用的预报 predict() 仍用原模型一起推。"""
        o = self.opts

        def f(P, V, pillars):
            M_, n_ = P.shape[:2]
            out = base(P.reshape(M_ * n_, 1, 2), V.reshape(M_ * n_, 1, 2), pillars) if o["solo"] else base(P, V, pillars)
            if len(out) != 2:
                raise RuntimeError("s、y 只接均值模型")
            P2, V2 = (np.asarray(x).reshape(M_, n_, 2) for x in out)
            if o["young"] is not None:
                old = np.array([self.t - b > o["young"] for b in self.born], float)[None, :, None]
                V2 = V2 + self.rng.normal(0.0, q_vel, V2.shape) * old
            if o["contact_v"] is not None:
                sd = np.where(predicted_contact(V, V2), o["contact_v"], q_vel)[None, :, None]
                V2 = V2 + self.rng.normal(0.0, 1.0, V2.shape) * sd
            return P2, V2
        return f

    def _contact_watch(self, inner):
        """第五轮 b：只看不改。滤波预测前后各跟踪成员速度的均值变了 > CONTACT_DV，记为模型预测到这条跟踪接触。"""
        def f(P, V, pillars):
            out = inner(P, V, pillars)
            self._ls_pc = np.linalg.norm(np.asarray(out[1]).mean(0) - np.asarray(V).mean(0), axis=-1) > CONTACT_DV
            return out
        return f

    def _ls_after(self, z, a, uids):
        """第五轮 w：super().step 之后、合并之前。uids 是这一步开始时各跟踪的编号（_update 的 k 按这个序号）。"""
        t_now, thr, win, dt = self.t - 1, self.opts["ls_thr"], self.opts["ls_win"], W.DT
        if self._ls_pc is not None:
            for k in np.flatnonzero(self._ls_pc):
                self.ls_seg[uids[k]] = []
        used = set()
        for k, q, s2 in self._ls_now:
            rows = [r for r in range(len(z)) if r not in used and np.array_equal(z[r], q)]
            if not rows:
                raise RuntimeError("更新用的检测不在这一步的检测里")
            used.add(rows[0])
            seg = self.ls_seg[uids[k]]
            if ls_break(seg, t_now, q, s2, thr, dt):
                seg = []
            seg = seg + [(t_now, q, s2)]
            self.ls_seg[uids[k]] = [x for x in seg if x[0] > t_now - win] if win else seg
        new = [k for k, b in enumerate(self.born) if type(b) is int]
        free = [r for r in range(len(z)) if r not in used]
        if len(new) != len(free):
            raise RuntimeError(f"新跟踪 {len(new)} 条，没配上的检测 {len(free)} 个")
        for k, r in zip(new, free):
            b = LsBorn(self.born[k]); b.uid = self._ls_uid; self._ls_uid += 1
            self.born[k] = b
            self.ls_seg[b.uid] = [(t_now, z[r].copy(), self.sigma_fn(float(np.linalg.norm(z[r] - a))) ** 2)]

    def forecast_v(self, ks):
        """预报用的速度 [len(ks), 2] 与哪些用了拟合；不开 w 时就是成员速度的均值。
        f：分段有 2 个点起，拟合速度（每轴方差 σ̄²/Sxx）与成员速度（成员协方差）按逆方差加权；不开 f 时要 LS_NMIN 个点、直接换。"""
        v = self.V[:, ks].mean(0)
        used = np.zeros(len(ks), bool)
        if self.opts["ls_thr"] is None:
            return v, used
        t_now, fuse = self.t - 1, self.opts["ls_fuse"]
        for i, k in enumerate(ks):
            seg = self.ls_seg.get(self.born[k].uid, ())
            if len(seg) >= (2 if fuse else LS_NMIN):
                _, vl, _, var_v = ls_line(seg, t_now, W.DT)
                if fuse:
                    wf = np.linalg.inv(np.cov(self.V[:, k].T) + np.eye(2) * 1e-9)
                    wl = np.eye(2) / var_v
                    vl = np.linalg.solve(wf + wl, wf @ v[i] + wl @ vl)
                v[i], used[i] = vl, True
        return v, used

    def predict(self, steps):
        if self.opts["ls_thr"] is None:
            return super().predict(steps)
        ks = self.confirmed()
        if not ks:
            return np.zeros((steps, 0, 2))
        v, used = self.forecast_v(ks)
        self.ls_used[0] += int(used.sum()); self.ls_used[1] += len(ks)
        p, v = self.P[:, ks].mean(0, keepdims=True), v[None]
        out = []
        for _ in range(steps):
            p, v = self.model(p, v, self.pillars)[:2]
            out.append(p[0])
        return np.stack(out)

    def _update(self, k, q, sig):
        if self.opts["ls_thr"] is not None:               # 第五轮 w：记下这一步谁用了哪个检测（σ 取放宽前的）
            self._ls_now.append((k, np.asarray(q, float).copy(), float(sig) ** 2))
        if self.opts["robust"] or self.opts["maneuver"]:
            Hx = self.P[:, k]
            nu = q - Hx.mean(0)
            d2 = float(nu @ np.linalg.solve(np.cov(Hx.T) + np.eye(2) * sig ** 2, nu))
            if d2 > (self.opts["man_d2"] or ROBUST_D2):        # j{n}：机动放宽的门限换成 d² > n
                if self.opts["robust"]:                  # 离群：观测方差乘 d² / 9.21
                    sig = sig * math.sqrt(d2 / ROBUST_D2)
                else:                                     # 机动：先放宽这条跟踪的速度
                    self.V[:, k] = self.V[:, k] + self.rng.normal(0.0, MANEUVER_SV, self.V[:, k].shape)
        super()._update(k, q, sig)

    def step(self, z, a, heading, shift=None):
        ls = self.opts["ls_thr"] is not None
        if shift is not None and self.P.shape[1]:          # 已知修正平移：估计位姿被柱子、被挡修正跳了多少，跟踪跟着平移
            self.P = self.P + np.asarray(shift, float)
            if ls:                                        # 分段里的点也跟着平移
                self.ls_seg = {u: [(t_, q + np.asarray(shift, float), s2) for t_, q, s2 in seg] for u, seg in self.ls_seg.items()}
        if ls:
            self._ls_now, self._ls_pc = [], None
            uids = [b.uid for b in self.born]
        model, cfg = self.model, self.cfg
        try:
            if self.opts["solo"] or self.opts["young"] is not None or self.opts["contact_v"] is not None:
                self.model = self._filter_model(model, cfg.q_vel)
                if self.opts["young"] is not None or self.opts["contact_v"] is not None:
                    self.cfg = dataclasses.replace(cfg, q_vel=0.0)    # 速度过程噪声改由 _filter_model 按年龄或快要接触加
            if ls and self.opts["ls_contact"]:
                self.model = self._contact_watch(self.model)
            super().step(z, a, heading)
        finally:
            self.model, self.cfg = model, cfg
        if ls:
            self._ls_after(np.asarray(z, float).reshape(-1, 2), np.asarray(a, float), uids)
        if self.opts["merge_r"] is not None and self.P.shape[1] > 1:
            mu = self.P.mean(0)
            order = sorted(range(mu.shape[0]), key=lambda k: (not self.conf[k], -self.hits[k], self.born[k], k))
            keep = []
            for k in order:
                if all(np.linalg.norm(mu[k] - mu[j]) >= self.opts["merge_r"] for j in keep):
                    keep.append(k)
            if len(keep) < mu.shape[0]:
                keep.sort()
                self.P, self.V = self.P[:, keep], self.V[:, keep]
                for name in ("last", "born", "hits", "conf", "miss"):
                    setattr(self, name, [getattr(self, name)[k] for k in keep])
        if ls:                                            # 删掉、并掉的跟踪的分段不再留
            live = {b.uid for b in self.born}
            self.ls_seg = {u: seg for u, seg in self.ls_seg.items() if u in live}


def forecast_err(mu, pred, ep, t, a_true, a_est):
    """阶段 C1-d 第 2 步的预测偏离：已确认跟踪的均值 mu [k, 2] 与它们一起往前推的 pred [H, k, 2]。
    返回 [(跟踪序号, 真盘序号, 12 步里最大误差, 第 6 步误差, 第 12 步误差)]，只取离自己 3 米内、一对一配上的真盘；
    未来位置换到这一步的估计坐标系；回合剩下不到 H 步时不算。只读，不耗随机数。"""
    if t + t10.H >= len(ep.steps) or not len(mu):
        return []
    truth = ep.steps[t].positions
    tm = truth - a_true + a_est
    fut = np.stack([ep.steps[t + s].positions for s in range(1, t10.H + 1)]) - a_true + a_est
    out = []
    for k, j in match_tracks(mu, tm):
        if np.linalg.norm(truth[j] - a_true) > PM_R:
            continue
        e = np.linalg.norm(pred[:, k] - fut[:, j], axis=-1)
        out.append((k, j, float(e.max()), float(e[5]), float(e[-1])))
    return out


def log_pm(rec, tracker, pred, ep, t, a_true, a_est):
    """回路里的预测偏离率（只记录）：rec["pm"] = [配上的近处真盘次数, 偏离次数]。"""
    ks = tracker.confirmed()
    mu = tracker.P[:, ks].mean(0) if ks else np.zeros((0, 2))
    pm = rec.setdefault("pm", [0, 0])
    for x in forecast_err(mu, pred, ep, t, a_true, a_est):
        pm[0] += 1; pm[1] += x[2] > PM_THR


def map_stats(est_map, true_pil):
    """回合结束时自建柱子地图的质量：每个地图条目到最近真柱子的柱心与半径误差；> 1.0 的算假柱子；没被覆盖的真柱子算漏掉。"""
    tp_ = np.array([(cx, cy) for cx, cy, _ in true_pil]).reshape(-1, 2)
    ce, re_, phantom = [], [], 0
    for m in est_map:
        d = np.linalg.norm(tp_ - np.array(m[:2]), axis=-1)
        j = int(np.argmin(d))
        if d[j] > 1.0:
            phantom += 1
        else:
            ce.append(float(d[j])); re_.append(abs(float(m[2]) - float(true_pil[j][2])))
    missing = sum(1 for q in tp_ if not est_map or min(np.hypot(*(np.array(m[:2]) - q)) for m in est_map) > 1.0)
    return {"center_err": ce, "radius_err": re_, "phantom": phantom, "missing": missing}


def contact_class(ep, t, j):
    disk = other = False
    for s in range(t, min(t + CF_H, len(ep.steps) - 1)):
        for kind, i, k in ep.steps[s].contacts:
            if kind == "disk" and j in (i, k):
                disk = True
            elif kind != "disk" and i == j:
                other = True
    return "disk" if disk else ("wall_pillar" if other else "none")


def record(tracker, rec, t, ep, a_true, a_est, cf_models):
    truth, vtrue = ep.steps[t].positions, ep.steps[t].velocities
    truth_map = truth - a_true + a_est
    ks = [k for k in tracker.confirmed() if tracker.t - 1 - tracker.last[k] < t11c2.ACTIVE]
    mu, vmu = (tracker.P.mean(0), tracker.V.mean(0)) if tracker.P.shape[1] else (np.zeros((0, 2)), np.zeros((0, 2)))
    prev_near = {}
    for j, q in enumerate(truth):
        if np.linalg.norm(q - a_true) > t11c2.COVER_R:
            continue
        rec["near"] += 1
        if ks:
            d = np.linalg.norm(mu[ks] - truth_map[j], axis=-1)
            i = int(np.argmin(d))
            if d[i] <= t11c2.COVER_D:
                ve = float(np.linalg.norm(vmu[ks[i]] - vtrue[j]))
                rec["trk"].append((tracker.t - 1 - tracker.born[ks[i]], ve)); prev_near[j] = ve
    if cf_models and ks and t + CF_H < len(ep.steps):
        conf = tracker.confirmed()
        fut = ep.steps[t + CF_H].positions - a_true + a_est
        pairs = []
        for k in ks:
            d = np.linalg.norm(truth_map - mu[k], axis=-1)
            j = int(np.argmin(d))
            if d[j] <= t11c2.COVER_D:
                pairs.append((conf.index(k), j))
        if pairs:
            for name, m in cf_models.items():
                p, v = mu[conf][None], vmu[conf][None]
                for _ in range(CF_H):
                    p, v = m(p, v, tracker.pillars)[:2]
                for ci, j in pairs:
                    rec["cf"].append((name, contact_class(ep, t, j), float(np.linalg.norm(p[0, ci] - fut[j]))))
    return prev_near


def run_struct(ep, start, goal, model, rng, cf_models, lk=None, wl=None, fov180=False):
    """照抄 t11c2b.run_episode 的 struct90m（同 t11e_diag），只多记录。lk：修复 R7 的 L（弧度），None 即原样；
    wl：修复 R7-b 的每步转速上限（弧度），None 即不限。fov180（阶段 C3）：检测与可靠区换成 t11c2b 的 struct180m（180°、7 米）。"""
    rec = {"near": 0, "trk": [], "cf": [], "n_look": 0, "n_lag": 0}
    pil = ep.pillars
    field = t10.distance_field(goal, pil)
    a = start.copy()
    heading = math.atan2(goal[1] - a[1], goal[0] - a[0])
    body, neck = heading, 0.0                             # 修复 R7-b：身体朝向与脖子角
    tracker = t11c2b.ManagedTracker(model, pil, rng, lambda r: W.SIGMA, t11c2b.REGION["struct180m" if fov180 else "struct90m"])
    for t in range(t10.MAX_STEPS):
        z = (t10.detect if fov180 else t11c2.detect90)(a, heading, ep.steps[t].positions, pil, rng)
        tracker.step(z, a, heading)
        prev_near = record(tracker, rec, t, ep, a, a, cf_models)
        pred = tracker.predict(t10.H)
        log_pm(rec, tracker, pred, ep, t, a, a)            # 阶段 C1-d 第 2 步：只记录
        if AUDIT:                                         # 修复 R5-b：只记录
            audit_tracks(tracker, ep.steps[t].positions, a, heading, rec)
        h, s = t10.plan(a, goal, field, pil, pred)
        if lk is not None:                                # 修复 R7：同 run_full 的规则，规划换成 t10.plan
            fwd = h if s > 0 else heading
            a_next = a + np.array([math.cos(h), math.sin(h)]) * s
            gaze, tgt = choose_gaze(tracker, a, a_next, fwd, t10.plan(a, goal, field, pil, np.zeros((t10.H, 0, 2))), (h, s), pred, lk)
            rec["n_look"] += tgt is not None
        if TRACE:                                         # 修复 R5：只记录；真值位姿，P = 0，容差 0.4
            rec.setdefault("trace", []).append(trace_row(t, a, a, 0.0, h, s, goal, t10.REACH, plan_diag(a, goal, field, pil, pred),
                                                         int(pred.shape[1]), len(pil)) + [0, -1.0])
        if s > 0:
            heading = h
            a = a + np.array([math.cos(h), math.sin(h)]) * s
            body = h
        if lk is not None:
            if wl is None:
                heading = gaze
            else:                                         # 修复 R7-b
                neck, heading = neck_step(neck, body, gaze, wl)
                rec["n_lag"] += abs(E.wrap(heading - gaze)) > 1e-6
        dn = np.linalg.norm(ep.steps[t + 1].positions - a, axis=-1)
        rec["steps"] = t + 1                              # 修复 R5-b：用了几步
        if dn.min() < t10.HIT:
            return "collision", rec, int(np.argmin(dn)) in prev_near
        if np.linalg.norm(a - goal) < t10.REACH:
            return "success", rec, None
    return "timeout", rec, None


def run_full(arm, ep, start, goal, model, pnet, vnet, rng, calib, sig_table, sigv_table, cf_models, v4=None, g=None, rng_m=None):
    """照抄 t11d.run_full；带 _v 的臂换成 VelDetector + ManagedTrackerV；带 _v4 的臂换成 VelDetector4
    （v4 = (vnet4, mode4, σ_v4 表)）。"""
    vel = "_v" in arm.replace("_vp", "")                 # _vp（视觉柱子）不是速度读出
    use4 = "_v4" in arm
    rec = {"near": 0, "trk": [], "cf": [], "pose_err": [], "n_det": 0, "n_vel": 0, "vel_read_err": [],
           "n_vel4": 0, "vel_read_err4": [], "det_err": [], "blocked": 0, "n_pose_fix": 0, "seam": [], "n_merge": 0}
    last_h = None
    true_pil = ep.pillars
    a_true = start.copy()
    a_est, P = start.copy(), 0.0
    heading = math.atan2(goal[1] - start[1], goal[0] - start[0])
    body, neck = heading, 0.0                             # 修复 R7-b：身体朝向与脖子角
    est_map: list[list] = []
    sig_c, sig_s = sig_table
    tp = "_tp" in arm                                     # 放大计划 A2：每步把估计位姿换成真值位姿（诊断）
    km = "_km" in arm                                     # 修复 R1：规划和跟踪器用已知的全部柱子（位姿修正仍用自建地图）
    r7 = "_r7" in arm                                     # 修复 R1：跟踪区域换成 struct90m 的 7 米
    pl = "_pl" in arm                                     # 修复 R1-c：规划用 t10.plan
    nn = "_nn" in arm                                     # 修复 R1-c：真实移动不加执行噪声
    eq = "_eq" in arm                                     # 修复 R1-c：与 run_struct 对齐随机数流
    r40t = "_r40t" in arm                                 # 修复 R2：到达容差固定 0.4，保留平手项
    mk = re.search(r"_at(\d+)", arm)                      # 修复 R2：到达容差随位姿方差调整
    at_k = int(mk.group(1)) / 10 if mk else None
    rec["pose_cal"] = []                                  # 修复 R2：离目标（估计）1.5 米内的 (估计离目标, 位姿误差, √P)
    bk = "_bk" in arm                                     # 修复 R3 诊断：被真柱子挡住时估计位姿也不走（理想的碰触感知）
    mp = "_mp" in arm                                     # 修复 R3 诊断：位姿修正用柱子的真实位置（理想地图，只用于修正；自建地图照建、照用于规划）
    rec["pose_blk"] = []                                  # 修复 R3：同 pose_cal 的步，(位姿误差, 离上次被挡的步数；没被挡过记 -1)
    blk_t, blk_run, blk_max = -1, 0, 0                    # 修复 R3：上次被挡的步、连着被挡的步数、最长连续
    rec["first_blk"] = -1
    gp = "_gp" in arm                                     # 修复 R5-b 诊断：理想的跟踪取舍
    tt = "_tt" in arm                                     # 修复 R5-b 诊断：理想的跟踪状态
    if (gp or tt) and vel:
        raise ValueError("_gp、_tt 不与速度读出同用")
    tv = "_tv" in arm                                     # 阶段 C1-d 诊断：配上的跟踪换成真速度，位置仍用估计
    ty = "_ty" in arm                                     # 阶段 C1-d 诊断：只把出生不到 TY_AGE + 1 步的配上跟踪换成真位置与真速度
    tf = "_tf" in arm                                     # 阶段 C1-d 诊断：理想的坐标一致，每步把全部跟踪平移估计位姿误差的变化
    if (tv or ty or tf) and not (gp and not tt and tv + ty + tf == 1):
        raise ValueError("_tv、_ty、_tf 只接在 _gp 上，彼此不同用，不与 _tt 同用")
    e_prev = None                                         # C1-d：上一次跟踪器更新时的估计位姿误差
    fx = fx_opts(arm)                                     # C1-d 第 2 步：修法候选
    if fx and (vel or gp or tt or tv or ty or tf):
        raise ValueError("_fx 不与速度读出、理想臂同用")
    if STREAM is not None:
        if arm != B2_MAIN:
            raise ValueError(f"只录 {B2_MAIN} 的检测流")
        STREAM.append([])
    mpm = re.search(r"_pm(\d+)", arm)                     # 修复 R6：按成员分布规划，p* = n / 100
    pstar = int(mpm.group(1)) / 100 if mpm else None
    if pstar is not None and not (0 < pstar < 1 and at_k is not None and not (gp or tt or vel)):
        raise ValueError("_pm 的 p* 要在 (0, 1) 内，只接在 _at 臂上，不与 _gp、_tt、速度读出同用")
    mlk = re.search(r"_lk(\d+)", arm)                     # 修复 R7：主动去看，相机最多偏离走的方向 L 度
    lk = math.radians(int(mlk.group(1))) if mlk else None
    if lk is not None and not (int(mlk.group(1)) <= 180 and at_k is not None and pstar is None and not vel):   # 阶段 C1-c：放开 _gp、_tt
        raise ValueError("_lk 的 L 要在 [0, 180] 内，只接在 _at 臂上，不与 _pm、速度读出同用")
    if fx and fx["look"] and lk is None:
        raise ValueError("修法 l 只接在带 _lk 的臂上")
    rec["n_look"] = 0
    mw = re.search(r"_w(\d+)", arm)                       # 修复 R7-b：脖子每步最多转 w 度（只接在 _lk 上）
    wl = math.radians(int(mw.group(1))) if mw else None
    if wl is not None and not (lk is not None and 1 <= int(mw.group(1)) <= 180):
        raise ValueError("_w 的 w 要在 [1, 180] 内，只接在 _lk 臂上")
    if lk is not None and (gp or tt) and wl is None:
        raise ValueError("_gp、_tt 与 _lk 同用时要带 _w（阶段 C1-c 只诊断限速的主臂）")
    rec["n_lag"] = 0
    mbd = re.search(r"_bd(\d+)", arm)                     # 修复 R4：被挡检测，先验 π = n / 1000
    bd_pi = int(mbd.group(1)) / 1000 if mbd else None
    if bd_pi is not None and not 0 < bd_pi < 1:
        raise ValueError("_bd 的先验要在 (0, 1) 内")
    bc = "_bc" in arm                                     # 修复 R4-b：同 _bd，先验按指令终点离自建地图障碍的余隙算
    if bc and bd_pi is not None:
        raise ValueError("_bc 与 _bd 只取一个")
    if bc:
        bd_pi = BC_FLOOR                                  # 占位，真正的先验每步按余隙算（last_pi）
    last_pi = None
    if bd_pi is not None and bk:
        raise ValueError("_bd 不与 _bk 同用")
    rec["bd"] = []                                        # 修复 R4：每次检验 [真的被挡, p0, 关联的柱子数, |cmd|, |新息|, √S1, 对数似然比]
    rec["n_move"] = 0
    last_cmd, last_blk = None, False                      # 修复 R4：上一步的指令位移与（只作记录的）真的被挡

    def fin():                                            # 修复 R3：回合结束时的 [真实离目标, 估计离目标, 位姿误差, 被挡次数, 最长连续被挡]
        rec["end"] = [float(np.linalg.norm(a_true - goal)), float(np.linalg.norm(a_est - goal)),
                      float(np.linalg.norm(a_est - a_true)), rec["blocked"], blk_max]
        rec["map"] = map_stats(used_map, true_pil)
    if eq and not (tp and km):
        raise ValueError("_eq 只能与 _tp、_km 同用")
    kf = "_kf" in arm                                     # 放大计划 A3-f：位姿与柱子的联合卡尔曼滤波
    kfp = "_kfp" in arm                                   # 放大计划 A3-g：待定柱子也当障碍进规划（不参与位姿修正）
    s90 = "_s90" in arm                                   # 放大计划 A3-g 对照：结构化柱子观测只给相机的 90° 视野、5.5 米以内
    vp = "_vp" in arm or kf                               # 放大计划 A3：柱子观测换成视觉检测
    if kf:
        KX, KS = start.astype(float).copy(), np.zeros((2, 2))   # 状态：位姿，再接各转正柱子的位置
        k_rad, k_tent = [], []                                # 转正柱子的半径与次数；待定 [x, y, 半径, 次数, 最后一步, 漏看]
    vpnf = "_vpnf" in arm                                 # 放大计划 A3-e
    vpn = "_vpn" in arm                                   # 放大计划 A3-d（_vpnf 也算）
    vpm = "_vpm" in arm or vpn                            # 放大计划 A3-c：视觉柱子加待定、细化、限距
    rig = "_c180" in arm                                  # 阶段 C3：云台上两台相机，180°
    half_v = math.pi / 2 if rig else math.pi / 4          # 视觉柱子「该看到没看到」的半视野
    if rig and not ("_gc" in arm and not vel and not kf and not (vp and not vpn)):
        raise ValueError("_c180 只接在 _gc 臂上，不与速度读出、_kf 同用；视觉柱子只接 _vpn")
    if (mp or bd_pi is not None) and (vp or kf) and not (bd_pi is not None and not mp and vpn and not kf):
        raise ValueError("_mp 只用于结构化柱子观测；_bd、_bc 与视觉柱子同用只接 _vpn（阶段 C3）")
    if bd_pi is not None and (tp or eq):
        raise ValueError("_bd 不与 _tp、_eq 同用")
    if vp:
        spc, sps = g["sig_p"]
        spc, sps = np.asarray(spc, float), np.asarray(sps, float)

        def sp_fn(r):
            if vpnf and len(spc) >= 2 and r > spc[-1]:            # A3-e：超出拟合范围按最后两档线性外推
                return float(sps[-1] + (sps[-1] - sps[-2]) / (spc[-1] - spc[-2]) * (r - spc[-1]))
            return float(np.interp(r, spc, sps))
    pmode = PMODE.get(diag_base(arm))
    if pmode == "p50":
        sig_s = np.maximum(W.SIGMA, 0.5 * np.asarray(sig_s))
    elif pmode in ("pstruct", "detstruct"):
        sig_c, sig_s = np.array([0.0, 1.0]), np.array([W.SIGMA, W.SIGMA])
    gmode = "_g" in arm
    if gmode:
        gcl = "_gc" in arm                                   # g = {"net", "cal", "sig": {"mean", "cluster"}}
        sig_c, sig_s = g["sig"]["cluster" if gcl else "mean"]
        if "_sig" in arm:                                    # T11g-3 诊断：σ(r) 整体放大，如 full_g_sig2
            sig_s = np.asarray(sig_s) * float(arm.split("_sig")[1].split("_")[0])
    pose_var = [0.0]
    nopose = bool(fx and fx["nopose"])                    # C1-d 第 2 步 n：观测噪声不加位姿方差
    sigma_fn = lambda r: float(math.sqrt(np.interp(r, sig_c, sig_s) ** 2 + (0.0 if nopose else pose_var[0])))  # noqa: E731
    shift = t5.SHIFT_ALL if arm.endswith("_shift") else None
    if vel:
        tracker = ManagedTrackerV(model, t11a.pad_pillars(()), rng, sigma_fn, t11c2b.REGION["struct90m" if r7 else "vism"])
        vc, vs = sigv_table
        sigv_fn = lambda r: float(math.sqrt(np.interp(r, vc, vs) ** 2 + (t11a.MOTION_SIGMA / W.DT) ** 2))  # noqa: E731
        if use4:
            vnet4, mode4, (vc4, vs4) = v4
            det = VelDetector4(pnet, vnet, vnet4, mode4, shift, calib)
            k4 = 3 if mode4 == "v3" else 1                     # 3 步位移的里程计噪声：σ·√3 /(3·DT)
            sigv4_fn = lambda r: float(math.sqrt(np.interp(r, vc4, vs4) ** 2  # noqa: E731
                                                 + (t11a.MOTION_SIGMA * math.sqrt(k4) / (k4 * W.DT)) ** 2))
        else:
            det = VelDetector(pnet, vnet, shift, calib)
    else:
        reg_ = RIG_REGION if rig else t11c2b.REGION["struct90m" if r7 else "vism"]   # 阶段 C3：两台相机时可靠区 180°、5 米
        if rig and (r7 or fx):
            raise ValueError("_c180 不与 _r7、修法臂同用")
        tracker = (TrackerFix(model, t11a.pad_pillars(()), rng, sigma_fn, reg_, fx) if fx else
                   t11c2b.ManagedTracker(model, t11a.pad_pillars(()), rng, sigma_fn, reg_))
        det = ((RigDetector if rig else GDetector)(pnet, g["net"], shift, g["cal"], TG3.raw_Gc if gcl else TG.raw_G,
                                                    g.get("pilnet") if vp else None) if gmode
               else t11c2.VisualDetector(pnet, shift, calib))
    field, field_key = None, None
    ego_disp = np.zeros(2)
    a_ref = a_est.copy()                                  # C1-d 第 2 步 k：上一步走完时的估计位姿；到跟踪器更新时的差 = 柱子与被挡修正
    for t in range(t10.MAX_STEPS):
        truth = ep.steps[t].positions
        p0_t = None                                       # 修复 R5：这一步被挡检验的 p0（只作记录）
        if tp:
            a_est, P = a_true.copy(), 0.0
        if kf:
            discs_cam, pil_cam = det.observe(a_true, heading, truth, true_pil)
            ch, sh = math.cos(heading), math.sin(heading)
            for cen, rad, _ in pil_cam:
                rng_ = math.hypot(*cen)
                if rng_ > POSE_RANGE:
                    continue
                zr = np.array([cen[0] * ch - cen[1] * sh, cen[0] * sh + cen[1] * ch])   # 柱心减位姿，世界方向
                Rm = sp_fn(rng_) ** 2
                a = KX[:2]
                nl = len(k_rad)
                if nl:
                    dl = [float(np.hypot(*(KX[2 + 2 * q:4 + 2 * q] - (a + zr)))) for q in range(nl)]
                    q = int(np.argmin(dl))
                    if dl[q] < t11a.ASSOC:                    # 转正的柱子：联合更新位姿与全部柱子
                        n = len(KX)
                        H = np.zeros((2, n)); H[:, :2] = -np.eye(2); H[:, 2 + 2 * q:4 + 2 * q] = np.eye(2)
                        Sy = H @ KS @ H.T + Rm * np.eye(2)
                        Kg = KS @ H.T @ np.linalg.inv(Sy)
                        KX = KX + Kg @ (zr - (KX[2 + 2 * q:4 + 2 * q] - KX[:2]))
                        KS = (np.eye(n) - Kg @ H) @ KS
                        KS = 0.5 * (KS + KS.T)
                        k_rad[q][1] += 1; k_rad[q][0] += (max(rad, 0.1) - k_rad[q][0]) / k_rad[q][1]
                        rec["n_pose_fix"] += 1
                        continue
                g_ = a + zr
                dt_ = [float(np.hypot(*(np.array(m[:2]) - g_))) for m in k_tent]
                if dt_ and min(dt_) < t11a.ASSOC:
                    j = int(np.argmin(dt_)); m = k_tent[j]
                    m[3] += 1; m[0] += (g_[0] - m[0]) / m[3]; m[1] += (g_[1] - m[1]) / m[3]
                    m[2] += (max(rad, 0.1) - m[2]) / m[3]; m[4] = t
                    if m[3] >= CONFIRM_P:                     # 转正：用这一次观测加进状态
                        n = len(KX)
                        KX = np.concatenate([KX, KX[:2] + zr])
                        S2 = np.zeros((n + 2, n + 2)); S2[:n, :n] = KS
                        S2[:n, n:] = KS[:, :2]; S2[n:, :n] = KS[:2, :]
                        S2[n:, n:] = KS[:2, :2] + Rm * np.eye(2)
                        KS = S2
                        k_rad.append([m[2], 1])
                        k_tent[j] = None
                    k_tent = [x for x in k_tent if x is not None]
                else:
                    k_tent.append([g_[0], g_[1], max(rad, 0.1), 1, t, 0])
            for m in k_tent:                                  # 漏看：该看到没看到（同 _vpn）
                if m[4] == t:
                    continue
                d_ = np.array(m[:2]) - KX[:2]
                if abs(E.wrap(math.atan2(d_[1], d_[0]) - heading)) <= math.pi / 4 and np.hypot(*d_) <= POSE_RANGE:
                    m[5] += 1
            k_tent = [m for m in k_tent if m[5] < MISS_P]
            a_est, P = KX[:2].copy(), float(np.trace(KS[:2, :2]) / 2)
        elif vp:
            discs_cam, pil_cam = det.observe(a_true, heading, truth, true_pil)
            ch, sh = math.cos(heading), math.sin(heading)
            if bd_pi is not None and last_cmd is not None:   # 阶段 C3：视觉柱子的被挡检验，观测噪声 σ_p(r)，只和转正的柱子配对
                pairs = []
                for cen, rad, _ in pil_cam:
                    rng_ = math.hypot(*cen)
                    if rng_ > POSE_RANGE:
                        continue
                    rel = np.array([cen[0] * ch - cen[1] * sh, cen[0] * sh + cen[1] * ch])
                    guess = a_est + rel
                    conf_ = [m for m in est_map if m[5]]
                    m = min(conf_, key=lambda m: np.hypot(*(np.array(m[:2]) - guess)), default=None)
                    if m is not None and np.hypot(*(np.array(m[:2]) - guess)) < t11a.ASSOC:
                        pairs.append((m[:2], rel, sp_fn(rng_) ** 2 + m[3]))
                got = blocked_update(pairs, a_est, P, last_cmd, last_pi if bc else bd_pi)
                if got is not None:
                    a_est, P, p0_t, row_ = got
                    rec["bd"].append([bool(last_blk)] + row_)
            for cen, rad, _ in pil_cam:
                rng_ = math.hypot(*cen)
                if vpm and rng_ > (FAR_RANGE if vpnf else POSE_RANGE):
                    continue
                rel = np.array([cen[0] * ch - cen[1] * sh, cen[0] * sh + cen[1] * ch])
                sp2 = sp_fn(rng_) ** 2
                guess = a_est + rel
                if vpm:
                    j = min(range(len(est_map)), key=lambda i: np.hypot(*(np.array(est_map[i][:2]) - guess)), default=None)
                    if j is not None and np.hypot(*(np.array(est_map[j][:2]) - guess)) < t11a.ASSOC:
                        m = est_map[j]
                        if m[5]:                                  # 转正的柱子：先修正位姿
                            rec["n_pose_fix"] += 1
                            a_obs = np.array(m[:2]) - rel
                            Rv = sp2 + m[3]
                            a_est = (a_est * Rv + a_obs * P) / (P + Rv) if P + Rv > 0 else a_est
                            P = P * Rv / (P + Rv)
                        ov = P + sp2                              # 再按方差加权细化柱子位置
                        obs = a_est + rel
                        m[0], m[1] = (np.array(m[:2]) * ov + obs * m[3]) / (m[3] + ov)
                        m[3] = m[3] * ov / (m[3] + ov)
                        m[4] += 1
                        m[2] += (max(rad, 0.1) - m[2]) / m[4]
                        m[6] = t
                        if not m[5] and m[4] >= (CONFIRM_PF if vpnf else CONFIRM_P):
                            m[5] = 1
                    elif rng_ <= (POSE_RANGE if vpn else NEW_RANGE):
                        est_map.append([guess[0], guess[1], max(rad, 0.1), P + sp2, 1, 0, t, 0])
                    continue
                j = min(range(len(est_map)), key=lambda i: np.hypot(*(np.array(est_map[i][:2]) - guess)), default=None)
                if j is not None and np.hypot(*(np.array(est_map[j][:2]) - guess)) < t11a.ASSOC:
                    rec["n_pose_fix"] += 1
                    a_obs = np.array(est_map[j][:2]) - rel
                    Rv = sp2 + est_map[j][3]
                    a_est = (a_est * Rv + a_obs * P) / (P + Rv) if P + Rv > 0 else a_est
                    P = P * Rv / (P + Rv)
                    est_map[j][4] += 1
                    est_map[j][2] += (max(rad, 0.1) - est_map[j][2]) / est_map[j][4]
                else:
                    est_map.append([guess[0], guess[1], max(rad, 0.1), P + sp2, 1])
            if vpn:                                          # A3-d：该看到没看到才算漏看
                for m in est_map:
                    if m[5] or m[6] == t:
                        continue
                    d_ = np.array(m[:2]) - a_est
                    ang_ = abs(E.wrap(math.atan2(d_[1], d_[0]) - heading))
                    if ang_ <= half_v and np.hypot(*d_) <= POSE_RANGE:   # 阶段 C3：两台相机时 half_v = 90°
                        m[7] += 1
                est_map[:] = [m for m in est_map if m[5] or m[7] < MISS_P]
            elif vpm:                                        # 待定太久没再看到就删
                est_map[:] = [m for m in est_map if m[5] or t - m[6] <= DROP_P]
        obs = []                                          # 修复 R4：先生成这一步的全部柱子观测（随机数的消耗顺序不变），再修正
        for k in (() if vp or eq else t11a.visible_pillars(a_true, heading, true_pil)):
            if s90:
                d_ = np.array(true_pil[k][:2]) - a_true
                if abs(E.wrap(math.atan2(d_[1], d_[0]) - heading)) > math.pi / 4 or np.hypot(*d_) > POSE_RANGE:
                    continue
            if rng.random() < W.P_MISS:
                continue
            cx, cy, r = true_pil[k]
            obs.append((cx, cy, r, np.array([cx, cy]) - a_true + rng.normal(0, t11a.OBS_SIGMA, 2)))
        if bd_pi is not None and last_cmd is not None and obs:   # 修复 R4：上一步走了，检验是不是被挡
            pairs = []
            for cx, cy, r, rel in obs:
                guess = a_est + rel
                j = min(range(len(est_map)), key=lambda i: np.hypot(*(np.array(est_map[i][:2]) - guess)), default=None)
                if j is not None and np.hypot(*(np.array(est_map[j][:2]) - guess)) < t11a.ASSOC:
                    pairs.append((est_map[j][:2], rel, t11a.OBS_SIGMA ** 2 + est_map[j][3]))
            got = blocked_update(pairs, a_est, P, last_cmd, last_pi if bc else bd_pi)
            if got is not None:
                a_est, P, p0_t, row_ = got                   # 修复 R5：p0_t 只作记录
                rec["bd"].append([bool(last_blk)] + row_)
        for cx, cy, r, rel in obs:
            guess = a_est + rel
            j = min(range(len(est_map)), key=lambda i: np.hypot(*(np.array(est_map[i][:2]) - guess)), default=None)
            if j is not None and np.hypot(*(np.array(est_map[j][:2]) - guess)) < t11a.ASSOC:
                rec["n_pose_fix"] += 1
                if mp:
                    a_obs, Rv = np.array([cx, cy]) - rel, t11a.OBS_SIGMA ** 2
                else:
                    a_obs = np.array(est_map[j][:2]) - rel
                    Rv = t11a.OBS_SIGMA ** 2 + est_map[j][3]
                a_est = (a_est * Rv + a_obs * P) / (P + Rv) if P + Rv > 0 else a_est
                P = P * Rv / (P + Rv)
            else:
                est_map.append([guess[0], guess[1], r, P + t11a.OBS_SIGMA ** 2])
                if mp:                                       # 理想地图：新柱子也按真实位置修正
                    rec["n_pose_fix"] += 1
                    a_obs, Rv = np.array([cx, cy]) - rel, t11a.OBS_SIGMA ** 2
                    a_est = (a_est * Rv + a_obs * P) / (P + Rv)
                    P = P * Rv / (P + Rv)
        if kf:
            used_map = [[KX[2 + 2 * q], KX[3 + 2 * q], k_rad[q][0]] for q in range(len(k_rad))]
            if kfp:
                used_map = used_map + [[m[0], m[1], m[2]] for m in k_tent]
        else:
            used_map = [m for m in est_map if m[5]] if vpm and "_vpnp" not in arm else est_map   # _vpnp：待定的也进规划
        if km:                                            # 修复 R1：已知地图，只换规划与跟踪器用的柱子
            used_map = [list(c) for c in true_pil]
        pillars = tuple((m[0], m[1], m[2]) for m in used_map)
        tracker.pillars = t11a.pad_pillars(pillars)
        pose_var[0] = P
        if vel:
            z, zv, rr = det(a_true, a_est, heading, truth, true_pil, ego_disp)
            src = det.src if use4 else [None if v is None else "v2" for v in zv]
            sv = [sigv4_fn(r) if sr == "v4" else sigv_fn(r) for r, sr in zip(rr, src)]
            rec["n_det"] += len(z); rec["n_vel"] += sum(v is not None for v in zv)
            rec["n_vel4"] += sum(sr == "v4" for sr in src)
            tm = truth - a_true + a_est
            for q, v, sr in zip(z, zv, src):
                if v is None:
                    continue
                d = np.linalg.norm(tm - q, axis=-1); j = int(np.argmin(d))
                if d[j] <= t11c2.COVER_D and np.linalg.norm(truth[j] - a_true) <= t11c2.COVER_R:
                    e_ = float(np.linalg.norm(v - ep.steps[t].velocities[j]))
                    rec["vel_read_err"].append(e_)
                    if sr == "v4":
                        rec["vel_read_err4"].append(e_)
            tracker.step(z, a_est, heading, zv, sv)
        else:
            if gmode:
                z = det.to_map(discs_cam, a_est, heading) if vp else det(a_true, a_est, heading, truth, true_pil)
            elif pmode == "detstruct":
                z = t11c2.detect90(a_true, heading, truth, true_pil, rng)
                if not eq:
                    z = z - a_true + a_est
            else:
                z = t11d.vis_detect(det, a_true, a_est, heading, truth, true_pil)
                if pmode:
                    z = sharpen(z, truth - a_true + a_est, pmode, rng)
            log_det_err(rec, z, truth, a_true, a_est, 0.0 if last_h is None else abs(E.wrap(heading - last_h)), t,
                        heading if rig else None)
            if rig:
                rec["n_merge"] += det.last_merge
            last_h = heading
            if tf:                                        # C1-d：跟踪与这一步的检测对齐到同一个估计坐标系（真值，只作诊断）
                e_now = a_est - a_true
                if e_prev is not None and tracker.P.shape[1]:
                    tracker.P = tracker.P + (e_now - e_prev)
                e_prev = e_now
            if STREAM is not None:                        # C1-d 第 2a 步：只记录
                STREAM[-1].append({"t": t, "z": np.asarray(z, float).reshape(-1, 2).copy(), "a_est": a_est.copy(), "heading": float(heading),
                                   "P": float(P), "pil": tracker.pillars, "a_true": a_true.copy(),
                                   "delta": (a_est - a_ref).copy()})
            if fx:
                tracker.step(z, a_est, heading, (a_est - a_ref) if fx["known"] else None)
            else:
                tracker.step(z, a_est, heading)
        prev_near = record(tracker, rec, t, ep, a_true, a_est, cf_models)
        pred = tracker.predict(t10.H)
        log_pm(rec, tracker, pred, ep, t, a_true, a_est)  # C1-d 第 2 步：只记录
        if AUDIT or gp or tt:                             # 修复 R5-b：真盘换到估计坐标系里与跟踪比
            tm_ = truth - a_true + a_est
            if AUDIT:
                mt_ = audit_tracks(tracker, tm_, a_est, heading, rec)
                if FEAT:                                  # 修复 R5-c：只记录
                    tag_births(tracker, tm_)
                    feat_tracks(tracker, tm_, a_est, heading, t, pred, mt_, rec)
            else:
                ks_ = tracker.confirmed()
                mt_ = match_tracks(tracker.P[:, ks_].mean(0) if ks_ else np.zeros((0, 2)), tm_)
            if tt or tv or ty:
                js_ = [j for _, j in mt_]
                if js_:
                    p_, v_ = tm_[js_][None], np.asarray(ep.steps[t].velocities, float)[js_][None]
                    if tv or ty:                          # C1-d：估计的位置（_tv）或年长跟踪的估计状态（_ty）
                        ksc_ = tracker.confirmed()
                        kk_ = [ksc_[k] for k, _ in mt_]
                        pe_, ve_ = tracker.P[:, kk_].mean(0), tracker.V[:, kk_].mean(0)
                        if tv:
                            p_ = pe_[None].copy()
                        else:
                            old_ = np.array([tracker.t - 1 - tracker.born[k] > TY_AGE for k in kk_])
                            p_, v_ = p_.copy(), v_.copy()
                            p_[0, old_], v_[0, old_] = pe_[old_], ve_[old_]
                    out_ = []
                    for _ in range(t10.H):
                        p_, v_ = tracker.model(p_, v_, tracker.pillars)[:2]
                        out_.append(p_[0])
                    pred = np.stack(out_)
                else:
                    pred = np.zeros((t10.H, 0, 2))
            elif gp:
                pred = pred[:, [k for k, _ in mt_]]
        key = (len(used_map), tuple(round(v, 1) for m in used_map for v in m[:2]))
        if key != field_key:
            field, field_key = t10.distance_field(goal, pillars), key
        if np.linalg.norm(a_est - goal) < 1.5:
            rec["pose_cal"].append((float(np.linalg.norm(a_est - goal)), float(np.linalg.norm(a_est - a_true)), float(math.sqrt(P))))
            rec["pose_blk"].append((float(np.linalg.norm(a_est - a_true)), t - blk_t if blk_t >= 0 else -1))
        if at_k is not None:
            tol_ = min(REACH_HI, max(REACH_LO, REACH_HI - at_k * math.sqrt(P)))
            if pstar is not None:                         # 修复 R6
                h, s = plan_risk(a_est, goal, field, pillars, member_pred(tracker, t10.H), tol_, pstar)
            else:
                h, s = plan_tol(a_est, goal, field, pillars, pred, tol_)
        elif r40t:
            tol_ = REACH_HI
            h, s = plan_tol(a_est, goal, field, pillars, pred, REACH_HI)
        else:
            tol_ = t10.REACH if pl else REACH_LO
            h, s = (t10.plan if pl else t11a.plan)(a_est, goal, field, pillars, pred)
        if TRACE:                                         # 修复 R5：只记录
            rec.setdefault("trace", []).append(trace_row(t, a_true, a_est, P, h, s, goal, tol_,
                                                         plan_diag(a_est, goal, field, pillars, pred), int(pred.shape[1]), len(used_map)))
            rec["trace"][-1] += [0, -1.0 if p0_t is None else round(float(p0_t), 4)]
        if lk is not None:                                # 修复 R7：下一帧看哪（只用自己的跟踪、地图、估计位姿）
            fwd = h if s > 0 else heading
            a_next = a_est + np.array([math.cos(h), math.sin(h)]) * s
            pref = plan_tol(a_est, goal, field, pillars, np.zeros((t10.H, 0, 2)), tol_)
            gaze, tgt = choose_gaze(tracker, a_est, a_next, fwd, pref, (h, s), pred, lk, bool(fx and fx["look"]))
            rec["n_look"] += tgt is not None
        ego_disp = np.zeros(2)
        last_cmd, last_blk = None, False
        if s > 0:
            heading = h
            body = h                                      # 修复 R7-b
            cmd = np.array([math.cos(h), math.sin(h)]) * s
            ego_disp = cmd
            rec["n_move"] += 1
            last_cmd = cmd
            a_est = a_est + cmd
            if kf:
                KX[:2] += cmd
                KS[:2, :2] += t11a.MOTION_SIGMA ** 2 * np.eye(2)
            P += t11a.MOTION_SIGMA ** 2
            if bc:                                       # 修复 R4-b：只用自己的地图、估计位姿和 P
                last_pi = clear_prior(a_est, P, est_map)
            new_true = a_true + cmd if nn else a_true + cmd + (rng if rng_m is None else rng_m).normal(0, t11a.MOTION_SIGMA, 2)
            if t10.free_point(new_true, true_pil):
                a_true = new_true
            else:
                rec["blocked"] += 1                          # 被真柱子挡住，真实位置没动，估计位置照走
                last_blk = True                              # 修复 R4：只作记录，检验不用它
                if TRACE:
                    rec["trace"][-1][17] = 1
                blk_run = blk_run + 1 if blk_t == t - 1 else 1
                blk_max, blk_t = max(blk_max, blk_run), t
                if rec["first_blk"] < 0:
                    rec["first_blk"] = t
                if bk:                                       # 修复 R3 诊断：知道自己没动，估计位姿与方差都退回
                    a_est = a_est - cmd
                    ego_disp = np.zeros(2)
                    if kf:
                        KX[:2] -= cmd
                        KS[:2, :2] -= t11a.MOTION_SIGMA ** 2 * np.eye(2)
                    P = max(P - t11a.MOTION_SIGMA ** 2, 0.0)
        if lk is not None:                                # 修复 R7：相机朝向与走的方向分开
            if wl is None:
                heading = gaze
            else:                                         # 修复 R7-b：脖子每步最多转 wl
                neck, heading = neck_step(neck, body, gaze, wl)
                rec["n_lag"] += abs(E.wrap(heading - gaze)) > 1e-6
        a_ref = a_est.copy()
        rec["pose_err"].append(float(np.linalg.norm(a_est - a_true)))
        rec["steps"] = t + 1                              # 修复 R5-b：用了几步
        dn = np.linalg.norm(ep.steps[t + 1].positions - a_true, axis=-1)
        if dn.min() < t10.HIT:
            fin()
            return "collision", rec, int(np.argmin(dn)) in prev_near
        if np.linalg.norm(a_true - goal) < t10.REACH:
            fin()
            return "success", rec, None
    fin()
    return "timeout", rec, None


def bin_label(x):
    for lo, hi in zip(AGE_EDGES, AGE_EDGES[1:] + (None,)):
        if hi is None or x < hi:
            return f"{lo}+" if hi is None else f"{lo}-{hi - 1}"


def summarize(res, sec):
    outc = [r[0] for r in res]
    trk = [x for r in res for x in r[1]["trk"]]
    med = lambda x: float(np.median(x)) if len(x) else None  # noqa: E731
    v = {"success": outc.count("success") / len(outc), "collision": outc.count("collision") / len(outc),
         "timeout": outc.count("timeout") / len(outc), "near_vel_err_median": med([x[1] for x in trk]),
         "cover3": len(trk) / max(sum(r[1]["near"] for r in res), 1), "by_age": {}, "outcomes": outc, "sec": round(sec, 1)}
    v["coll_hit_tracked"] = [bool(r[2]) if r[0] == "collision" else None for r in res]   # 阶段 C1-c：撞上的盘前一步有没有被跟踪（只记录）
    groups = {}
    for x in trk:
        groups.setdefault(bin_label(x[0]), []).append(x[1])
    v["by_age"] = {k: {"median": med(g), "frac": len(g) / len(trk)} for k, g in groups.items()}
    v["near_n"] = int(sum(r[1]["near"] for r in res))                 # 阶段 C3 第 2 条：3 米内真盘步数
    v["trk_aged_n"] = int(sum(1 for x in trk if x[0] >= 3))           # 其中被已确认、年龄 ≥ 3 步的跟踪覆盖着的
    v["h_ep"] = [[int(r[1]["near"]), int(sum(1 for x in r[1]["trk"] if x[0] >= 3))] for r in res]   # 同上，逐回合（C3R 区间，只报告）
    sm = np.array([x for r in res for x in r[1].get("seam", [])], float).reshape(-1, 3)
    if len(sm):                                                       # 阶段 C3：接缝（只记录）
        m3 = sm[:, 1] <= 3.0
        v["seam"] = {"n_merge": int(sum(r[1].get("n_merge", 0) for r in res)),
                     "steps": int(sum(r[1].get("steps", 0) or 0 for r in res)),
                     "err3_seam": med(sm[m3 & (sm[:, 0] < SEAM_B), 2]), "n3_seam": int((m3 & (sm[:, 0] < SEAM_B)).sum()),
                     "err3_rest": med(sm[m3 & (sm[:, 0] >= SEAM_B), 2]), "n3_rest": int((m3 & (sm[:, 0] >= SEAM_B)).sum())}
    if all(r[1].get("pm") is not None for r in res):     # 阶段 C1-d 第 2 步：回路里的预测偏离率（只记录）
        pm = np.array([r[1]["pm"] for r in res], float)
        v["pred_miss"] = float(pm[:, 1].sum() / max(pm[:, 0].sum(), 1))
        v["pm_ep"] = [[int(x) for x in r[1]["pm"]] for r in res]
    if res[0][1].get("steps") is not None:               # 修复 R5-b
        v["steps"] = [r[1].get("steps") for r in res]
    if res[0][1].get("audit") is not None:
        au = np.sum([r[1]["audit"] for r in res], axis=0)
        v["audit"] = {k: float(au[q] / max(au[5], 1)) for q, k in enumerate(("conf", "matched", "ghost", "dup", "true_in_region"))}
        v["audit_ep"] = [[int(x) for x in r[1]["audit"]] for r in res]
    if res[0][1].get("pose_err"):
        v["pose_err_mean"] = float(np.mean([x for r in res for x in r[1]["pose_err"]]))
    pc = np.array([x for r in res for x in r[1].get("pose_cal", [])]).reshape(-1, 3)
    if len(pc):                                              # 修复 R2：目标附近的位姿误差与 √P
        z = pc[:, 1] / np.maximum(pc[:, 2], 1e-9)
        v["pose_cal"] = {"n": int(len(pc)), "err_median": float(np.median(pc[:, 1])), "err_p90": float(np.percentile(pc[:, 1], 90)),
                         "err_p99": float(np.percentile(pc[:, 1], 99)), "sqrtP_median": float(np.median(pc[:, 2])),
                         "z_median": float(np.median(z)), "z_p90": float(np.percentile(z, 90)), "z_p99": float(np.percentile(z, 99)),
                         **{f"exceed_k{k}": float(np.mean(pc[:, 1] > np.minimum(REACH_HI - REACH_LO, k * pc[:, 2])))
                            for k in (1.5, 2.0, 2.5, 3.0)}}
    if "end" in res[0][1]:                                   # 修复 R3：被挡与回合结束时的状态
        ends = [[round(x, 4) for x in r[1]["end"][:3]] + r[1]["end"][3:] + [r[1]["first_blk"]] for r in res]
        v["ep_end"] = ends
        pb = np.array([x for r in res for x in r[1]["pose_blk"]], float).reshape(-1, 2)
        bo = {o: [e[3] for e, q in zip(ends, outc) if q == o] for o in ("success", "collision", "timeout")}
        v["blk"] = {"blocked_by_outcome": {o: (float(np.mean(x)) if x else None) for o, x in bo.items()},
                    "ep_frac_blocked": float(np.mean([e[3] > 0 for e in ends])),
                    "max_run_p90": float(np.percentile([e[4] for e in ends], 90))}
        if len(pb):
            tail = pb[:, 0] > 0.15                                 # 目标附近误差 > 0.15 的步
            rec10 = (pb[:, 1] >= 0) & (pb[:, 1] <= 10)
            nev = pb[:, 1] < 0
            v["blk"].update({"n_near": int(len(pb)), "frac_tail": float(tail.mean()),
                             "tail_after_blk10": float(rec10[tail].mean()) if tail.any() else None,
                             "all_after_blk10": float(rec10.mean()),
                             "tail_never_blk": float(nev[tail].mean()) if tail.any() else None,
                             "all_never_blk": float(nev.mean()),
                             "err_p90_never_blk": float(np.percentile(pb[nev, 0], 90)) if nev.any() else None,
                             "err_p90_ever_blk": float(np.percentile(pb[~nev, 0], 90)) if (~nev).any() else None})
        to = [e for e, q in zip(ends, outc) if q == "timeout"]
        if to:
            v["blk"]["timeout_end"] = {"true_dist_median": float(np.median([e[0] for e in to])),
                                       "est_dist_median": float(np.median([e[1] for e in to])),
                                       "pose_err_median": float(np.median([e[2] for e in to])),
                                       "frac_est_within_04": float(np.mean([e[1] < REACH_HI for e in to]))}
    if "n_look" in res[0][1] and res[0][1].get("steps") is not None:   # 修复 R7：转头去看的步占比
        v["look_frac"] = sum(r[1]["n_look"] for r in res) / max(sum(r[1]["steps"] for r in res), 1)
        v["lag_frac"] = sum(r[1].get("n_lag", 0) for r in res) / max(sum(r[1]["steps"] for r in res), 1)   # 修复 R7-b：相机没转到想看的朝向的步
    if "n_move" in res[0][1]:                                # 修复 R4：每步被挡的先验要用的走动步数
        v["moves_per_ep"] = float(np.mean([r[1]["n_move"] for r in res]))
        v["blocked_per_move"] = sum(r[1]["blocked"] for r in res) / max(sum(r[1]["n_move"] for r in res), 1)
    bdl = [x for r in res for x in r[1].get("bd", [])]
    if bdl:                                                  # 修复 R4：被挡检测的混淆（真的被挡只作记录）
        b = np.array(bdl, float)
        yb, p0 = b[:, 0] > 0.5, b[:, 1]
        q = lambda x: [float(np.percentile(x, k)) for k in (1, 10, 50, 90, 99)] if len(x) else None  # noqa: E731
        v["bd"] = {"n_test": int(len(b)), "n_blk_tested": int(yb.sum()),
                   "n_blk_total": int(sum(r[1]["blocked"] for r in res)),
                   "blk_p0_mean": float(p0[yb].mean()) if yb.any() else None,
                   "blk_detect05": float(np.mean(p0[yb] > 0.5)) if yb.any() else None,
                   "move_p0_mean": float(p0[~yb].mean()) if (~yb).any() else None,
                   "move_false05": float(np.mean(p0[~yb] > 0.5)) if (~yb).any() else None,
                   "move_false05_n": int(np.sum(p0[~yb] > 0.5)),
                   "move_p0_sum": float(p0[~yb].sum()), "blk_p0_sum": float(p0[yb].sum()),
                   "llr_blk_q": q(b[yb, 6]), "llr_move_q": q(b[~yb, 6]),
                   "innov_move_q": q(b[~yb, 4]), "sqrtS1_move_q": q(b[~yb, 5]),
                   "by_step": {f"{s_:.3f}": {"n_blk": int((yb & (np.abs(b[:, 3] - s_) < 1e-6)).sum()),
                                             "blk_detect05": float(np.mean(p0[yb & (np.abs(b[:, 3] - s_) < 1e-6)] > 0.5))
                                             if (yb & (np.abs(b[:, 3] - s_) < 1e-6)).any() else None}
                               for s_ in (t10.A_STEP / 2, t10.A_STEP)}}
        if b.shape[1] >= 8:                                  # 修复 R4-b：先验的分布与标定（期望被挡次数对实际）
            v["bd"].update({"pi_blk_q": q(b[yb, 7]), "pi_move_q": q(b[~yb, 7]), "pi_sum": float(b[:, 7].sum()),
                            "frac_pi_gt0.01_blk": float(np.mean(b[yb, 7] > 0.01)) if yb.any() else None,
                            "frac_pi_gt0.01_move": float(np.mean(b[~yb, 7] > 0.01)) if (~yb).any() else None})
    nd = sum(r[1].get("n_det", 0) for r in res)
    if nd:
        v["vel_read_frac"] = sum(r[1]["n_vel"] for r in res) / max(nd, 1)
        v["vel_read_err_median"] = med([x for r in res for x in r[1]["vel_read_err"]])
        n4 = sum(r[1].get("n_vel4", 0) for r in res)
        if n4:
            v["vel4_read_frac"] = n4 / nd
            v["vel4_read_err_median"] = med([x for r in res for x in r[1]["vel_read_err4"]])
    if "blocked" in res[0][1]:
        v["blocked_per_ep"] = float(np.mean([r[1]["blocked"] for r in res]))
        v["pose_fix_per_ep"] = float(np.mean([r[1]["n_pose_fix"] for r in res]))
    mp_ = [r[1]["map"] for r in res if "map" in r[1]]
    if mp_:
        ce = [x for m in mp_ for x in m["center_err"]]; re_ = [x for m in mp_ for x in m["radius_err"]]
        v["map"] = {"center_err_median": med(ce), "radius_err_median": med(re_),
                    "phantom_per_ep": float(np.mean([m["phantom"] for m in mp_])), "missing_per_ep": float(np.mean([m["missing"] for m in mp_]))}
    de = [x for r in res for x in r[1].get("det_err", [])]
    if de:
        de = np.array(de)
        v["det_err"] = {"n": int(len(de)), "within3": med(de[de[:, 0] <= 3, 1]), "within5": med(de[:, 1]),
                        "frac_turned": float(np.mean(de[:, 2] > 1e-6))}
        for lo, hi in ((0.0, 1.5), (1.5, 3.0), (3.0, 5.0)):
            m = (de[:, 0] >= lo) & (de[:, 0] < hi)
            v["det_err"][f"{lo}-{hi}"] = {"all": med(de[m, 1]), "same_heading": med(de[m & (de[:, 2] <= 1e-6), 1]),
                                          "turned": med(de[m & (de[:, 2] > 1e-6), 1])}
        if de.shape[1] >= 7:                                 # 拖尾与相邻帧跳动（同一回合同一个盘的相邻两步，都在 3 米内）
            m3 = de[:, 0] <= 3
            v["det_err"]["p90_within3"] = float(np.percentile(de[m3, 1], 90)) if m3.any() else None
            v["det_err"]["frac_gt0.2_within3"] = float(np.mean(de[m3, 1] > 0.2)) if m3.any() else None
            jit, e0, e1 = [], [], []
            for r in res:
                d = {(int(x[3]), int(x[4])): x for x in r[1].get("det_err", []) if x[0] <= 3}
                for (j, t), x in d.items():
                    y = d.get((j, t - 1))
                    if y is not None:
                        jit.append(math.hypot(x[5] - y[5], x[6] - y[6]) / W.DT)
                        e0 += [y[5], y[6]]; e1 += [x[5], x[6]]
            v["det_err"]["jitter_median"] = med(jit)
            v["det_err"]["jitter_p90"] = float(np.percentile(jit, 90)) if jit else None
            v["det_err"]["lag1_corr"] = float(np.corrcoef(e0, e1)[0, 1]) if len(e0) > 10 else None
    cf = [x for r in res for x in r[1]["cf"]]
    if cf:
        v["cf"] = {}
        for name in sorted({x[0] for x in cf}):
            for cls in ("disk", "wall_pillar", "none"):
                sel = [x[2] for x in cf if x[0] == name and x[1] == cls]
                v["cf"][f"{name}/{cls}"] = {"median": med(sel), "mean": float(np.mean(sel)) if sel else None, "n": len(sel)}
    return v


def paired(rows, a, b):
    w = l = 0
    for r in rows:
        for x, y in zip(r[a]["outcomes"], r[b]["outcomes"]):
            w += x == "success" and y != "success"; l += x != "success" and y == "success"
    return w, l


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--episodes", type=int, default=100)
    ap.add_argument("--samples", type=int, default=20000)
    ap.add_argument("--steps", type=int, default=1500)
    ap.add_argument("--n-train-self", type=int, default=400)
    ap.add_argument("--n-cal", type=int, default=t5.N_EVAL)
    ap.add_argument("--skip-repro", action="store_true")
    ap.add_argument("--vdir", default="t11e1b", help="速度读出的目录（T5 下），取其 ckpt 与 results.json")
    ap.add_argument("--gdir", default=None, help="盘心回归定位的目录（T5 下，T11g），带 _g 的臂用")
    ap.add_argument("--v4dir", default=None, help="4 帧速度读出的目录（T5 下，T11e-1e），带 _v4 的臂用")
    ap.add_argument("--pdir", default=None, help="视觉柱子检测的目录（T5 下，放大计划 A3），带 _vp 的臂用")
    ap.add_argument("--gcdir", default="t11g3", help="投票聚类解码的离线确认目录（T5 下，T11g-3），带 _gc 的臂要它判为成立")
    ap.add_argument("--bdir", default=None, help="阶段 C1-e：连通块网络的目录（T5 下）；缺省是 T11c-1b")
    ap.add_argument("--freeze", type=Path, default=None, help="登记段（b-final、b2-final、c3-final）：冻结记录，核对不一致就不跑")
    ap.add_argument("--episodes-from", choices=("t11e", "t11d2", "t11g3", "a3", "a3c", "b-dev", "b-final", "r1", "r2", "r3", "r4", "r5",
                                                     "b2-dev", "b2-final", "c1-explore", "c1-diag", "c1-fix", "c1-fix6", "c3-explore", "c3-final"), default="t11e",
                    help="t11e：新回合 dirchk-t11e-eval（T11e-2）；t11d2：T11d-2 的回合（只作诊断）")
    ap.add_argument("--subset", type=Path, default=None,
                    help="修复 R5：只跑这些回合，JSON {种子: [回合号]}；每回合的随机数仍按原回合号取，结局可与整段逐回合比")
    ap.add_argument("--trace-arms", default="", help="修复 R5：这些臂逐步记录，写进 traces.json（只记录，不改行为）")
    ap.add_argument("--audit", action="store_true", help="修复 R5-b：每步核对规划看见的盘与真盘（只记录，不改行为）")
    ap.add_argument("--feat", action="store_true", help="修复 R5-c：含 --audit，另把每条已确认跟踪的特征写进 feats.npz（只记录，不改行为）")
    ap.add_argument("--stream", action="store_true", help="阶段 C1-d 第 2a 步：只许 c1-diag、只跑 M、至多 100 个回合；"
                    "录检测流并在同一进程里离线回放修法候选（C1/c1e_replay.py），结果写进 results.json 的 replay")
    ap.add_argument("--replay-variants", default="", help="第 2a 步：回放哪些跟踪器（逗号分隔，fx 选项串或 base、tf_ideal）；空 = c1e_replay 的默认清单")
    ap.add_argument("--n-disks", type=int, default=6, help="阶段 C1：盘数；不是 6 时只许 --episodes-from c1-explore、c1-diag")
    ap.add_argument("--diagnostic-allow-unpassed-readout", action="store_true",
                    help="只作诊断：读出没过 T11e-1 判据也跑；必须配 --episodes-from t11d2，结果不算 T11e-2")
    args = ap.parse_args()
    fh = open(t10.LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("m0-worker.lock 忙，退出", flush=True)
        return 75
    out = args.out if args.out.is_absolute() else t10.ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    logf = open(out / "log.txt", "w")

    def log(msg):
        print(msg, flush=True)
        logf.write(msg + "\n")
        logf.flush()

    t0 = time.time()
    safe0 = t10.SAFE
    arms = args.arms.split(",")
    if any(diag_base(a) in PMODE for a in arms) and args.episodes_from not in ("t11d2", "r1", "r3", "c1-diag"):   # r3：R4 确认段已用过，修复 R5 诊断；c1-diag：阶段 C1-c
        raise RuntimeError("定位上限臂只在 T11d-2 的回合上做诊断，新回合留给 T11e-2")
    if args.diagnostic_allow_unpassed_readout and args.episodes_from != "t11d2":
        raise RuntimeError("读出没过判据时只能在 T11d-2 的回合上做诊断，新回合留给 T11e-2")
    setup = {"t11e": setup_episode, "t11d2": t11d2.setup_episode,
             "t11g3": lambda i: setup_episode(i, T11G3_NS, 20261124),
             "a3": lambda i: setup_episode(i, A3_NS, 20261125),
             "a3c": lambda i: setup_episode(i, A3C_NS, 20261128),
             "b-dev": lambda i: setup_episode(i, B_DEV_NS, 20261126),
             "b-final": lambda i: setup_episode(i, B_FINAL_NS, 20261127),
             "r1": lambda i: setup_episode(i, R1_NS, 20261129),
             "r2": lambda i: setup_episode(i, R2_NS, 20261130),
             "r3": lambda i: setup_episode(i, R3_NS, 20261131),
             "r4": lambda i: setup_episode(i, R4_NS, 20261132),
             "r5": lambda i: setup_episode(i, R5_NS, 20261133),
             "b2-dev": lambda i: setup_episode(i, B2_DEV_NS, 20261134),
             "b2-final": lambda i: setup_episode(i, B2_FINAL_NS, 20261135),
             "c1-explore": lambda i: setup_episode(i, c1_ns(C1_EXPLORE_NS, args.n_disks), C1_SEED0, args.n_disks),
             "c1-diag": lambda i: setup_episode(i, c1_ns(C1_DIAG_NS, args.n_disks), C1_DIAG_SEED0, args.n_disks),
             "c1-fix": lambda i: setup_episode(i, c1_ns(C1_FIX_NS, args.n_disks), C1_FIX_SEED0, args.n_disks),
             "c1-fix6": lambda i: setup_episode(i, c1_ns(C1_FIX_NS, 6), C1_FIX_SEED0, 6),
             "c3-explore": lambda i: setup_episode(i, C3_EXPLORE_NS, C3_SEED0, 6),
             "c3-final": lambda i: setup_episode(i, C3_FINAL_NS, C3_FINAL_SEED0, 6)}[args.episodes_from]
    for a in arms:                                         # C1-d 第 2 步：修法记号先解析一遍，写错就在生成回合之前停
        fx_opts(a)
    if any(is_fx_arm(a) for a in arms) and args.episodes_from not in ("c1-diag", "c1-fix", "c1-fix6"):
        raise RuntimeError("修法臂只在 c1-diag、c1-fix、c1-fix6 上跑")
    if args.stream and (args.episodes_from != "c1-diag" or arms != [B2_MAIN] or args.episodes > 100):
        raise RuntimeError(f"--stream 只许 c1-diag、只跑 {B2_MAIN}、至多 100 个回合（BOARD「阶段 C1-d 第 2 步细化」）")
    if args.replay_variants and not args.stream:
        raise RuntimeError("--replay-variants 要和 --stream 一起用")
    for v_ in [v_ for v_ in args.replay_variants.split(",") if v_]:   # 回放清单也先解析，写错就在跑之前停
        if v_ not in ("base", "tf_ideal") + REPLAY_DIAG and fx_opts(B2_MAIN + "_fx" + v_)["look"]:
            raise ValueError(f"修法 l 改相机朝向，只能在回路里跑，不能离线回放：{v_}")
    c1 = args.episodes_from in C1_MODES
    if (args.n_disks != 6) != c1 or (c1 and args.n_disks not in C1_DISKS):   # 守卫在生成回合之前
        raise RuntimeError(f"盘数不是 6 只许 {'、'.join(C1_MODES)}，盘数只许 {C1_DISKS}")
    if c1:
        c1_arms = {"c1-diag": C1D_ARMS + C1D2_ARMS, "c1-fix": ("struct90m_lk180_w15", B2_MAIN)}.get(args.episodes_from, C1_ARMS)
        if len(set(arms)) != len(arms) or any(a not in c1_arms and not (args.episodes_from != "c1-explore" and is_fx_arm(a)) for a in arms):
            raise RuntimeError(f"{args.episodes_from} 只跑板上写的臂：" + ",".join(c1_arms) + ("" if args.episodes_from == "c1-explore" else "，另加修法臂"))
        if args.episodes_from == "c1-fix" and args.n_disks != 12:
            raise RuntimeError("c1-fix 是 12 个盘；6 个盘用 c1-fix6")
        if args.subset or args.feat or args.trace_arms or args.diagnostic_allow_unpassed_readout:
            raise RuntimeError("阶段 C1 不允许 --subset、--feat、--trace-arms、诊断开关")
        if args.audit and args.episodes_from == "c1-explore":
            raise RuntimeError("阶段 C1 只在 c1-diag、c1-fix 上允许 --audit")
        if (args.gdir, args.gcdir, args.vdir, args.v4dir, args.pdir, args.bdir) not in (
                ("t11g-c1", "t11g-c1-confirm", "t11e1b", None, None, None), ("t11g-c1", "t11c1b-c1-confirm", "t11e1b", None, None, "t11c1b-c1")):
            raise RuntimeError("阶段 C1 用 C1-a 修好的检测器：--gdir t11g-c1、--gcdir t11g-c1-confirm、--vdir t11e1b（BOARD「阶段 C1-a 结果」）；"
                               "C1-e 换连通块网络时 --bdir t11c1b-c1、--gcdir t11c1b-c1-confirm（BOARD「阶段 C1-e 修复」）")
        if (args.samples, args.steps, args.n_train_self, args.n_cal) != (20000, 1500, 400, t5.N_EVAL):
            raise RuntimeError(f"阶段 C1 的训练与校准规模同阶段 B 重做：--samples 20000 --steps 1500 --n-train-self 400 --n-cal {t5.N_EVAL}")
        args.skip_repro = True                             # 动力学在 12 个盘的世界上训练，T11d-2 的复现不适用；6 个盘的一致性另行核对
    if args.episodes_from == "c1-fix6":                    # C1-d 第 2c 步：6 个盘不退化，用阶段 B 重做的设置
        if len(set(arms)) != len(arms) or any(a != B2_MAIN and not is_fx_arm(a) for a in arms):
            raise RuntimeError(f"c1-fix6 只跑 {B2_MAIN} 和修法臂")
        if args.subset or args.feat or args.trace_arms or args.diagnostic_allow_unpassed_readout:
            raise RuntimeError("c1-fix6 不允许 --subset、--feat、--trace-arms、诊断开关")
        if (args.gdir, args.gcdir, args.vdir, args.v4dir, args.pdir, args.bdir) not in (
                ("t11g-b", "t11g3", "t11e1b", None, None, None), ("t11g-c1", "t11c1b-c1-confirm", "t11e1b", None, None, "t11c1b-c1")):
            raise RuntimeError("c1-fix6 用阶段 B 重做的读出：--gdir t11g-b、--gcdir t11g3、--vdir t11e1b；"
                               "C1-e 第 2c 步换成新检测链时 --gdir t11g-c1、--gcdir t11c1b-c1-confirm、--bdir t11c1b-c1（BOARD「阶段 C1-e 第 2c 步」）")
        if (args.samples, args.steps, args.n_train_self, args.n_cal) != (20000, 1500, 400, t5.N_EVAL):
            raise RuntimeError(f"c1-fix6 的训练与校准规模同阶段 B 重做：--samples 20000 --steps 1500 --n-train-self 400 --n-cal {t5.N_EVAL}")
    if any("_c180" in a or a.startswith("struct180m") for a in arms) and args.episodes_from not in C3_MODES:
        raise RuntimeError("两台相机与 180° 结构化参照只在 c3-explore、c3-final 上跑（BOARD「阶段 C3 细化」）")
    if args.episodes_from in C3_MODES:                     # 阶段 C3：守卫在生成回合之前
        if len(set(arms)) != len(arms) or set(arms) - set(C3_ARMS):
            raise RuntimeError(f"{args.episodes_from} 只跑板上写的臂：" + ",".join(C3_ARMS))
        if args.subset or args.feat or args.trace_arms or args.stream or args.diagnostic_allow_unpassed_readout or args.skip_repro:
            raise RuntimeError(f"{args.episodes_from} 不允许 --subset、--feat、--trace-arms、--stream、诊断开关、--skip-repro")
        if (args.gdir, args.gcdir, args.vdir, args.v4dir, args.pdir, args.bdir) != C3_READOUT:
            raise RuntimeError(f"{args.episodes_from} 的读出固定为 --gdir t11g-c1 --gcdir t11c1b-c1-confirm --vdir t11e1b --pdir a3b --bdir t11c1b-c1"
                               "（BOARD「阶段 C3 细化」）")
        if (args.samples, args.steps, args.n_train_self, args.n_cal, args.n_disks) != (20000, 1500, 400, t5.N_EVAL, 6):
            raise RuntimeError(f"{args.episodes_from} 的训练与校准规模同阶段 B 重做：--samples 20000 --steps 1500 --n-train-self 400 "
                               f"--n-cal {t5.N_EVAL}，6 个盘")
        if args.episodes_from == "c3-final":               # 登记段（C3R/PREREG.md）：先核对冻结，再生成 final 回合
            if args.audit:
                raise RuntimeError("c3-final 不允许 --audit")
            if set(arms) != set(C3_ARMS) or args.episodes != 300 or args.seeds != "0,1,2":
                raise RuntimeError("c3-final 要齐七个登记的臂、300 个回合、种子 0,1,2")
            if args.freeze is None:
                raise RuntimeError("c3-final 只能带 --freeze 跑")
            sys.path.insert(0, str(HERE.parent / "C3R"))
            import c3_freeze
            bad = c3_freeze.check(args.freeze if args.freeze.is_absolute() else t10.ROOT / args.freeze)
            if bad:
                raise RuntimeError("冻结不一致：" + "；".join(bad))
            log("[冻结] 一致")
    if args.episodes_from == "b-final":                    # 登记段：先核对冻结，再生成 final 回合
        if args.freeze is None:
            raise RuntimeError("b-final 只能带 --freeze 跑")
        sys.path.insert(0, str(HERE.parent / "B-I2R"))
        import b_freeze
        bad = b_freeze.check(args.freeze if args.freeze.is_absolute() else t10.ROOT / args.freeze)
        if bad:
            raise RuntimeError("冻结不一致：" + "；".join(bad))
        log("[冻结] 一致")
    if args.episodes_from in STAGE_B and args.diagnostic_allow_unpassed_readout:
        raise RuntimeError("阶段 B 不允许诊断开关")
    if args.episodes_from in ("b2-dev", "b2-final"):         # 阶段 B 重做：守卫都在生成回合之前
        if len(set(arms)) != len(arms) or set(arms) - set(B2_ARMS):
            raise RuntimeError("阶段 B 重做只跑登记的臂：" + ",".join(B2_ARMS))
        if args.subset or args.feat or args.audit or args.trace_arms or args.skip_repro:
            raise RuntimeError("阶段 B 重做不允许 --subset、--feat、--audit、--trace-arms、--skip-repro")
        if (args.gdir, args.gcdir, args.vdir, args.v4dir, args.pdir) != ("t11g-b", "t11g3", "t11e1b", None, None):   # 复核 A43 备注 2
            raise RuntimeError("阶段 B 重做的读出目录固定为 --gdir t11g-b、--gcdir t11g3、--vdir t11e1b，不用 --v4dir、--pdir")
        if (args.samples, args.steps, args.n_train_self, args.n_cal) != (20000, 1500, 400, t5.N_EVAL):
            raise RuntimeError(f"阶段 B 重做的训练与校准规模固定为 --samples 20000 --steps 1500 --n-train-self 400 --n-cal {t5.N_EVAL}")
        if args.episodes_from == "b2-final":
            if set(arms) != set(B2_ARMS) or args.episodes != 300 or args.seeds != "0,1,2":
                raise RuntimeError("b2-final 要齐九个登记的臂、300 个回合、种子 0,1,2")
            if args.freeze is None:
                raise RuntimeError("b2-final 只能带 --freeze 跑")
            sys.path.insert(0, str(HERE.parent / "B-I2R2"))
            import b2_freeze
            bad = b2_freeze.check(args.freeze if args.freeze.is_absolute() else t10.ROOT / args.freeze)
            if bad:
                raise RuntimeError("冻结不一致：" + "；".join(bad))
            log("[冻结] 一致")
    episodes = [setup(i) for i in range(args.episodes)]
    train_eps = [W.generate_episode(c1_ns(C1_TRAIN_NS, args.n_disks) if c1 else "dirchk-t10-train", i, args.n_disks)
                 for i in range(max(40, args.n_train_self))]
    fr, _, ag, ps, vs = t11c1b.build(c1_ns(C1_CAL_NS, args.n_disks) if c1 else t11c1c.CAL_NS, args.n_cal, t5.EVAL_STRIDE, 3,
                                     list(t11c1c.CAL_KINDS), 8, n_disks=args.n_disks)
    cal_runs = json.loads((HERE.parent / "T5" / "t11c1c" / "results.json").read_text())["runs"]
    v_runs = json.loads((HERE.parent / "T5" / args.vdir / "results.json").read_text())
    has4 = any("_v4" in a for a in arms)
    if has4 and not args.v4dir:
        raise RuntimeError("带 _v4 的臂要给 --v4dir")
    v4_runs = json.loads((HERE.parent / "T5" / args.v4dir / "results.json").read_text()) if args.v4dir else None
    main_v = "full_v4" if has4 else "full_v"
    gate_dir, gate_runs = (args.v4dir, v4_runs) if has4 else (args.vdir, v_runs)
    needs_gate = any("_v" in a.replace("_vp", "") for a in arms)                 # T11f 的定位上限臂不用速度读出
    if needs_gate and not gate_runs.get("verdict", {}).get("pass") and not args.diagnostic_allow_unpassed_readout:
        raise RuntimeError(f"{gate_dir} 没有判为成立，按细化不跑 T11e-2")
    mode4 = (v4_runs.get("verdict", {}).get("adopted") or "v3") if v4_runs else None
    has_g = any("_g" in a for a in arms)
    if has_g and not args.gdir:
        raise RuntimeError("带 _g 的臂要给 --gdir")
    g_runs = json.loads((HERE.parent / "T5" / args.gdir / "results.json").read_text()) if has_g else None
    if has_g and not g_runs.get("verdict", {}).get("pass") and not args.diagnostic_allow_unpassed_readout:
        raise RuntimeError(f"{args.gdir} 没有判为成立，按细化不跑 T11g-2")
    has_gc = any("_gc" in a for a in arms)
    gc_runs = json.loads((HERE.parent / "T5" / args.gcdir / "results.json").read_text()) if has_gc else None
    if has_gc and not gc_runs.get("verdict", {}).get("pass") and not args.diagnostic_allow_unpassed_readout:
        raise RuntimeError(f"{args.gcdir} 没有判为成立，按细化不跑 T11g-3 回路")
    if has_gc and any(r["gdir"] != args.gdir for r in gc_runs["runs"]):
        raise RuntimeError(f"{args.gcdir} 用的定位网络不是 {args.gdir}")
    if args.bdir is not None and not ((c1 or args.episodes_from in ("c1-fix6",) + C3_MODES) and has_gc
                                      and all(r.get("bdir") == args.bdir for r in gc_runs["runs"])):
        raise RuntimeError(f"--bdir 只在阶段 C1（含 c1-fix6）与 C3 的 _gc 臂上用，且 {args.gcdir} 确认的要是 {args.bdir}")
    if args.bdir is None and has_gc and any(r.get("bdir") not in (None, "t11c1b") for r in gc_runs["runs"]):
        raise RuntimeError(f"{args.gcdir} 确认的连通块网络不是 T11c-1b，要给 --bdir")
    has_vp = any("_vp" in a or "_kf" in a for a in arms)        # _kf（A3-f）也用视觉柱子
    if has_vp and not args.pdir:
        raise RuntimeError("带 _vp 的臂要给 --pdir")
    p_runs = json.loads((HERE.parent / "T5" / args.pdir / "results.json").read_text()) if has_vp else None
    if has_vp and not p_runs.get("verdict", {}).get("pass") and not args.diagnostic_allow_unpassed_readout:
        raise RuntimeError(f"{args.pdir} 没有判为成立，按细化不跑 A3 回路")
    if has_vp and p_runs["runs"][0].get("decode", {}).get("fallback"):   # A3-b：解码参数记在结果里，全部种子相同
        dec = p_runs["runs"][0]["decode"]
        if any(r["decode"] != dec for r in p_runs["runs"]):
            raise RuntimeError(f"{args.pdir} 各种子的柱子解码参数不同")
        A3.PIL_THR, A3.PCL_R, A3.PCL_MIN, A3.FALLBACK = dec["thr"], dec["cluster_r"], dec["cluster_min"], dec["fallback"]
    ns = {"t11e": EVAL_NS, "t11d2": t11d2.EVAL_NS, "t11g3": T11G3_NS, "a3": A3_NS, "a3c": A3C_NS, "b-dev": B_DEV_NS,
          "b-final": B_FINAL_NS, "r1": R1_NS, "r2": R2_NS, "r3": R3_NS, "r4": R4_NS, "r5": R5_NS,
          "b2-dev": B2_DEV_NS, "b2-final": B2_FINAL_NS, "c1-explore": c1_ns(C1_EXPLORE_NS, args.n_disks),
          "c1-diag": c1_ns(C1_DIAG_NS, args.n_disks), "c1-fix": c1_ns(C1_FIX_NS, args.n_disks), "c1-fix6": c1_ns(C1_FIX_NS, 6), "c3-explore": C3_EXPLORE_NS,
          "c3-final": C3_FINAL_NS}[args.episodes_from]
    log(f"[data] {ns} {len(episodes)} 个回合{'（诊断，不算 T11e-2）' if args.episodes_from == 't11d2' else ''}，"
        f"校准集 {len(ag)} 个样本；{time.time() - t0:.0f}s")
    t11d2_ref = {r["seed"]: r for r in json.loads((HERE / "t11d2" / "results.json").read_text())["runs"]}
    rows = []
    subset = {int(k): [int(i) for i in v] for k, v in json.loads(args.subset.read_text()).items()} if args.subset else None
    if subset and args.episodes_from in STAGE_B:
        raise RuntimeError("阶段 B 不允许 --subset")
    trace_arms = [a for a in args.trace_arms.split(",") if a]
    if any(a not in arms for a in trace_arms):
        raise RuntimeError("--trace-arms 要在 --arms 里")
    traces = {}
    global TRACE, AUDIT, FEAT, STREAM
    AUDIT = args.audit or args.feat
    FEAT = args.feat
    if FEAT and args.episodes_from in STAGE_B:
        raise RuntimeError("阶段 B 不允许 --feat")
    feats = []
    if any(("_gp" in a or "_tt" in a) for a in arms) and args.episodes_from in STAGE_B:
        raise RuntimeError("阶段 B 不允许理想臂")
    for seed in (int(x) for x in args.seeds.split(",")):
        ts = time.time()
        L.ROLLOUT_WEIGHTS = (10.0, 1.0, 1.0)          # 与 t11d2.main 相同的建模顺序，模型逐位相同
        sim_net, _ = L.train("L-int", L.make_pool(train_eps[:40], args.samples, np.random.default_rng(seed), W.physics),
                             steps=args.steps, batch=64, seed=seed)
        m_sim = G.gated_model(sim_net, "geo")
        p_sm, _ = t11b2.pool_from(train_eps[:args.n_train_self], Mo.bounce, np.random.default_rng([seed, 8]), args.samples)
        sm_net, _ = L.train("L-int", p_sm, steps=args.steps, batch=64, seed=seed)
        p_it, _ = t11b2.pool_from(train_eps[:args.n_train_self], G.gated_model(sm_net, "geo"), np.random.default_rng([seed, 9]), args.samples)
        it_net, _ = L.train("L-int", p_it, steps=args.steps, batch=64, seed=seed)
        m_self = G.gated_model(it_net, "geo")
        ck = HERE.parent / "T5" / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"
        vck = HERE.parent / "T5" / args.vdir / "ckpt" / f"detv-s{seed}.safetensors"
        pnet = t11c1b.make_net(seed); pnet.load_weights(str(ck))
        pnet0 = pnet                                     # T11d-2 复现只核对抄写的循环，用原连通块网络
        bsha = None
        if args.bdir is not None:                        # 阶段 C1-e：连通块网络换成续训的（只换 pnet；回归、速度读出照旧按 ck 建）
            bck = HERE.parent / "T5" / args.bdir / "ckpt" / f"detb-s{seed}.safetensors"
            bsha = hashlib.sha256(bck.read_bytes()).hexdigest()
            if bsha != next(r for r in gc_runs["runs"] if r["seed"] == seed)["bnet_sha256"]:
                raise RuntimeError(f"{args.bdir} detb-s{seed} 与 {args.gcdir} 确认的哈希不一致")
            pnet = t11c1b.make_net(seed); pnet.load_weights(str(bck))
        vrow = next(r for r in v_runs["runs"] if r["seed"] == seed)
        if vrow.get("head") == 9:                         # T11e-1c：带不确定性通道，读数按它加权
            import t11e1c as C
            vnet = C.make_vnet9(seed, ck); vnet.load_weights(str(vck))
            E.readout = C.readout9
        else:
            vnet = E.make_vnet(seed, ck); vnet.load_weights(str(vck))
        cal = next(r["calibration"] for r in cal_runs if r["seed"] == seed)
        calib = (np.array(cal["centers"]), np.array(cal["offsets"]))
        sc, ss, n_pairs = t11c2b.fit_sigma(pnet, calib, (fr, ag, ps, vs))
        sc_ = vrow.get("scales", {"dr": 0.05, "db": 0.03})       # T11e-1 的缩放是 0.05 / 0.03，T11e-1b 记在结果里
        E.DR_SCALE, E.DB_SCALE = sc_["dr"], sc_["db"]
        if hashlib.sha256(vck.read_bytes()).hexdigest() != vrow["vnet_sha256"]:
            raise RuntimeError(f"detv-s{seed} 与 {args.vdir} 登记的哈希不一致")
        sv_table = (np.array(vrow["sigma_v"]["centers"]), np.array(vrow["sigma_v"]["sigma"]))
        gpack = None
        if g_runs:
            grow = next(r for r in g_runs["runs"] if r["seed"] == seed)
            gck = HERE.parent / "T5" / args.gdir / "ckpt" / f"detg-s{seed}.safetensors"
            if hashlib.sha256(gck.read_bytes()).hexdigest() != grow["gnet_sha256"]:
                raise RuntimeError(f"detg-s{seed} 与 {args.gdir} 登记的哈希不一致")
            if grow["detector_sha256"] != hashlib.sha256(ck.read_bytes()).hexdigest():
                raise RuntimeError(f"{args.gdir} 的连通块检测器不是 detb-s{seed}")
            gnet = TG.load_gnet(seed, ck, gck)
            gsc, gss, gn = fit_sigma_g(pnet, gnet, grow["calibration"]["G"], (fr, ag, ps, vs))
            gpack = {"net": gnet, "cal": grow["calibration"]["G"], "sig": {"mean": (gsc, gss)}}
            if has_gc:
                csc, css, cn = fit_sigma_g(pnet, gnet, grow["calibration"]["G"], (fr, ag, ps, vs), TG3.raw_Gc)
                gpack["sig"]["cluster"] = (csc, css)
            if has_vp:
                prow = next(r for r in p_runs["runs"] if r["seed"] == seed)
                pck = HERE.parent / "T5" / prow.get("ckpt_dir", args.pdir) / "ckpt" / f"detp-s{seed}.safetensors"
                if hashlib.sha256(pck.read_bytes()).hexdigest() != prow["pnet_sha256"]:
                    raise RuntimeError(f"detp-s{seed} 与 {args.pdir} 登记的哈希不一致")
                if args.episodes_from in C3_MODES:         # 阶段 C3：柱子网络与盘的检测链分开，按它自己登记的起点建（权重全部来自 pck）
                    pgck = HERE.parent / "T5" / prow["gdir"] / "ckpt" / f"detg-s{seed}.safetensors"
                    if hashlib.sha256(pgck.read_bytes()).hexdigest() != prow["gnet_sha256"]:
                        raise RuntimeError(f"{args.pdir} 的起点 {prow['gdir']} detg-s{seed} 与登记的哈希不一致")
                    if prow["detector_sha256"] != hashlib.sha256(ck.read_bytes()).hexdigest():
                        raise RuntimeError(f"{args.pdir} 的连通块检测器不是 detb-s{seed}")
                    gpack["pilnet"] = A3.load_pilnet(seed, ck, pgck, pck)
                else:
                    if prow["gnet_sha256"] != grow["gnet_sha256"]:
                        raise RuntimeError(f"{args.pdir} 的起点不是 {args.gdir} 的 detg-s{seed}")
                    gpack["pilnet"] = A3.load_pilnet(seed, ck, gck, pck)
                gpack["sig_p"] = (np.array(prow["sigma_p"]["centers"]), np.array(prow["sigma_p"]["sigma"]))
        v4 = None
        if v4_runs:
            vrow4 = next(r for r in v4_runs["runs"] if r["seed"] == seed)
            ck4 = HERE.parent / "T5" / args.v4dir / "ckpt" / f"detv4-s{seed}.safetensors"
            if hashlib.sha256(ck4.read_bytes()).hexdigest() != vrow4["vnet_sha256"]:
                raise RuntimeError(f"detv4-s{seed} 与 {args.v4dir} 登记的哈希不一致")
            if vrow4["vnet1b_sha256"] != vrow["vnet_sha256"]:
                raise RuntimeError(f"{args.v4dir} 的起点不是 {args.vdir} 的 detv-s{seed}")
            if vrow4["scales"]["dr"] != sc_["dr"] or vrow4["scales"]["db"] != sc_["db"]:
                raise RuntimeError("4 帧读出的一步缩放与两帧读出不一致")
            sg4 = vrow4["sigma_v"][mode4]
            v4 = (E4.load_vnet4(seed, ck, ck4), mode4, (np.array(sg4["centers"]), np.array(sg4["sigma"])))
        row = {"seed": seed, "detector_sha256": hashlib.sha256(ck.read_bytes()).hexdigest(), "vnet_sha256": vrow["vnet_sha256"],
               "vdir": args.vdir, "scales": sc_,
               "sigma_table": {"centers": sc.tolist(), "sigma": ss.tolist(), "n_pairs": n_pairs},
               "sigma_v_table": vrow["sigma_v"]}
        if bsha is not None:
            row |= {"bdir": args.bdir, "bnet_sha256": bsha}
        if gpack:
            row |= {"gdir": args.gdir, "gnet_sha256": grow["gnet_sha256"],
                    "sigma_g_table": {"centers": gsc.tolist(), "sigma": gss.tolist(), "n_pairs": gn}}
            if has_vp:
                row |= {"pdir": args.pdir, "pnet_sha256": prow["pnet_sha256"], "sigma_p_table": prow["sigma_p"]}
            if has_gc:
                row |= {"gcdir": args.gcdir, "decode_gc": {"cluster_r": TG3.CLUSTER_R, "cluster_min": TG3.CLUSTER_MIN},
                        "sigma_gc_table": {"centers": csc.tolist(), "sigma": css.tolist(), "n_pairs": cn}}
        if v4:
            row |= {"v4dir": args.v4dir, "mode4": mode4, "vnet4_sha256": vrow4["vnet_sha256"], "sigma_v4_table": sg4}
        log(f"[s{seed}] 模型、σ(r)、σ_v(r) 就绪；{time.time() - ts:.0f}s")
        if seed == 0 and not args.skip_repro:
            ref = next(r for r in json.loads((HERE / "t11d2" / "results.json").read_text())["runs"] if r["seed"] == 0)
            t10.SAFE = SAFE_MAIN
            try:
                old = [t11d2.setup_episode(i) for i in range(REPRO_N)]
                sig0 = (sc, ss) if pnet0 is pnet else t11c2b.fit_sigma(pnet0, calib, (fr, ag, ps, vs))[:2]
                got = [run_full("full", ep, s, g, m_self, pnet0, None, np.random.default_rng([0, i, 13]), calib, sig0, None, None)[0]
                       for i, (ep, s, g) in enumerate(old)]
            finally:
                t10.SAFE = safe0
            same = got == ref["full"]["outcomes"][:REPRO_N]
            row["repro_t11d2_full_first20"] = same
            log(f"[s0 复现] 抄写的 full 循环在 T11d-2 前 {REPRO_N} 回合上 {'逐回合相同' if same else '不同'}")
            if not same:
                raise RuntimeError("抄写的 full 循环与 T11d-2 不一致，停")
        idx = list(range(len(episodes))) if subset is None else subset[seed]
        sel = [(i, episodes[i]) for i in idx]
        if subset is not None:
            row["subset"] = idx
        for arm in arms:
            ta = time.time()
            t10.SAFE = SAFE_MAIN
            TRACE = arm in trace_arms
            mrs = re.search(r"_rs(\d+)", arm)               # 修复 R5：零扰动对照，换一条随机数流
            STREAM = [] if args.stream else None            # C1-d 第 2a 步：只录 M 的检测流
            try:
                if arm == "oracle":                        # 完美假臂：真值未来位置、真位姿、已知地图（T10 的 oracle）
                    res = [(o["outcome"], {"near": 0, "trk": [], "cf": []}, None)
                           for o in (t10.run_episode("oracle", ep, s, g, m_self, np.random.default_rng([seed, i, 14]))
                                     for i, (ep, s, g) in sel)]
                elif arm == "struct90m" or re.fullmatch(r"struct(90|180)m_lk\d+(_w\d+)?", arm):   # 修复 R7：struct90m_lk{L} 只作参照；R7-b：_w{w}；阶段 C3：struct180m
                    cfm = {"learned": m_sim, "prior": Mo.bounce}
                    mm = re.fullmatch(r"struct(90|180)m(?:_lk(\d+))?(?:_w(\d+))?", arm)
                    lk_s = math.radians(int(mm.group(2))) if mm.group(2) else None
                    w_s = math.radians(int(mm.group(3))) if mm.group(3) else None
                    if lk_s is not None and lk_s > math.pi + 1e-9:
                        raise ValueError("_lk 的 L 要在 [0, 180] 内")
                    if w_s is not None and not (1 <= int(mm.group(3)) <= 180):
                        raise ValueError("_w 的 w 要在 [1, 180] 内")
                    res = [run_struct(ep, s, g, m_sim, np.random.default_rng([seed, i, 12]), cfm, lk_s, w_s, mm.group(1) == "180")
                           for i, (ep, s, g) in sel]
                else:
                    model = Mo.bounce if arm.endswith("_prior") else (m_sim if "_ms" in arm else m_self)   # _ms：修复 R1
                    if arm.endswith("_phys"):                # 阶段 C1：真实物理上限臂
                        if not c1:
                            raise ValueError("_phys 只在阶段 C1 用")
                        model = Mo.true_physics
                    cfm = {"learned": m_self, "prior": Mo.bounce} if arm in CF_ARMS else None
                    if c1 and arm == B2_MAIN:                # 阶段 C1：主臂另记三个模型的回路内反事实（不耗随机数）
                        cfm = {"learned": m_self, "prior": Mo.bounce, "phys": Mo.true_physics}
                    eqa = "_eq" in arm                       # 修复 R1-c：主随机数流同 struct90m，执行噪声另用一条
                    if mrs and eqa:
                        raise ValueError("_rs 不与 _eq 同用")
                    res = [run_full(arm, ep, s, g, model, pnet, vnet,
                                    np.random.default_rng([seed, i, 13, int(mrs.group(1))] if mrs else [seed, i, 12 if eqa else 13]), calib,
                                    (sc, ss), sv_table, cfm, v4, gpack,
                                    np.random.default_rng([seed, i, 15]) if eqa else None) for i, (ep, s, g) in sel]
            finally:
                t10.SAFE = safe0
                TRACE = False
                streams, STREAM = STREAM, None
            if arm in trace_arms:                           # 修复 R5：逐步记录另存，不进 results.json
                traces.setdefault(seed, {})[arm] = [{"i": i, "outcome": o[0], "trace": o[1].get("trace", []), "end": o[1].get("end"),
                                                     "map": o[1].get("map")} for i, o in zip(idx, res)]
                (out / "traces.json").write_text(json.dumps(traces, ensure_ascii=False))
            if FEAT and arm != "struct90m":                 # 修复 R5-c：逐条跟踪的特征另存，不进 results.json
                ai = arms.index(arm)
                feats += [[seed, i, ai] + x for i, o in zip(idx, res) for x in o[1].get("feat", [])]
                np.savez_compressed(out / "feats.npz", cols=np.array(("seed", "i", "arm") + FEAT_COLS),
                                    arms=np.array(arms), data=np.array(feats, float).reshape(-1, 3 + len(FEAT_COLS)))
            v = summarize(res, time.time() - ta)
            row[arm] = v
            if args.stream:                                 # C1-d 第 2a 步：同一进程里离线回放修法候选（同一个模型、σ(r) 表）
                sys.path.insert(0, str(HERE.parent / "C1"))
                import c1e_replay
                if len(streams) != len(sel):
                    raise RuntimeError("录下的检测流回合数不对")
                tr_ = time.time()
                row["replay"] = c1e_replay.replay(sys.modules[__name__], streams, sel, m_self, gpack["sig"]["cluster"], seed, log,
                                                  [v_ for v_ in args.replay_variants.split(",") if v_] or None)
                log(f"[s{seed} 回放] {time.time() - tr_:.0f}s")
            if args.episodes_from == "t11d2" and arm in t11d2_ref.get(seed, {}):
                refo = t11d2_ref[seed][arm]["outcomes"]
                if max(idx, default=-1) < len(refo):        # 复核 A42：回合不到 100 个或用了 --subset 时按回合号比，不再整表比
                    v["repro_t11d2"] = v["outcomes"] == [refo[i] for i in idx]
                    log(f"[s{seed} {arm}] 与 T11d-2 逐回合{'相同' if v['repro_t11d2'] else '不同'}")
            ex = ""
            if "vel_read_frac" in v:
                ex = f" 有速度读数 {v['vel_read_frac']:.2f}（读数误差 {v['vel_read_err_median']}）"
                if "vel4_read_frac" in v:
                    ex += f"，其中 4 帧 {v['vel4_read_frac']:.2f}（读数误差 {v['vel4_read_err_median']}）"
            if "det_err" in v:
                dv_ = v["det_err"]
                ex += (f" | 单帧定位误差 3 米内 {dv_['within3']:.3f}、5 米内 {dv_['within5']:.3f}（转过的帧占 {dv_['frac_turned']:.2f}；"
                       + "，".join(f"{b} 米 同朝向 {dv_[b]['same_heading']} 转过 {dv_[b]['turned']}" for b in ("0.0-1.5", "1.5-3.0", "3.0-5.0")) + "）")
                if dv_.get("jitter_median") is not None:
                    ex += (f" | 3 米内 p90 {dv_['p90_within3']:.3f}、>0.2 占 {dv_['frac_gt0.2_within3']:.3f}；相邻帧跳动/DT 中位 {dv_['jitter_median']:.3f}"
                           f" p90 {dv_['jitter_p90']:.3f}，误差相邻帧相关 {dv_['lag1_corr']:.2f}")
            if "blk" in v:                                  # 修复 R3
                bv = v["blk"]
                ex += (f" | 被挡：有被挡的回合 {bv['ep_frac_blocked']:.2f}，每回合按结局 "
                       + "，".join(f"{o} {x:.2f}" for o, x in bv["blocked_by_outcome"].items() if x is not None))
                if bv.get("tail_after_blk10") is not None:
                    ex += (f"；目标附近误差 > 0.15 占 {bv['frac_tail']:.3f}，其中被挡后 10 步内 {bv['tail_after_blk10']:.2f}（全体 {bv['all_after_blk10']:.2f}），"
                           f"回合里没被挡过 {bv['tail_never_blk']:.2f}（全体 {bv['all_never_blk']:.2f}）")
                if "timeout_end" in bv:
                    te = bv["timeout_end"]
                    ex += f"；超时回合结束时真实离目标中位 {te['true_dist_median']:.2f}、估计 {te['est_dist_median']:.2f}"
            if "blocked_per_move" in v:                     # 修复 R4
                ex += f" | 每回合走动 {v['moves_per_ep']:.1f} 步，每步被挡 {v['blocked_per_move']:.4f}"
            if "bd" in v:
                bq = v["bd"]
                ex += (f" | 被挡检测：检验 {bq['n_test']} 次，真被挡 {bq['n_blk_tested']}/{bq['n_blk_total']} 次被检验，"
                       f"其中 p0 > 0.5 占 {bq['blk_detect05']}（p0 均值 {bq['blk_p0_mean']}）；"
                       f"走了的步 p0 > 0.5 有 {bq['move_false05_n']} 次（p0 合计 {bq['move_p0_sum']:.2f}）")
            if "cf" in v:
                ex += " | 反事实 10 步误差 " + "，".join(f"{k} {x['median']:.3f}（{x['n']}）" for k, x in v["cf"].items() if x["median"] is not None)
            log(f"[s{seed} {arm}] 成功 {v['success']:.2f} 撞上 {v['collision']:.2f} 超时 {v['timeout']:.2f} | 近处速度误差 "
                f"{'—' if v['near_vel_err_median'] is None else format(v['near_vel_err_median'], '.3f')}{ex} ({v['sec']}s)")
        rows.append(row)
        (out / "results.json").write_text(json.dumps({"runs": rows, "args": {k: str(v) for k, v in vars(args).items()}},
                                                     ensure_ascii=False, indent=1))
    s = lambda a: float(np.mean([r[a]["success"] for r in rows]))  # noqa: E731
    ve = lambda a: float(np.mean([r[a]["near_vel_err_median"] for r in rows]))  # noqa: E731
    summary = {"mean_success": {a: s(a) for a in arms}, "paired": {}}
    for a, b in (("full_v", "full"), ("full_v", "full_v_prior"), ("full", "full_prior"), ("full_v_shift", "full_v"),
                 ("struct90m", "full_v"), ("full_v4", "full"), ("full_v4", "full_v"), ("full_v4", "full_v4_prior"),
                 ("full_v4_shift", "full_v4"), ("struct90m", "full_v4"), ("full_p50", "full"), ("full_pstruct", "full"),
                 ("full_detstruct", "full"), ("full_detstruct", "full_pstruct"), ("full_g", "full"), ("full_g", "full_g_prior"),
                 ("full_g_shift", "full_g"), ("struct90m", "full_g"), ("full_gc", "full"), ("full_gc", "full_g"),
                 ("full_gc", "full_gc_prior"), ("full_gc_shift", "full_gc"), ("struct90m", "full_gc")):
        if a in arms and b in arms:
            w, l = paired(rows, a, b)
            summary["paired"][f"{a} vs {b}"] = {"diff": s(a) - s(b), "wins": w, "losses": l}
            log(f"[对比] {a} − {b} = {s(a) - s(b):+.3f}（配对 {w} 比 {l}）")
    if args.episodes_from == "t11d2" and all(a in arms for a in ("full", "full_v4")):
        w, l = paired(rows, "full_v4", "full")
        diag = {"gain": s("full_v4") - s("full"), "paired": [w, l], "vel_err_full_v4": ve("full_v4"), "vel_err_full": ve("full")}
        diag["pass"] = bool(diag["gain"] >= 0.05 and diag["vel_err_full_v4"] < diag["vel_err_full"])
        log(f"[回路诊断判读] full_v4 − full = {diag['gain']:+.3f}（配对 {w} 比 {l}）；3 米内速度误差 {diag['vel_err_full_v4']:.3f} 对 "
            f"{diag['vel_err_full']:.3f} → {'满足，可跑 T11e-2' if diag['pass'] else '不满足'}")
        summary["loop_diag"] = diag
    if all(a in arms for a in ("full", "full_p50", "full_pstruct", "full_detstruct")):
        w, l = paired(rows, "full_pstruct", "full")
        lb = {"G_p": s("full_pstruct") - s("full"), "G_p50": s("full_p50") - s("full"), "G_d": s("full_detstruct") - s("full"),
              "paired_pstruct": [w, l], "vel_err": {a: ve(a) for a in ("full", "full_p50", "full_pstruct", "full_detstruct")}}
        if lb["G_p"] >= 0.05 and w >= 2 * l:
            lb["reading"] = "定位值得修：目标" + ("误差减半" if lb["G_p50"] >= 0.5 * lb["G_p"] else "接近结构化")
        elif lb["G_p"] < 0.03:
            lb["reading"] = "定位不是主因：" + ("毛病在漏检、误检" if lb["G_d"] - lb["G_p"] >= 0.05 else "视觉检测已不是瓶颈")
        else:
            lb["reading"] = "在两者之间，交用户定"
        log(f"[T11f 读法] G_p = {lb['G_p']:+.3f}（配对 {w} 比 {l}），G_p50 = {lb['G_p50']:+.3f}，G_d = {lb['G_d']:+.3f}；3 米内速度误差 "
            + "，".join(f"{a} {v:.3f}" for a, v in lb["vel_err"].items()) + f" → {lb['reading']}")
        summary["loc_bound"] = lb
    for vm, tag in (("full_gc_vp", "A3 回路"), ("full_gc_vpm", "A3-c 回路"), ("full_gc_vpn", "A3-d 回路"), ("full_gc_kf", "A3-f 回路"),
                    ("full_gc_kfp", "A3-g 回路"), ("full_gc_vpnp", "A3-g 回路")):
        vsh = vm + "_shift"
        if not all(a in arms for a in ("full_gc", vm, vsh)):
            continue
        w, l = paired(rows, vm, "full_gc")
        av = {"main": vm, "full_gc": s("full_gc"), vm: s(vm), vsh: s(vsh),
              "ratio_vp": s(vm) / max(s("full_gc"), 1e-9), "ratio_shift": s(vsh) / max(s(vm), 1e-9), "paired_vp_vs_gc": [w, l],
              "pose_err": {a: float(np.mean([r[a].get("pose_err_mean", math.nan) for r in rows])) for a in ("full_gc", vm, vsh)},
              "map": {a: {k: float(np.mean([r[a]["map"][k] for r in rows if r[a].get("map") and r[a]["map"][k] is not None]))
                          for k in ("center_err_median", "radius_err_median", "phantom_per_ep", "missing_per_ep")}
                      for a in ("full_gc", vm, vsh)}}
        av["pass"] = bool(av["ratio_vp"] >= 0.95 and av["ratio_shift"] >= 0.95)
        log(f"[{tag}判定] {vm} / full_gc = {av['ratio_vp']:.3f}（配对 {w} 比 {l}）；{vsh} / {vm} = {av['ratio_shift']:.3f}；"
            f"位姿误差 " + "，".join(f"{a} {x:.3f}" for a, x in av["pose_err"].items()) + " → " + ("成立" if av["pass"] else "不成立"))
        summary[{"full_gc_vp": "a3_verdict", "full_gc_vpm": "a3c_verdict", "full_gc_vpn": "a3d_verdict", "full_gc_kf": "a3f_verdict",
                 "full_gc_kfp": "a3g_kfp_verdict", "full_gc_vpnp": "a3g_verdict"}[vm]] = av
    for gm, tag in (("full_g", "T11g-2"), ("full_gc", "T11g-3 回路")):
        gsh = gm + "_shift"
        if not all(a in arms for a in ("full", gm, gsh)):
            continue
        w, l = paired(rows, gm, "full")
        gv = {"main": gm, gm: s(gm), "full": s("full"), gsh: s(gsh), "gain": s(gm) - s("full"),
              "paired": [w, l], "ratio_shift": s(gsh) / max(s(gm), 1e-9),
              "vel_err_ratio": ve(gm) / max(ve("full"), 1e-9)}
        if "struct90m" in arms:
            gv["ratio_struct"] = s(gm) / max(s("struct90m"), 1e-9)
        gv["pass"] = bool(gv["gain"] >= 0.05 and w >= 2 * l and gv["ratio_shift"] >= 0.95 and gv["vel_err_ratio"] <= 0.75)
        log(f"[{tag} 判定] {gm} − full = {gv['gain']:+.3f}（配对 {w} 比 {l}）；{gsh} / {gm} = {gv['ratio_shift']:.3f}；"
            f"速度误差比 {gv['vel_err_ratio']:.3f}" + (f"；{gm} / struct90m = {gv['ratio_struct']:.3f}" if "ratio_struct" in gv else "")
            + f" → {'成立' if gv['pass'] else '不成立'}")
        summary["t11g2_verdict" if gm == "full_g" else "t11g3_verdict"] = gv
    sh = main_v + "_shift"
    if all(a in arms for a in ("full", main_v, sh)):
        w, l = paired(rows, main_v, "full")
        verdict = {"main": main_v, main_v: s(main_v), "full": s("full"), sh: s(sh),
                   "gain": s(main_v) - s("full"), "paired": [w, l], "ratio_shift": s(sh) / max(s(main_v), 1e-9),
                   "vel_err_ratio": ve(main_v) / max(ve("full"), 1e-9)}
        verdict["pass"] = bool(verdict["gain"] >= 0.05 and w >= 2 * l and verdict["ratio_shift"] >= 0.95
                               and verdict["vel_err_ratio"] <= 0.7)
        log(f"[判定] {main_v} − full = {verdict['gain']:+.3f}（配对 {w} 比 {l}）；{sh} / {main_v} = {verdict['ratio_shift']:.3f}；"
            f"速度误差比 {verdict['vel_err_ratio']:.3f} → {'成立' if verdict['pass'] else '不成立'}")
        summary["verdict"] = verdict
    (out / "results.json").write_text(json.dumps({"runs": rows, "summary": summary,
                                                 "args": {k: str(v) for k, v in vars(args).items()}}, ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
