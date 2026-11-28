"""A46 静态与纯 CPU 核对。可导入 t11e2 的纯函数；不调用 setup_episode / generate_episode，不跑 main。"""
from __future__ import annotations

import ast
import json
import math
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[4]
DC = ROOT / "reports" / "V9-DIRECTION-CHECK"
T10 = DC / "T10"
sys.path.insert(0, str(T10))
sys.path.insert(0, str(DC / "T5"))

import t11e2 as E2  # noqa: E402
import t11c2b  # noqa: E402
import t11a  # noqa: E402
from ainerzero.v9.experiments.s4 import world as W  # noqa: E402
from ainerzero.v9.experiments.s5.render import FOV as CAM_FOV  # noqa: E402

HERE = Path(__file__).resolve().parent
EV = HERE / "evidence"
M = E2.B2_MAIN
ARMS = ("oracle", "struct90m_lk180_w15", "struct180m_lk180_w15",
        M, M + "_c180", M + "_vpn", M + "_c180_vpn")
PRIV = ("_tp", "_ms", "_km", "_r7", "_pl", "_nn", "_eq", "_bk", "_mp", "_gp", "_tt",
        "_rs", "_pm", "_kf", "_s90", "_sig", "_phys", "_prior", "_fx")


def arm_flags(arm: str) -> dict:
    """照 run_full / run_struct 的子串规则列分支，不跑回合。"""
    base = E2.diag_base(arm)
    vel = "_v" in arm.replace("_vp", "")
    return {
        "arm": arm,
        "diag_base": base,
        "in_pmode": base in E2.PMODE,
        "path": ("oracle" if arm == "oracle" else
                 "run_struct" if arm == "struct90m" or __import__("re").fullmatch(r"struct(90|180)m_lk\d+(_w\d+)?", arm)
                 else "run_full"),
        "fov180": arm.startswith("struct180m"),
        "rig": "_c180" in arm,
        "vpn": "_vpn" in arm,
        "vpm_via_vpn": "_vpm" in arm or "_vpn" in arm,
        "vp": "_vp" in arm,
        "vpnf": "_vpnf" in arm,
        "vel_after_strip_vp": vel,
        "needs_gate_piece": "_v" in arm.replace("_vp", ""),
        "would_look_like_vel_without_strip": "_v" in arm,
        "bc": "_bc" in arm,
        "gc": "_gc" in arm,
        "g": "_g" in arm,
        "kf": "_kf" in arm,
        "fx": E2.fx_opts(arm) is not None,
        "priv_hits": [t for t in PRIV if t in arm.replace("_vp", "") or (t == "_vp" and "_vp" in arm and "_vpn" not in arm)],
        "half_v": math.pi / 2 if "_c180" in arm else math.pi / 4,
    }


def test_tokens():
    rows = [arm_flags(a) for a in ARMS]
    bad = []
    for r in rows:
        if r["in_pmode"] or r["vel_after_strip_vp"] or r["kf"] or r["fx"] or r["vpnf"] or r["priv_hits"]:
            bad.append(r)
        if r["arm"].endswith("_vpn") and not r["vp"]:
            bad.append(("vpn should set vp", r["arm"]))
        if r["arm"].endswith("_vpn") and r["would_look_like_vel_without_strip"] and r["vel_after_strip_vp"]:
            bad.append(("strip failed", r["arm"]))
    # _vpn 含 _vp；去掉 _vp 之后不再含 _v。不剥的话会被当成速度读出。
    raw = M + "_c180_vpn"
    stripped = raw.replace("_vp", "")
    if "_v" in raw and "_v" in stripped:
        bad.append(("strip left _v", stripped))
    if "_v" not in raw:
        bad.append("raw vpn should contain _v")
    return {"arms": rows, "bad": bad, "stripped_mcv": stripped}


