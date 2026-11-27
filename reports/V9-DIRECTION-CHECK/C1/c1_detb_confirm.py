"""阶段 C1-e 修复的确认（方向验证板，只推理，不算证据）：续训的连通块网络（T11c-1b-c1）在新留出集上逐种子判。

集合 `dirchk-c1-dettest2`（20 个世界，6 个与 12 个盘，两种外观），盘心回归网络两边都是 T11g-c1，解码 0.35 / 2，距离校准用
T11g-c1 记的。旧链（T11c-1b + T11g-c1）作参照。判据见 BOARD「阶段 C1-e 修复」，下面全都满足才算修好：
  1. C1-a 五条（c1_det.judge，第 5 条与 6 个盘不退化的参照用旧链在同一集合 6 个盘上的值）；
  2. 种子差收拢：每个种子 12 个盘的召回（两种外观平均）≥ 旧链种子 0、2 的均值 − 0.01，每帧多余检测 ≤ 旧链种子 0、2 的均值 + 0.02；
  3. 6 个盘逐种子不退化：每个种子的召回、精度（两种外观各自）≥ 旧链同一种子 − 0.02。
多余检测按 t11c1b_diag.score(classify=True) 计（n_det − 配上数）。结果写成 t11e2 --gcdir 能读的格式（runs 带 gdir、bdir、bnet_sha256）。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/C1/c1_detb_confirm.py --out reports/V9-DIRECTION-CHECK/T5/t11c1b-c1-confirm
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
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(T5))

import numpy as np  # noqa: E402

import c1_det as C  # noqa: E402
import t5  # noqa: E402
import t11c1b  # noqa: E402
import t11c1b_diag as D  # noqa: E402
import t11c1c  # noqa: E402
import t11g as TG  # noqa: E402
import t11g3 as TG3  # noqa: E402

TEST_NS = "dirchk-c1-dettest2"
G_DIR, OLD_B, NEW_B = "t11g-c1", "t11c1b", "t11c1b-c1"
R_TOL, F_TOL, N6_TOL = 0.01, 0.02, 0.02


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--bdir", default=NEW_B, help="新连通块网络的目录（T5 下）")
    ap.add_argument("--worlds", type=int, default=t5.N_EVAL)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    smoke = "smoke" in str(args.out)
    if not smoke and (args.bdir != NEW_B or args.worlds != t5.N_EVAL):
        raise RuntimeError(f"按板上写的跑：--bdir {NEW_B}，{t5.N_EVAL} 个世界")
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

    t0 = time.time()
    data = {}
    for n in C.DISKS:
        fr, _, _, ag, ps, vs = TG.build_g(TEST_NS, args.worlds, t5.EVAL_STRIDE, 3, list(C.KINDS), args.workers, n_disks=n)
        if ps.shape[1] != n or vs.shape[1] != n:
            raise RuntimeError(f"渲染出的盘数不是 {n}")
        per_ep = len(range(3, t5.STEPS, t5.EVAL_STRIDE))
        pil = [t5.W4.generate_episode(TEST_NS, i, n, steps=t5.STEPS).pillars for i in range(args.worlds)]
        data[n] = (fr, ag, ps, vs, [pil[k // per_ep] for k in range(len(ag))])
        log(f"[data] {TEST_NS} {n} 个盘：{len(ag)} 个样本；{time.time() - t0:.0f}s")
    g_res = json.loads((T5 / G_DIR / "results.json").read_text())
    if not g_res.get("verdict", {}).get("pass"):
        raise RuntimeError(f"{G_DIR} 没有判为成立")
    b_res = json.loads((T5 / args.bdir / "results.json").read_text())
    chains = {}
    for bdir in (OLD_B, args.bdir):
        rows = []
        for seed in (0, 1, 2):
            ck_old = T5 / OLD_B / "ckpt" / f"detb-s{seed}.safetensors"
            bck = T5 / bdir / "ckpt" / f"detb-s{seed}.safetensors"
            gck = T5 / G_DIR / "ckpt" / f"detg-s{seed}.safetensors"
            grow = next(r for r in g_res["runs"] if r["seed"] == seed)
            if hashlib.sha256(gck.read_bytes()).hexdigest() != grow["gnet_sha256"]:
                raise RuntimeError(f"{G_DIR} detg-s{seed} 与登记的哈希不一致")
            if grow["detector_sha256"] != hashlib.sha256(ck_old.read_bytes()).hexdigest():
                raise RuntimeError(f"{G_DIR} 的连通块检测器不是 {OLD_B} 的 detb-s{seed}")
            bsha = hashlib.sha256(bck.read_bytes()).hexdigest()
            if bdir != OLD_B:
                brow = next(r for r in b_res["runs"] if r["seed"] == seed)
                if brow["bnet_sha256"] != bsha or brow["from"]["sha256"] != grow["detector_sha256"]:
                    raise RuntimeError(f"{bdir} detb-s{seed} 与登记的哈希不一致，或起点不是 {OLD_B}")
            base = t11c1b.make_net(seed); base.load_weights(str(bck))
            gnet = TG.load_gnet(seed, ck_old, gck)              # 回归网络照 T11g-c1 原样建（起点结构用旧连通块，权重全换成 detg）
            cal_g = grow["calibration"]["G"]
            row = {"seed": seed, "gdir": G_DIR, "bdir": bdir, "bnet_sha256": bsha, "detector_sha256": grow["detector_sha256"],
                   "gnet_sha256": grow["gnet_sha256"], "decode": {"cluster_r": TG3.CLUSTER_R, "cluster_min": TG3.CLUSTER_MIN},
                   "eval": {}, "tails": {}, "extra": {}}
            for n in C.DISKS:
                fr, ag, ps, vs, pil = data[n]
                row["eval"][str(n)], row["tails"][str(n)], row["extra"][str(n)] = {}, {}, {}
                for kind in C.KINDS:
                    ob, og = t11c1c.infer(base, fr[kind]), t11c1c.infer(gnet, fr[kind])
                    dets = [TG.apply_calib(TG3.raw_Gc(ob[k], og[k]), cal_g) for k in range(len(ob))]
                    e, t = TG.evaluate(dets, ag, ps, vs), TG3.tails(dets, ag, ps, vs)
                    sc = D.score([[(tuple(d), m, 0.0) for d, m in ds] for ds in dets], ag, ps, vs, pil, classify=True)
                    nfp = sc["n_det"] - round(sc["precision"] * sc["n_det"])
                    row["eval"][str(n)][kind], row["tails"][str(n)][kind] = e, t
                    row["extra"][str(n)][kind] = {"fp_per_frame": nfp / len(dets), "fp": sc["fp"], "fn5": sc["fn5"]}
                    log(f"[{bdir} s{seed} {n:2d} 盘 {kind:9s}] 精度 {e['precision']:.3f} 召回(≤5m) {e['recall5']:.3f} "
                        f"误差中位(≤5m) {e['err5_median']:.3f} | 斜率 {e['range_slope']:.3f} | 3 米内 p90 {t['p90_3']:.3f}，"
                        f">0.2 占 {t['frac_gt0.2_3']:.3f} | 每帧多余 {nfp / len(dets):.3f}（同盘第二个 {sc['fp']['dup']}）")
            rows.append(row)
        chains[bdir] = rows
    new, old = chains[args.bdir], chains[OLD_B]
    v = C.judge(new, ref=old)
    m2 = lambda r, n, key, src="eval": float(np.mean([r[src][str(n)][k][key] for k in C.KINDS]))  # noqa: E731
    r_ref = (m2(old[0], 12, "recall5") + m2(old[2], 12, "recall5")) / 2
    f_ref = (m2(old[0], 12, "fp_per_frame", "extra") + m2(old[2], 12, "fp_per_frame", "extra")) / 2
    v["seed_recall12"] = {f"s{r['seed']}": m2(r, 12, "recall5") for r in new}
    v["seed_extra12"] = {f"s{r['seed']}": m2(r, 12, "fp_per_frame", "extra") for r in new}
    v["old_seed_recall12"] = {f"s{r['seed']}": m2(r, 12, "recall5") for r in old}
    v["old_seed_extra12"] = {f"s{r['seed']}": m2(r, 12, "fp_per_frame", "extra") for r in old}
    v["ref_recall12"], v["ref_extra12"] = r_ref, f_ref
    v["c6_seed_spread"] = bool(all(x >= r_ref - R_TOL for x in v["seed_recall12"].values())
                               and all(x <= f_ref + F_TOL for x in v["seed_extra12"].values()))
    v["c7_no_regress6_seed"] = bool(all(n_["eval"]["6"][k][key] >= o_["eval"]["6"][k][key] - N6_TOL
                                        for n_, o_ in zip(new, old) for k in C.KINDS for key in ("recall5", "precision")))
    v["pass"] = bool(v["pass"] and v["c6_seed_spread"] and v["c7_no_regress6_seed"])
    log(f"[判定] 五条 {v['c1_err5']},{v['c2_shift']},{v['c3_slope']},{v['c4_tails']},{v['c5_crowd']}，6 盘均值不退化 {v['no_regress6']}；"
        f"种子差收拢 {v['c6_seed_spread']}（12 盘召回 " + " / ".join(f"{x:.3f}" for x in v["seed_recall12"].values())
        + f"，门 ≥ {r_ref - R_TOL:.3f}；每帧多余 " + " / ".join(f"{x:.3f}" for x in v["seed_extra12"].values())
        + f"，门 ≤ {f_ref + F_TOL:.3f}）；6 盘逐种子不退化 {v['c7_no_regress6_seed']} → {'修好了' if v['pass'] else '没修好'}")
    (out / "results.json").write_text(json.dumps({"runs": new, "ref_runs": old, "verdict": v, "ns": TEST_NS,
                                                  "args": vars(args) | {"out": str(args.out)}}, ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
