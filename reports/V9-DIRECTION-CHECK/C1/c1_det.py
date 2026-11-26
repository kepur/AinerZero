"""阶段 C1-a（方向验证板，探索，不算证据）：冻结的检测器在更挤的画面上（12 个盘）过离线门。只推理。

检测器同 T11g-3：T11c-1b 连通块（阈值 10/11）、T11g-b 盘心回归、块内投票聚类（半径 0.35，簇 ≥ 2 个 patch）、
T11g-b 的距离校准；三个种子都不重训。集合是新留出集 `dirchk-c1-dettest` 的 20 个世界，同一批世界各渲染 6 个盘
（对照）和 12 个盘，外观 DEFAULT 与 SHIFT_ALL，取样同 T11g-3 留出集（间隔 t5.EVAL_STRIDE，起点 3）。
口径用 t11g.evaluate 与 t11g3.tails。判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的「阶段 C1 细化」C1-a。
修复后的确认（BOARD「阶段 C1-a 结果」修复第 2 步）：--gdir 换成续训的定位网络、--ns 换成新留出集、--ref-gdir t11g-b；
第 5 条的参照改用参照网络在同一集合 6 个盘上的值，另判 6 个盘不退化（召回、精度不低于参照 − 0.02）。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/C1/c1_det.py --out reports/V9-DIRECTION-CHECK/C1/c1a
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
T5 = HERE.parent / "T5"
sys.path.insert(0, str(T5))

import numpy as np  # noqa: E402

import t5  # noqa: E402
import t11c1b  # noqa: E402
import t11c1c  # noqa: E402
import t11g as TG  # noqa: E402
import t11g3 as TG3  # noqa: E402

TEST_NS = "dirchk-c1-dettest"
KINDS = ("DEFAULT", "SHIFT_ALL")
DISKS = (6, 12)
MAIN_N = 12


def judge(runs, ref=None):
    """板上 C1-a 的五条；都按三个种子的均值，斜率按每个种子。ref：参照网络的 runs（修复后的确认），第 5 条与不退化用它的 6 个盘。"""
    mean = lambda n, kind, key, src="eval": float(np.mean([r[src][str(n)][kind][key] for r in runs]))  # noqa: E731
    v = {"err5": mean(MAIN_N, "DEFAULT", "err5_median"), "shift_err5": mean(MAIN_N, "SHIFT_ALL", "err5_median"),
         "recall": {f"{n} {k}": mean(n, k, "recall5") for n in DISKS for k in KINDS},
         "precision": {f"{n} {k}": mean(n, k, "precision") for n in DISKS for k in KINDS},
         "tails": {k: {"p90": mean(MAIN_N, k, "p90_3", "tails"), "frac": mean(MAIN_N, k, "frac_gt0.2_3", "tails")} for k in KINDS},
         "slopes": {f"s{r['seed']} {k}": r["eval"][str(MAIN_N)][k]["range_slope"] for r in runs for k in KINDS}}
    rec12 = v["recall"]
    v["c1_err5"] = v["err5"] <= 0.09
    v["c2_shift"] = v["shift_err5"] <= 1.2 * v["err5"] and rec12[f"{MAIN_N} SHIFT_ALL"] >= 0.9 * rec12[f"{MAIN_N} DEFAULT"]
    v["c3_slope"] = all(TG.SLOPE_OK[0] <= s <= TG.SLOPE_OK[1] for s in v["slopes"].values())
    v["c4_tails"] = all(x["p90"] <= 0.15 and x["frac"] <= 0.06 for x in v["tails"].values())
    r6 = {k: (mean(6, k, "recall5"), mean(6, k, "precision")) if ref is None else
          tuple(float(np.mean([r["eval"]["6"][k][key] for r in ref])) for key in ("recall5", "precision")) for k in KINDS}
    v["ref6"] = {k: {"recall": r6[k][0], "precision": r6[k][1]} for k in KINDS}
    v["c5_crowd"] = all(v["recall"][f"{MAIN_N} {k}"] >= r6[k][0] - 0.05 and v["precision"][f"{MAIN_N} {k}"] >= r6[k][1] - 0.05 for k in KINDS)
    v["pass"] = bool(v["c1_err5"] and v["c2_shift"] and v["c3_slope"] and v["c4_tails"] and v["c5_crowd"])
    if ref is not None:
        v["no_regress6"] = all(v["recall"][f"6 {k}"] >= r6[k][0] - 0.02 and v["precision"][f"6 {k}"] >= r6[k][1] - 0.02 for k in KINDS)
        v["pass"] = bool(v["pass"] and v["no_regress6"])
    return v


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--n", type=int, default=t5.N_EVAL)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--ns", default=TEST_NS)
    ap.add_argument("--gdir", default=TG3.G_DIR, help="定位网络目录（T5 下）")
    ap.add_argument("--ref-gdir", default=None, help="修复后的确认：参照的定位网络目录（T5 下）")
    args = ap.parse_args()
    if args.ref_gdir is not None and (args.ns == TEST_NS or args.gdir == args.ref_gdir):
        raise RuntimeError(f"修复后的确认要用新留出集（不是 {TEST_NS}），定位网络要和参照不同")
    if args.seeds != "0,1,2" or args.n != t5.N_EVAL:
        raise RuntimeError(f"C1-a 按板上写的跑：种子 0,1,2，{t5.N_EVAL} 个世界")
    fh = open(t5.LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("m0-worker.lock 忙，退出", flush=True)
        return 75
    out = args.out if args.out.is_absolute() else t5.ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    logf = open(out / "log.txt", "w")

    def log(msg):
        print(msg, flush=True)
        logf.write(msg + "\n")
        logf.flush()

    t0 = time.time()
    data = {}
    for n in DISKS:
        fr, _, _, ag, ps, vs = TG.build_g(args.ns, args.n, t5.EVAL_STRIDE, 3, list(KINDS), args.workers, n_disks=n)
        if ps.shape[1] != n or vs.shape[1] != n:
            raise RuntimeError(f"渲染出的盘数不是 {n}")
        data[n] = (fr, ag, ps, vs)
        seen = (vs >= 1).sum(1)
        log(f"[data] {args.ns} {n} 个盘：{len(ag)} 个样本，画面里平均看到 {seen.mean():.2f} 个盘；{time.time() - t0:.0f}s")
    runs, ref_runs = [], []
    for gdir in [args.gdir] + ([args.ref_gdir] if args.ref_gdir else []):
        g_res = json.loads((T5 / gdir / "results.json").read_text())
        if not g_res.get("verdict", {}).get("pass"):
            raise RuntimeError(f"{gdir} 没有判为成立")
        g_runs = g_res["runs"]
        for seed in (int(s) for s in args.seeds.split(",")):
            ck = T5 / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"
            gck = T5 / gdir / "ckpt" / f"detg-s{seed}.safetensors"
            grow = next(r for r in g_runs if r["seed"] == seed)
            if hashlib.sha256(gck.read_bytes()).hexdigest() != grow["gnet_sha256"]:
                raise RuntimeError(f"{gdir} detg-s{seed} 与登记的哈希不一致")
            if grow["detector_sha256"] != hashlib.sha256(ck.read_bytes()).hexdigest():
                raise RuntimeError(f"{gdir} 的连通块检测器不是 detb-s{seed}")
            base = t11c1b.make_net(seed); base.load_weights(str(ck))
            gnet = TG.load_gnet(seed, ck, gck)
            cal_g = grow["calibration"]["G"]
            row = {"seed": seed, "detector_sha256": grow["detector_sha256"], "gnet_sha256": grow["gnet_sha256"], "gdir": gdir,
                   "decode": {"cluster_r": TG3.CLUSTER_R, "cluster_min": TG3.CLUSTER_MIN}, "eval": {}, "tails": {}}
            for n in DISKS:
                fr, ag, ps, vs = data[n]
                row["eval"][str(n)], row["tails"][str(n)] = {}, {}
                for kind in KINDS:
                    ob, og = t11c1c.infer(base, fr[kind]), t11c1c.infer(gnet, fr[kind])
                    dets = [TG.apply_calib(TG3.raw_Gc(ob[k], og[k]), cal_g) for k in range(len(ob))]
                    e, t = TG.evaluate(dets, ag, ps, vs), TG3.tails(dets, ag, ps, vs)
                    row["eval"][str(n)][kind], row["tails"][str(n)][kind] = e, t
                    log(f"[{gdir} s{seed} {n:2d} 盘 {kind:9s}] 精度 {e['precision']:.3f} 召回(≤5m) {e['recall5']:.3f} 误差中位(≤5m) {e['err5_median']:.3f} | "
                        + "，".join(f"{b} 米 {x['median']:.3f}" if x["median"] is not None else f"{b} 米 —" for b, x in e["by_range"].items())
                        + f" | 斜率 {e['range_slope']:.3f} | 3 米内 p90 {t['p90_3']:.3f}，>0.2 占 {t['frac_gt0.2_3']:.3f}")
            (runs if gdir == args.gdir else ref_runs).append(row)
            (out / "results.json").write_text(json.dumps({"runs": runs, "ref_runs": ref_runs, "args": vars(args) | {"out": str(args.out)}},
                                                         ensure_ascii=False, indent=1))
    v = judge(runs, ref_runs or None)
    log(f"[判定] 1 误差 {v['err5']:.3f} ≤ 0.09：{v['c1_err5']}；2 全换 {v['shift_err5']:.3f}，召回 "
        f"{v['recall'][f'{MAIN_N} SHIFT_ALL']:.3f}/{v['recall'][f'{MAIN_N} DEFAULT']:.3f}：{v['c2_shift']}；3 斜率 "
        f"{min(v['slopes'].values()):.3f}–{max(v['slopes'].values()):.3f}：{v['c3_slope']}；4 拖尾 "
        + "，".join(f"{k} p90 {x['p90']:.3f} >0.2 {x['frac']:.3f}" for k, x in v["tails"].items()) + f"：{v['c4_tails']}；5 挤 "
        + "，".join(f"{k} 召回 {v['recall'][f'{MAIN_N} {k}']:.3f}/{v['ref6'][k]['recall']:.3f} 精度 {v['precision'][f'{MAIN_N} {k}']:.3f}/{v['ref6'][k]['precision']:.3f}"
                   for k in KINDS) + f"：{v['c5_crowd']}"
        + ("" if not ref_runs else "；6 个盘不退化 " + "，".join(f"{k} 召回 {v['recall'][f'6 {k}']:.3f} 精度 {v['precision'][f'6 {k}']:.3f}" for k in KINDS)
           + f"：{v['no_regress6']}") + f" → {'过' if v['pass'] else '不过'}")
    (out / "results.json").write_text(json.dumps({"runs": runs, "ref_runs": ref_runs, "verdict": v, "args": vars(args) | {"out": str(args.out)}},
                                                 ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