def test_geometry():
    bad = []
    # +45° 相机的正前方，转到云台系应落在 +45°
    c, s = math.cos(math.pi / 4), math.sin(math.pi / 4)
    fwd = E2._rot((1.0, 0.0), c, s)
    if abs(fwd[0] - c) > 1e-12 or abs(fwd[1] - s) > 1e-12:
        bad.append(("rot+45", fwd))
    c2, s2 = math.cos(-math.pi / 4), math.sin(-math.pi / 4)
    back = E2._rot((1.0, 0.0), c2, s2)
    if abs(back[0] - c2) > 1e-12 or abs(back[1] - s2) > 1e-12:
        bad.append(("rot-45", back))
    if E2.RIG_OFFS != (math.pi / 4, -math.pi / 4):
        bad.append(("offs", E2.RIG_OFFS))
    # to_map：云台朝 +y（π/2）时，云台系 (1,0) 落到地图的 +y
    mapped = E2.GDetector.to_map([(1.0, 0.0)], (2.0, 3.0), math.pi / 2)
    if abs(mapped[0, 0] - 2.0) > 1e-12 or abs(mapped[0, 1] - 4.0) > 1e-12:
        bad.append(("to_map", mapped.tolist()))
    # 去重半径是严格小于
    far = [(0.0, 0.0)], [(0.45, 0.0)]
    merged, n = E2.merge_cross(far[0], far[1], 0.45, lambda x: x, lambda x, y: ((x[0] + y[0]) / 2, (x[1] + y[1]) / 2))
    if n != 0 or len(merged) != 2:
        bad.append(("radius_eq", n, merged))
    near, n2 = E2.merge_cross([(0.0, 0.0)], [(0.449, 0.0)], 0.45, lambda x: x,
                              lambda x, y: ((x[0] + y[0]) / 2, (x[1] + y[1]) / 2))
    if n2 != 1 or abs(near[0][0] - 0.2245) > 1e-9:
        bad.append(("radius_lt", n2, near))
    # 柱子按 patch 数加权；匈牙利一对一
    pa = [((0.0, 0.0), 0.4, 2), ((5.0, 0.0), 0.4, 2)]
    pb = [((0.2, 0.0), 0.4, 6), ((9.0, 0.0), 0.4, 3)]

    def comb(x, y):
        w = x[2] + y[2]
        return ((x[0][0] * x[2] + y[0][0] * y[2]) / w, (x[0][1] * x[2] + y[0][1] * y[2]) / w), (x[1] * x[2] + y[1] * y[2]) / w, w
    out, npair = E2.merge_cross(pa, pb, 1.0, lambda x: x[0], comb)
    # 只有 (0,0) 与 (0.2,0) 配上；权重 2:6 → 0.15
    paired = [p for p in out if isinstance(p[0], tuple) and abs(p[0][0] - 0.15) < 1e-9]
    if npair != 1 or not paired:
        bad.append(("pil_w", npair, out))
    # 两台相机各有自己的前一帧槽
    rig = E2.RigDetector(None, None, None, None)
    if len(rig.cams) != 2 or rig.cams[0] is rig.cams[1] or rig.cams[0].prev is not None or rig.cams[1].prev is not None:
        bad.append("cams")
    if rig.cams[0].prev is rig.cams[1].prev and rig.cams[0].prev is not None:
        bad.append("shared prev")
    rig.cams[0].prev = "L"
    if rig.cams[1].prev is not None:
        bad.append("prev leaked")
    # 可靠区：两台相机 180°、5 米；一台是 vism 90°、5 米；结构化参照是 7 米
    if E2.RIG_REGION != (math.pi / 2, 5.0):
        bad.append(("rig_region", E2.RIG_REGION))
    if t11c2b.REGION["vism"] != (math.pi / 4, 5.0):
        bad.append(("vism", t11c2b.REGION["vism"]))
    if t11c2b.REGION["struct90m"] != (math.pi / 4, 7.0) or t11c2b.REGION["struct180m"] != (math.pi / 2, 7.0):
        bad.append(("struct_region", t11c2b.REGION["struct90m"], t11c2b.REGION["struct180m"]))
    if W.VIEW_RANGE != 7.0 or abs(W.FOV - math.pi) > 1e-12:
        bad.append(("world_view", W.VIEW_RANGE, W.FOV))
    if abs(CAM_FOV - math.pi / 2) > 1e-12:
        bad.append(("cam_fov", CAM_FOV))
    if abs(W.SIGMA - 0.05) > 1e-12:
        bad.append(("sigma", W.SIGMA))
    return {"bad": bad, "merge_disc": E2.MERGE_DISC, "merge_pil": E2.MERGE_PIL,
            "pose_range": E2.POSE_RANGE, "assoc": t11a.ASSOC}


