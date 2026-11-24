"""修复 R5 诊断（方向验证板「修复 R5 细化」）的读数：R4 确认段里 full_gc_bc_at30 超时的回合卡在哪，换哪项特权能救回。
只在 `dirchk-r3-eval` 的子集上回放（超时组 + 同数的成功对照组），每回合随机数按原回合号取，结局应与 R4 确认段逐回合相同。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/r5_read.py --r4 reports/V9-DIRECTION-CHECK/T10/r4-confirm/results.json \
        --r5 reports/V9-DIRECTION-CHECK/T10/r5-diag --out reports/V9-DIRECTION-CHECK/T10/r5-diag/reading.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

BC, ST, NULL = "full_gc_bc_at30", "struct90m", "full_gc_bc_at30_rs1"
SWAPS = {"位姿": "full_gc_tp_r40t", "地图": "full_gc_km_bc_at30", "动力学": "full_gc_ms_bc_at30",
         "跟踪区域": "full_gc_r7_bc_at30", "检测": "full_detstruct_bc_at30"}
LAST, HALF, NET_MIN, T_NULL_MIN = 40, 20, 0.5, 10
NAMES = {"N": "自以为到了", "S": "没有安全的候选", "W": "停着不走", "O": "在走但原地打转", "L": "还在走，时间不够"}
# 逐步记录的列（t11e2.trace_row 加被挡、p0）
T_, AX, AY, EX, EY, P_, H_, S_, DT, DE, TOL, NF, NS, SF, SS, NTRK, NMAP, BLK, P0 = range(19)


def step_label(r):
    if r[DE] < r[TOL]:
        return "arrived"
    if r[NS] + r[SS] == 0:
        return "no_safe"
    if r[S_] == 0:
        return "wait"
    return "move"


def classify(tr):
    """超时回合最后 LAST 步的卡法。"""
    last = [r for r in tr if r[T_] >= tr[-1][T_] - LAST + 1]
    lab = [step_label(r) for r in last]
    c = {k: lab.count(k) for k in ("arrived", "no_safe", "wait", "move")}
    net = float(np.hypot(last[-1][AX] - last[0][AX], last[-1][AY] - last[0][AY]))
    if c["arrived"] >= HALF:
        k = "N"
    elif c["no_safe"] >= HALF:
        k = "S"
    elif c["wait"] >= HALF:
        k = "W"
    elif net < NET_MIN:
        k = "O"
    else:
        k = "L"
    w = [r for r, q in zip(last, lab) if q == "wait"]       # 停着时为什么不走
    why = {"柱子堵路": sum(r[NF] == 0 for r in w), "盘挡着": sum(r[NF] > 0 and r[NS] == 0 for r in w),
           "原地最近": sum(r[NS] > 0 for r in w)}
    return {"class": k, "counts": c, "net_last": net, "wait_why": why, "true_goal_end": tr[-1][DT], "est_goal_end": tr[-1][DE],
            "pose_err_end": float(np.hypot(tr[-1][AX] - tr[-1][EX], tr[-1][AY] - tr[-1][EY])),
            "blocked_last": sum(r[BLK] for r in last), "n_trk_mean_last": float(np.mean([r[NTRK] for r in last]))}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--r4", type=Path, required=True)
    ap.add_argument("--r5", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    r4 = {r["seed"]: r for r in json.loads(args.r4.read_text())["runs"]}
    d5 = json.loads((args.r5 / "results.json").read_text())
    if d5["args"]["episodes_from"] != "r3":
        raise RuntimeError("不是 dirchk-r3-eval")
    r5 = {r["seed"]: r for r in d5["runs"]}
    tr = {int(k): v for k, v in json.loads((args.r5 / "traces.json").read_text()).items()}
    sub = json.loads((args.r5 / "subset.json").read_text())
    groups = {int(k): v for k, v in sub["groups"].items()}   # 种子 → {"timeout": [...], "control": [...]}
    seeds = sorted(r5)
    out = {"check": {}, "groups": {}}
    ok = True
    for s in seeds:                                          # 核对：回放的结局与 R4 确认段逐回合相同
        idx = r5[s]["subset"]
        for a in (BC, ST):
            same = [r5[s][a]["outcomes"][k] == r4[s][a]["outcomes"][i] for k, i in enumerate(idx)]
            out["check"][f"{s}/{a}"] = int(len(same) - sum(same))
            ok &= all(same)
        if any(r4[s][BC]["outcomes"][i] != "timeout" for i in groups[s]["timeout"]):
            ok = False
    out["check_ok"] = bool(ok)
    arms = [BC, ST, NULL] + list(SWAPS.values())
    res = {g: {a: {"success": 0, "collision": 0, "timeout": 0} for a in arms} for g in ("timeout", "control")}
    for s in seeds:
        pos = {i: k for k, i in enumerate(r5[s]["subset"])}
        for g in ("timeout", "control"):
            for i in groups[s][g]:
                for a in arms:
                    res[g][a][r5[s][a]["outcomes"][pos[i]]] += 1
    out["outcomes"] = res
    cls = []
    for s in seeds:
        byi = {e["i"]: e for e in tr[s][BC]}
        for i in groups[s]["timeout"]:
            c = classify(byi[i]["trace"])
            c |= {"seed": s, "i": i, "map": {k: byi[i]["map"][k] for k in ("phantom", "missing")} if byi[i].get("map") else None,
                  "struct": r4[s][ST]["outcomes"][i]}
            cls.append(c)
    out["classes"] = cls
    n_t = len(cls)
    cnt = {k: sum(c["class"] == k for c in cls) for k in NAMES}
    out["class_counts"] = cnt
    main_cls = next((k for k, v in cnt.items() if v * 2 >= n_t), None)
    out["main_class"] = main_cls
    lab_rate = {}                                            # 只报告：各组每步标签的比例（bc 与 struct90m）
    for a in (BC, ST):
        for g in ("timeout", "control"):
            labs = [step_label(r) for s in seeds for e in tr[s][a] if e["i"] in groups[s][g] for r in e["trace"]]
            lab_rate[f"{a}/{g}"] = {k: labs.count(k) / max(len(labs), 1) for k in ("arrived", "no_safe", "wait", "move")}
    out["step_label_rate"] = lab_rate
    t_null = res["timeout"][NULL]["timeout"]
    out["t_null"] = t_null
    priv = []
    for name, a in SWAPS.items():
        tx = res["timeout"][a]["timeout"]
        if t_null >= T_NULL_MIN and tx * 2 <= t_null:
            priv.append(name)
    out["privileges"] = priv
    if not ok:
        reading = "核对没过：回放与 R4 确认段不是逐回合相同；先找原因，这次读数作废"
    else:
        parts = []
        if t_null < T_NULL_MIN:
            parts.append(f"换噪声后 {n_t} 个超时只剩 {t_null} 个：超时多半是偶然的，单换特权的救回不可读")
        elif priv:
            parts.append(f"换噪声后还剩 {t_null} 个超时；单换{'、'.join(priv)}能把超时压到一半以下")
        else:
            parts.append(f"换噪声后还剩 {t_null} 个超时；单换哪项特权都压不到一半")
        if main_cls is None:
            parts.append("卡法分散，没有过半的：报告用户再定")
        else:
            parts.append(f"主要卡法是「{NAMES[main_cls]}」（{cnt[main_cls]} / {n_t}）：下一步针对这个卡法设计修复 R6，"
                         "只用自己的观测，在新回合 `dirchk-r4-eval` 上确认")
        reading = "；".join(parts)
    out["reading"] = reading
    print("核对（回放对 R4 确认段，不同的回合数）：" + "，".join(f"{k} {v}" for k, v in out["check"].items()))
    for g in ("timeout", "control"):
        print(f"{g} 组：" + "；".join(f"{a} 成功 {x['success']} 撞上 {x['collision']} 超时 {x['timeout']}" for a, x in res[g].items()))
    print(f"卡法（{n_t} 个超时）：" + "，".join(f"{NAMES[k]} {v}" for k, v in cnt.items()))
    for c in cls:
        print(f"  s{c['seed']} #{c['i']} {c['class']} 末 {LAST} 步 {c['counts']} 净位移 {c['net_last']:.2f} 停着为什么 {c['wait_why']} "
              f"真/估离目标 {c['true_goal_end']:.2f}/{c['est_goal_end']:.2f} 位姿误差 {c['pose_err_end']:.3f} 被挡 {c['blocked_last']} "
              f"跟踪 {c['n_trk_mean_last']:.1f} 地图 {c['map']} struct90m {c['struct']}")
    for k, v in lab_rate.items():
        print(f"  每步标签 {k}：" + "，".join(f"{q} {x:.3f}" for q, x in v.items()))
    print("读法 →", reading)
    if args.out:
        args.out.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
