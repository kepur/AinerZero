"""放大计划 A3-b（方向验证板，探索，不算证据）：柱子检测换解码后，在新留出集上确认。只推理。

柱子网络用 A3 的权重（T5/a3-pillar/ckpt），不重训。解码改成：存在阈值 0.7、聚类半径 1.0、簇 ≥ 3 个 patch、
全都太小时整块丢掉（在校准集上从 16 组里挑的，见 T5/a3-decode-grid/）。σ_p(r) 用新解码在校准集上重拟合。
在从没用过的新留出集 `dirchk-a3-heldout2` 上，按 A3 的离线判据判定。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/a3b_confirm.py --out reports/V9-DIRECTION-CHECK/T5/a3b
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
sys.path.insert(0, str(HERE))

import numpy as np  # noqa: E402

import t5  # noqa: E402
import t11c1c  # noqa: E402
import a3_pillar as A3  # noqa: E402

TEST2_NS = "dirchk-a3-heldout2"
DECODE = {"thr": 0.7, "cluster_r": 1.0, "cluster_min": 3, "fallback": "drop"}
P_DIR = "a3-pillar"


def apply_decode(d):
    A3.PIL_THR, A3.PCL_R, A3.PCL_MIN, A3.FALLBACK = d["thr"], d["cluster_r"], d["cluster_min"], d["fallback"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--n", type=int, default=t5.N_EVAL)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--test-ns", default=TEST2_NS, help="冒烟必须换成别的命名空间，留出集只给正式运行")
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

    apply_decode(DECODE)
    t0 = time.time()
    cal = A3.build_p(t11c1c.CAL_NS, args.n, t5.EVAL_STRIDE, 3, list(t11c1c.CAL_KINDS), args.workers)
    test = A3.build_p(args.test_ns, args.n, t5.EVAL_STRIDE, 3, ["DEFAULT", "SHIFT_ALL"], args.workers)
    log(f"[data] {t11c1c.CAL_NS} {len(cal[4])} 个、{args.test_ns} {len(test[4])} 个样本{'（新留出集）' if args.test_ns == TEST2_NS else ''}；{time.time() - t0:.0f}s")
    p_runs = json.loads((HERE / P_DIR / "results.json").read_text())["runs"]
    runs = []
    f3 = lambda x: "—" if x is None else f"{x:.3f}"  # noqa: E731
    for seed in (int(s) for s in args.seeds.split(",")):
        prow = next(r for r in p_runs if r["seed"] == seed)
        pck = HERE / P_DIR / "ckpt" / f"detp-s{seed}.safetensors"
        if hashlib.sha256(pck.read_bytes()).hexdigest() != prow["pnet_sha256"]:
            raise RuntimeError(f"detp-s{seed} 与 {P_DIR} 登记的哈希不一致")
        net = A3.load_pilnet(seed, HERE / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors",
                             HERE / prow["gdir"] / "ckpt" / f"detg-s{seed}.safetensors", pck)
        fr, ag, pil, pvis = cal[0], cal[4], cal[7], cal[8]
        oc = np.concatenate([t11c1c.infer(net, fr[k]) for k in t11c1c.CAL_KINDS])
        ag2, pil2, pv2 = (np.concatenate([a] * len(t11c1c.CAL_KINDS)) for a in (ag, pil, pvis))
        row = {"seed": seed, "ckpt_dir": P_DIR, "pnet_sha256": prow["pnet_sha256"], "gdir": prow["gdir"], "gnet_sha256": prow["gnet_sha256"],
               "detector_sha256": prow["detector_sha256"], "decode": DECODE, "sigma_p": A3.fit_sigma_p(oc, ag2, pil2, pv2), "eval": {}}
        log(f"[s{seed}] σ_p(r)：{row['sigma_p']['n_pairs']} 对；" + "，".join(
            f"{a:.1f} 米 {b:.3f}" for a, b in zip(row["sigma_p"]["centers"], row["sigma_p"]["sigma"])))
        fr, ag, pil, pvis = test[0], test[4], test[7], test[8]
        for kind in ("DEFAULT", "SHIFT_ALL"):
            e = A3.evaluate_p(t11c1c.infer(net, fr[kind]), ag, pil, pvis)
            row["eval"][kind] = e
            log(f"[s{seed} {kind}] 柱子 精度 {e['precision']:.3f} 召回(≤5m) {e['recall5']:.3f}（{e['n_true5']}）| 柱心误差 中位 "
                f"{f3(e['center_median5'])} p90 {f3(e['center_p90_5'])} | 半径误差中位 {f3(e['radius_median5'])}")
        runs.append(row)
    v = A3.judge(runs)
    for kind in ("DEFAULT", "SHIFT_ALL"):
        x = v[kind]
        log(f"[判定 {kind}] 召回 {x['recall5']:.3f}、精度 {x['precision']:.3f}、柱心误差 {x['center_median5']:.3f} / p90 {x['center_p90_5']:.3f}、"
            f"半径误差 {x['radius_median5']:.3f} → {'过' if x['pass'] else '不过'}")
    log(f"[判定] {'成立' if v['pass'] else '不成立'}")
    (out / "results.json").write_text(json.dumps({"runs": runs, "verdict": v, "args": vars(args) | {"out": str(args.out)}}, ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