def independent_blocked(pairs, a_est, P, last_cmd, pi_):
    """按 2cbd0389 里内联的式子誊写，不调用 blocked_update。"""
    ao, iv, n_a = np.zeros(2), 0.0, 0
    for m_xy, rel, rv in pairs:
        ao = ao + (np.array(m_xy) - rel) / rv
        iv += 1.0 / rv
        n_a += 1
    if not iv > 0:
        return None
    a_bar, Rb = ao / iv, 1.0 / iv
    P0 = max(P - t11a.MOTION_SIGMA ** 2, 0.0)
    S1, S0 = P + Rb, P0 + Rb
    d1 = float(np.sum((a_bar - a_est) ** 2))
    d0 = float(np.sum((a_bar - (a_est - last_cmd)) ** 2))
    llr = (-d0 / (2 * S0) - math.log(S0)) - (-d1 / (2 * S1) - math.log(S1))
    lo = math.log(pi_ / (1 - pi_)) + llr
    p0 = 1.0 / (1.0 + math.exp(-lo)) if lo > -700 else 0.0
    c2 = float(np.sum(last_cmd ** 2))
    a_est = a_est - p0 * last_cmd
    P = (1 - p0) * P + p0 * P0 + p0 * (1 - p0) * c2 / 2
    return a_est, P, p0, [p0, n_a, math.sqrt(c2), math.sqrt(d1), math.sqrt(S1), llr, pi_]


def test_blocked():
    rng = np.random.default_rng(0)
    bad = []
    # 空配对
    if E2.blocked_update([], np.zeros(2), 0.1, np.array([0.2, 0.0]), 0.01) is not None:
        bad.append("empty")
    for i in range(30):
        k = int(rng.integers(1, 4))
        pairs = []
        for _ in range(k):
            pairs.append((rng.normal(size=2), rng.normal(size=2), float(rng.uniform(0.01, 0.2))))
        a = rng.normal(size=2)
        cmd = rng.normal(size=2) * 0.2
        P = float(rng.uniform(0.0, 0.05))
        pi = float(rng.uniform(0.001, 0.5))
        got = E2.blocked_update(pairs, a.copy(), P, cmd.copy(), pi)
        ref = independent_blocked(pairs, a.copy(), P, cmd.copy(), pi)
        if got is None or ref is None:
            bad.append(("none", i))
            continue
        if np.max(np.abs(got[0] - ref[0])) > 1e-12 or abs(got[1] - ref[1]) > 1e-12 or abs(got[2] - ref[2]) > 1e-12:
            bad.append(("num", i, got, ref))
        if [round(x, 12) for x in got[3]] != [round(x, 12) for x in ref[3]]:
            bad.append(("row", i))
    return {"bad": bad, "n": 30}


def test_h_and_consist():
    bad = []
    smoke = json.loads((DC / "C3R" / "smoke-explore" / "results.json").read_text())
    old = json.loads((DC / "C3" / "c3-smoke" / "results.json").read_text())
    h_rows = []
    for r in smoke["runs"]:
        for arm, z in r.items():
            if not isinstance(z, dict) or "h_ep" not in z:
                continue
            s0, s1 = sum(p[0] for p in z["h_ep"]), sum(p[1] for p in z["h_ep"])
            h_rows.append({"seed": r["seed"], "arm": arm, "h": [s0, s1], "tot": [z["near_n"], z["trk_aged_n"]]})
            if (s0, s1) != (z["near_n"], z["trk_aged_n"]):
                bad.append(("h_sum", r["seed"], arm))
            # 年龄门槛用的是 trk 第一元。冒烟结果里 h_ep 已汇总，这里只核对与合计一致。
    # 结局与旧冒烟逐回合相同（h_ep 是后加的汇总）
    for a, b in zip(smoke["runs"], old["runs"]):
        if a["seed"] != b["seed"]:
            bad.append("seed order")
        for arm in ARMS:
            if a[arm]["outcomes"] != b[arm]["outcomes"]:
                bad.append(("outcome", a["seed"], arm))
    cons = json.loads((DC / "C3" / "consist-b2dev" / "results.json").read_text())
    dev = json.loads((DC / "B-I2R2" / "dev" / "results.json").read_text())
    c0 = next(r for r in cons["runs"] if r["seed"] == 0)
    d0 = next(r for r in dev["runs"] if r["seed"] == 0)
    same = c0[M]["outcomes"] == d0[M]["outcomes"]
    if not same:
        bad.append("consist outcomes differ")
    n = len(c0[M]["outcomes"])
    return {"bad": bad, "h_rows": h_rows, "consist_n": n, "consist_same": same,
            "consist_success": c0[M]["success"], "dev_success": d0[M]["success"]}


