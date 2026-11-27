"""阶段 C1-e 诊断（方向验证板，诊断，只推理，不算通过）：种子 1 的视觉检测链差在哪一段、哪一类。

见 reports/V9-DIRECTION-CHECK/BOARD.md「阶段 C1-e 诊断」。检测链两段：
  连通块网络（T11c-1b，`T5/t11c1b/ckpt/detb-s{种子}`，只在 6 个盘上训过）定块；
  盘心回归网络（T11g-c1，`T5/t11g-c1/ckpt/detg-s{种子}`，在 6 + 12 个盘上续训）在块内投票，聚类 0.35 / 2，再按它自己的距离校准。
两段按种子交换，9 种组合 (连通块种子 b, 回归种子 g) 都在调参集 `dirchk-c1-dettune`（20 个世界，6 个与 12 个盘，
外观 DEFAULT 与 SHIFT_ALL；取样同 c1a_decode）上打分。口径同 t11c1b_diag.score(classify=True)：
  召回（5 米内）、精度、漏检三类（none 完全没检测 / merged 被并进别的盘的检测 / misloc 位置偏）、
  多余检测六类（dup 同一个盘的第二个检测、ineligible、misloc、range、pillar、halluc），另报 t11g3.tails。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/C1/c1g_diag.py --out reports/V9-DIRECTION-CHECK/C1/c1g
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
G_DIR = "t11g-c1"
SEEDS = (0, 1, 2)
FN = ("none", "merged", "misloc")
FP = ("dup", "ineligible", "misloc", "range", "pillar", "halluc")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--worlds", type=int, default=t5.N_EVAL, help="冒烟用；默认同 c1a_decode")
    args = ap.parse_args()
    if (TG3.CLUSTER_R, TG3.CLUSTER_MIN) != (0.35, 2):
        raise RuntimeError("解码要是 0.35 / 2")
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

    g_runs = json.loads((C.T5 / G_DIR / "results.json").read_text())["runs"]
    cal = {r["seed"]: r["calibration"]["G"] for r in g_runs}
    data = {}
    for n in C.DISKS:
        fr, _, _, ag, ps, vs = TG.build_g(TUNE_NS, args.worlds, t5.EVAL_STRIDE, 3, list(C.KINDS), 8, n_disks=n)
        per_ep = len(range(3, t5.STEPS, t5.EVAL_STRIDE))
        pil = [t5.W4.generate_episode(TUNE_NS, i, n, steps=t5.STEPS).pillars for i in range(args.worlds)]
        data[n] = (fr, ag, ps, vs, [pil[k // per_ep] for k in range(len(ag))])
    ob, og = {}, {}
    for s in SEEDS:
        ck = C.T5 / "t11c1b" / "ckpt" / f"detb-s{s}.safetensors"
        base = t11c1b.make_net(s); base.load_weights(str(ck))
        gnet = TG.load_gnet(s, ck, C.T5 / G_DIR / "ckpt" / f"detg-s{s}.safetensors")
        for n in C.DISKS:
            for kind in C.KINDS:
                ob[(s, n, kind)] = t11c1c.infer(base, data[n][0][kind])
                og[(s, n, kind)] = t11c1c.infer(gnet, data[n][0][kind])
    res = {}
    for b in SEEDS:
        for g in SEEDS:
            row = {}
            for n in C.DISKS:
                fr, ag, ps, vs, pil = data[n]
                for kind in C.KINDS:
                    o1, o2 = ob[(b, n, kind)], og[(g, n, kind)]
                    dets = [TG.apply_calib(TG3.raw_Gc(o1[k], o2[k]), cal[g]) for k in range(len(o1))]
                    sc = D.score([[(tuple(d), m, 0.0) for d, m in ds] for ds in dets], ag, ps, vs, pil, classify=True)
                    tl = TG3.tails(dets, ag, ps, vs)
                    nfp = sc["n_det"] - round(sc["precision"] * sc["n_det"])
                    row[f"{n} {kind}"] = {"recall5": sc["recall5"], "precision": sc["precision"], "n_true5": sc["n_true5"],
                                          "n_det": sc["n_det"], "n_fp": nfp, "n_frames": len(dets), "fn5": sc["fn5"], "fp": sc["fp"],
                                          "p90_3": tl["p90_3"], "frac_gt0.2_3": tl["frac_gt0.2_3"]}
            res[f"{b}{g}"] = row
            log(f"[连通块 s{b} 回归 s{g}] " + "；".join(
                f"{key} 召回 {e['recall5']:.3f} 精度 {e['precision']:.3f} 漏 " + "/".join(str(e["fn5"][c]) for c in FN)
                + " 多 " + "/".join(str(e["fp"][c]) for c in FP) + f" p90 {e['p90_3']:.3f}"
                for key, e in row.items()))
    (out / "results.json").write_text(json.dumps({"combos": res, "ns": TUNE_NS, "worlds": args.worlds, "g_dir": G_DIR,
                                                  "fn_kinds": FN, "fp_kinds": FP}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
