"""T11d 事后诊断（方向验证板，探索，不算证据）：合跑多撞是不是因为安全余量被几层误差吃掉。

T11d 的规划器要求预测间隔 ≥ SAFE = 0.7，撞上判定 0.6，余量只有 0.1；位姿误差均值 0.08、最大 0.16。
这里在同一批回合、同一模型、同一随机数流上，只把 SAFE 加大，看哪些臂受益：
  struct90m、vism、full、full_prior 各跑 SAFE = 0.85，full 再跑 SAFE = 1.0。
SAFE = 0.7 的结果就是 T11d 本身（T10/t11d/results.json）。诊断在 T11d 的评测回合上做，挑出来的修复要到新回合上再验。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/t11d_diag.py --out reports/V9-DIRECTION-CHECK/T10/t11d-diag
"""
from __future__ import annotations

import argparse
import fcntl
import json
from pathlib import Path
import sys
import time

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "T5"))

import t10  # noqa: E402
from t10 import G, L, Mo, W  # noqa: E402
import t5  # noqa: E402
import t11b2  # noqa: E402
import t11c1b  # noqa: E402
import t11c1c  # noqa: E402
import t11c2b  # noqa: E402
import t11d  # noqa: E402

RUNS = (("struct90m", 0.85), ("vism", 0.85), ("full", 0.85), ("full_prior", 0.85), ("full", 1.0))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--episodes", type=int, default=100)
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
    episodes = [t10.setup_episode(i) for i in range(args.episodes)]
    train_eps = [W.generate_episode("dirchk-t10-train", i, 6) for i in range(400)]
    fr, _, ag, ps, vs = t11c1b.build(t11c1c.CAL_NS, t5.N_EVAL, t5.EVAL_STRIDE, 3, list(t11c1c.CAL_KINDS), 8)
    cal_runs = json.loads((HERE.parent / "T5" / "t11c1c" / "results.json").read_text())["runs"]
    rows = []
    for seed in (int(x) for x in args.seeds.split(",")):
        L.ROLLOUT_WEIGHTS = (10.0, 1.0, 1.0)      # 与 t11d.main 相同的建模顺序，模型逐位相同
        sim_net, _ = L.train("L-int", L.make_pool(train_eps[:40], 20000, np.random.default_rng(seed), W.physics),
                             steps=1500, batch=64, seed=seed)
        m_sim = G.gated_model(sim_net, "geo")
        p_sm, _ = t11b2.pool_from(train_eps, Mo.bounce, np.random.default_rng([seed, 8]), 20000)
        sm_net, _ = L.train("L-int", p_sm, steps=1500, batch=64, seed=seed)
        p_it, _ = t11b2.pool_from(train_eps, G.gated_model(sm_net, "geo"), np.random.default_rng([seed, 9]), 20000)
        it_net, _ = L.train("L-int", p_it, steps=1500, batch=64, seed=seed)
        m_self = G.gated_model(it_net, "geo")
        det = t11c1b.make_net(seed)
        det.load_weights(str(HERE.parent / "T5" / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"))
        cal = next(r["calibration"] for r in cal_runs if r["seed"] == seed)
        calib = (np.array(cal["centers"]), np.array(cal["offsets"]))
        sc, ss, _ = t11c2b.fit_sigma(det, calib, (fr, ag, ps, vs))
        row = {"seed": seed}
        for arm, safe in RUNS:
            t10.SAFE = safe
            ta = time.time()
            try:
                if arm in ("struct90m", "vism"):
                    res = [t11c2b.run_episode(arm, ep, s, g, m_sim, det, np.random.default_rng([seed, i, 12]), calib, (sc, ss))
                           for i, (ep, s, g) in enumerate(episodes)]
                    v = t11c2b.summarize(res, time.time() - ta)
                else:
                    model = m_self if arm == "full" else Mo.bounce
                    res = [t11d.run_full(arm, ep, s, g, model, det, np.random.default_rng([seed, i, 13]), calib, (sc, ss))
                           for i, (ep, s, g) in enumerate(episodes)]
                    v = t11d.summarize_full(res, time.time() - ta)
            finally:
                t10.SAFE = safe0
            row[f"{arm}@{safe}"] = v
            log(f"[s{seed} {arm} SAFE={safe}] 成功 {v['success']:.2f} 撞上 {v['collision']:.2f} 超时 {v['timeout']:.2f} ({v['sec']}s)")
        rows.append(row)
        (out / "diag.json").write_text(json.dumps({"runs": rows, "args": {k: str(v) for k, v in vars(args).items()}},
                                                  ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
