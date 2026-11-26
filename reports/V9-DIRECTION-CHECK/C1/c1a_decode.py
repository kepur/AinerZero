"""阶段 C1-a 修复第 1 步（探索，只推理）：投票聚类的解码档能不能修好 12 个盘的召回。

调参集 `dirchk-c1-dettune`（20 个世界，6 个和 12 个盘，外观 DEFAULT 与 SHIFT_ALL），检测器与距离校准同 c1_det.py。
四档：半径 0.35 / 0.25 × 最少 patch 2 / 1（原解码是 0.35、2）。每档按 C1-a 五条判 12 个盘（第 5 条参照用原解码在
6 个盘上的值），另查 6 个盘不退化（召回、精度不低于原解码 − 0.02）。漏检按 t11c1b_diag.score 分成完全没检测、被并、位置偏。
选档规则见 BOARD「阶段 C1-a 结果」的修复做法。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/C1/c1a_decode.py --out reports/V9-DIRECTION-CHECK/C1/c1a-decode
"""
from __future__ import annotations

import argparse
import fcntl
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "T5"))

import numpy as np  # noqa: E402

import c1_det as C  # noqa: E402
import t5  # noqa: E402
import t11c1b  # noqa: E402
import t11c1b_diag as D  # noqa: E402
import t11c1c  # noqa: E402
import t11g as TG  # noqa: E402
import t11g3 as TG3  # noqa: E402

TUNE_NS = "dirchk-c1-dettune"
VARIANTS = ((0.35, 2), (0.35, 1), (0.25, 2), (0.25, 1))
ORIG = (0.35, 2)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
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

    g_runs = json.loads((C.T5 / TG3.G_DIR / "results.json").read_text())["runs"]
    data = {}
    for n in C.DISKS:
        fr, _, _, ag, ps, vs = TG.build_g(TUNE_NS, t5.N_EVAL, t5.EVAL_STRIDE, 3, list(C.KINDS), 8, n_disks=n)
        per_ep = len(range(3, t5.STEPS, t5.EVAL_STRIDE))
        pil = [t5.W4.generate_episode(TUNE_NS, i, n, steps=t5.STEPS).pillars for i in range(t5.N_EVAL)]
        data[n] = (fr, ag, ps, vs, [pil[k // per_ep] for k in range(len(ag))])
    outs = {}
    for seed in (0, 1, 2):
        ck = C.T5 / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"
        gck = C.T5 / TG3.G_DIR / "ckpt" / f"detg-s{seed}.safetensors"
        grow = next(r for r in g_runs if r["seed"] == seed)
        base = t11c1b.make_net(seed); base.load_weights(str(ck))
        gnet = TG.load_gnet(seed, ck, gck)
        for n in C.DISKS:
            fr = data[n][0]
            for kind in C.KINDS:
                outs[(seed, n, kind)] = (t11c1c.infer(base, fr[kind]), t11c1c.infer(gnet, fr[kind]), grow["calibration"]["G"])
    res = {}
    for cr, cm in VARIANTS:
        TG3.CLUSTER_R, TG3.CLUSTER_MIN = cr, cm
        runs = []
        for seed in (0, 1, 2):
            row = {"seed": seed, "eval": {}, "tails": {}, "fn5": {}}
            for n in C.DISKS:
                fr, ag, ps, vs, pil = data[n]
                row["eval"][str(n)], row["tails"][str(n)], row["fn5"][str(n)] = {}, {}, {}
                for kind in C.KINDS:
                    ob, og, cal = outs[(seed, n, kind)]
                    dets = [TG.apply_calib(TG3.raw_Gc(ob[k], og[k]), cal) for k in range(len(ob))]
                    row["eval"][str(n)][kind] = TG.evaluate(dets, ag, ps, vs)
                    row["tails"][str(n)][kind] = TG3.tails(dets, ag, ps, vs)
                    sc = D.score([[(tuple(d), m, 0.0) for d, m in ds] for ds in dets], ag, ps, vs, pil, classify=True)
                    row["fn5"][str(n)][kind] = sc["fn5"]
            runs.append(row)
        res[f"{cr}/{cm}"] = runs
    TG3.CLUSTER_R, TG3.CLUSTER_MIN = ORIG
    ref = res[f"{ORIG[0]}/{ORIG[1]}"]
    mean = lambda runs, n, kind, key, src="eval": float(np.mean([r[src][str(n)][kind][key] for r in runs]))  # noqa: E731
    summary = {}
    for name, runs in res.items():
        v = C.judge(runs)                                 # 第 5 条按本档自己的 6 个盘，下面改成原解码的参照
        v["c5_crowd"] = all(mean(runs, 12, k, "recall5") >= mean(ref, 6, k, "recall5") - 0.05
                            and mean(runs, 12, k, "precision") >= mean(ref, 6, k, "precision") - 0.05 for k in C.KINDS)
        v["no_regress6"] = all(mean(runs, 6, k, "recall5") >= mean(ref, 6, k, "recall5") - 0.02
                               and mean(runs, 6, k, "precision") >= mean(ref, 6, k, "precision") - 0.02 for k in C.KINDS)
        v["pass12"] = bool(v["c1_err5"] and v["c2_shift"] and v["c3_slope"] and v["c4_tails"] and v["c5_crowd"])
        v["eligible"] = v["pass12"] and v["no_regress6"]
        fn = {f"{n} {k}": {c: int(sum(r["fn5"][str(n)][k][c] for r in runs)) for c in ("none", "merged", "misloc")} for n in C.DISKS for k in C.KINDS}
        v["fn5_total"] = fn
        summary[name] = v
        log(f"[{name}] " + "；".join(f"{n} 盘 {k} 召回 {mean(runs, n, k, 'recall5'):.3f} 精度 {mean(runs, n, k, 'precision'):.3f} "
                                    f"p90 {mean(runs, n, k, 'p90_3', 'tails'):.3f} >0.2 {mean(runs, n, k, 'frac_gt0.2_3', 'tails'):.3f} "
                                    f"漏检 无 {fn[f'{n} {k}']['none']} 并 {fn[f'{n} {k}']['merged']} 偏 {fn[f'{n} {k}']['misloc']}"
                                    for n in C.DISKS for k in C.KINDS)
            + f" | 12 盘五条 {v['pass12']}（{v['c1_err5']},{v['c2_shift']},{v['c3_slope']},{v['c4_tails']},{v['c5_crowd']}），6 盘不退化 {v['no_regress6']}")
    ok = [k for k, v in summary.items() if v["eligible"]]
    pick = max(ok, key=lambda k: np.mean([mean(res[k], 12, kind, "recall5") for kind in C.KINDS])) if ok else None
    log(f"[选档] 满足的档：{ok or '无'}；选 {pick or '无，按做法续训检测器'}")
    (out / "results.json").write_text(json.dumps({"variants": res, "summary": summary, "pick": pick}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