def test_namespace_and_files():
    src = (T10 / "t11e2.py").read_text()
    # 命名空间只从 c3-final 的 setup 项进入
    ns_hits = src.count('"dirchk-c3-final"')
    seed_hits = src.count("20261140")
    # 运行时会读的 T5/T10 文件（七个臂、c3-final 的参数）
    seeds = (0, 1, 2)
    read = []
    for s in seeds:
        read += [
            f"T5/t11c1b/ckpt/detb-s{s}.safetensors",
            f"T5/t11c1b-c1/ckpt/detb-s{s}.safetensors",
            f"T5/t11g-c1/ckpt/detg-s{s}.safetensors",
            f"T5/t11e1b/ckpt/detv-s{s}.safetensors",
            f"T5/a3-pillar/ckpt/detp-s{s}.safetensors",
            f"T5/t11g-b/ckpt/detg-s{s}.safetensors",
        ]
    read += [
        "T5/t11c1c/results.json", "T5/t11e1b/results.json", "T5/t11g-c1/results.json",
        "T5/t11c1b-c1/results.json", "T5/t11c1b-c1-confirm/results.json", "T5/a3b/results.json",
        "T10/t11d2/results.json",
    ]
    # 冻结清单：直接数 c3_freeze.py 的字面量，不靠运行
    fz = (DC / "C3R" / "c3_freeze.py").read_text()
    tree = ast.parse(fz)
    listed = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") in ("CKPT", "RESULTS", "EXTRA") for t in node.targets):
            listed.append(ast.literal_eval(node.value))
    ckpt, results, extra = listed
    art = [f"T5/{c.format(s=s)}.safetensors" for s in seeds for c in ckpt] + list(results) + list(extra)
    missing = [p for p in read if p not in art]
    extra_art = [p for p in art if p not in read and not p.endswith(".py") and not p.endswith(".sh")]
    # n = 6 时 build 的 job 不加盘数，和改前的 5 元组相同
    def job(n_disks):
        base = ("ns", 0, 1, 0, ("DEFAULT",))
        return base + ((n_disks,) if n_disks != 6 else ())
    return {
        "ns_literals": ns_hits, "seed_literals": seed_hits,
        "final_ns": E2.C3_FINAL_NS, "final_seed": E2.C3_FINAL_SEED0,
        "explore_ns": E2.C3_EXPLORE_NS,
        "registered_has_c3": "dirchk-c3-final" in W.REGISTERED,
        "missing_from_artifacts": missing,
        "artifact_not_in_runtime_read_list": extra_art,
        "n_artifacts_expected": len(art),
        "job6": job(6), "job12": job(12),
        "range6_eq": list(range(6)) == list(range(np.zeros((3, 6)).shape[1])),
    }


def guard_coverage():
    """作者 20 个用例对照守卫分支。不跑 t11e2。"""
    covered = {
        "no_freeze": True,
        "freeze_missing": True,
        "freeze_empty": True,
        "freeze_b2": True,
        "arms_incomplete": True,
        "arms_dup": True,
        "episodes_30": True,
        "seeds_01": True,
        "audit": True,
        "skip_repro": True,
        "trace": True,
        "subset": True,
        "n_disks": True,
        "samples": True,
        "diagnostic": True,
        "extra_arm": True,
        "no_readout": True,
        "bad_gcdir": True,
        "c180_other_part": True,
        "struct180_other_part": True,
    }
    not_run = ["--feat", "--stream", "--steps", "--n-train-self", "--n-cal", "--v4dir",
               "wrong --gdir", "wrong --vdir", "wrong --pdir", "wrong --bdir",
               "seeds 2,1,0", "episodes 301", "c3-explore 子集臂", "--replay-variants"]
    return {"author_cases": len(covered), "not_exercised_but_same_guard": not_run}


def main():
    EV.mkdir(parents=True, exist_ok=True)
    out = {
        "tokens": test_tokens(),
        "geometry": test_geometry(),
        "blocked": test_blocked(),
        "h_consist": test_h_and_consist(),
        "files": test_namespace_and_files(),
        "guards": guard_coverage(),
    }
    # 去掉大列表里的重复，方便读
    (EV / "static_summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    brief = {
        "token_bad": out["tokens"]["bad"],
        "geom_bad": out["geometry"]["bad"],
        "blocked_bad": out["blocked"]["bad"],
        "h_bad": out["h_consist"]["bad"],
        "consist_same": out["h_consist"]["consist_same"],
        "consist_n": out["h_consist"]["consist_n"],
        "missing_artifacts": out["files"]["missing_from_artifacts"],
        "ns": out["files"]["final_ns"],
        "seed": out["files"]["final_seed"],
        "ns_literals": out["files"]["ns_literals"],
        "registered": out["files"]["registered_has_c3"],
        "job6": out["files"]["job6"],
        "n_art": out["files"]["n_artifacts_expected"],
        "struct_note": "struct regions are 7m; see geometry",
    }
    print(json.dumps(brief, ensure_ascii=False, indent=1))
    ok = not any([brief["token_bad"], brief["geom_bad"], brief["blocked_bad"], brief["h_bad"]]) and brief["consist_same"] and not brief["missing_artifacts"]
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
