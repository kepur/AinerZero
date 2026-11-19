"""T1a（方向验证板，探索，不算证据）：学到的潜空间代价失败，是「学不会」还是「新地图没记忆」。

对每个世界（m1、m2）和种子（0、1、2）：
- 用 V9-mini 快档训练一个世界模型（编码器 + 预测器 + QRL 式准度量代价头），与 run.py 的快档相同；
- 在「训练用过的地图」和「留出的新地图」上各测三项：
  1. 代价与真实最少动作数的秩相关（潜空间欧氏距离 / 学到的准度量），evaluate.cost_diagnostics；
  2. 一步与 5 步预测误差比，evaluate.prediction_metrics；
  3. 短目标（4–10 步）与长目标（≥20 步）的到达率：latent_euclid、latent_learned，参照 random、oracle。
- 判据写在 reports/V9-DIRECTION-CHECK/BOARD.md 的 T1a（运行前定好）。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T1/t1a.py --out reports/V9-DIRECTION-CHECK/T1/t1a
运行期间持有共享锁 artifacts/locks/m0-worker.lock（非阻塞，锁忙退出 75）。
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import sys
import time

import mlx.core as mx
import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from ainerzero.v9.mini import data as D  # noqa: E402
from ainerzero.v9.mini import evaluate as E  # noqa: E402
from ainerzero.v9.mini import world as W  # noqa: E402
from ainerzero.v9.mini.run import PRESETS, WORLDS  # noqa: E402
from ainerzero.v9.mini.train import TrainConfig, train  # noqa: E402

LOCK = ROOT / "artifacts" / "locks" / "m0-worker.lock"
ARMS = ("random", "latent_euclid", "latent_learned", "oracle")


def code_sha() -> str:
    h = hashlib.sha256()
    for p in sorted((ROOT / "src/ainerzero/v9/mini").glob("*.py")) + [Path(__file__)]:
        h.update(p.name.encode())
        h.update(p.read_bytes())
    return h.hexdigest()


def one(world: str, seed: int, log) -> dict:
    preset = PRESETS["quick"]
    cfg = W.Config(**WORLDS[world])
    train_seed0 = D.TRAIN_SEED0 + 1000 * seed
    t0 = time.time()
    ds = D.generate(preset["layouts"], preset["tpl"], preset["horizon"], cfg, seed0=train_seed0)
    model, tinfo = train(ds, preset["tpl"], TrainConfig(steps=preset["steps"], seed=seed), log=lambda *_: None)
    out = {"world": world, "seed": seed, "train_sec": tinfo["train_sec"], "params": tinfo["params"]}
    for split, s0 in (("train_maps", train_seed0), ("heldout_maps", D.EVAL_SEED0)):
        diag = E.cost_diagnostics(model, cfg, preset["diag_layouts"], eval_seed0=s0)
        pred = E.prediction_metrics(model, cfg, preset["diag_layouts"], eval_seed0=s0)
        tasks = E.make_tasks(cfg, preset["eval_layouts"], preset["prefix"], preset["n_short"], preset["n_long"],
                             eval_seed0=s0)
        ev = E.evaluate_tasks(model, cfg, tasks, fms={}, arms=ARMS, seed=seed, log=lambda *_: None)
        succ = {k: {"n": v["n"], "success": v["success"]} for k, v in ev["summary"].items()
                if k.split("/")[1] in ("short", "long")}
        out[split] = {"cost": diag, "prediction": pred, "success": succ}
        log(f"[{world} s{seed} {split}] rho_learned={diag['rho_learned_all']:.3f} rho_euclid={diag['rho_euclid_all']:.3f} "
            f"one_step={pred['one_step_ratio']:.3f} "
            + " ".join(f"{k}={v['success']:.3f}(n={v['n']})" for k, v in sorted(succ.items())))
    out["wall_sec"] = round(time.time() - t0, 1)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--worlds", default="m1,m2")
    ap.add_argument("--seeds", default="0,1,2")
    args = ap.parse_args()
    fh = open(LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("m0-worker.lock 忙，退出", flush=True)
        return 75
    out = args.out if args.out.is_absolute() else ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    logf = open(out / "log.txt", "w")

    def log(msg: str) -> None:
        print(msg, flush=True)
        logf.write(msg + "\n")
        logf.flush()

    meta = {"code_sha256": code_sha(), "mlx": mx.__version__, "status": "exploratory, not evidence",
            "preset": "quick", "arms": ARMS}
    log(f"[meta] {meta}")
    rows = []
    for world in args.worlds.split(","):
        for seed in (int(s) for s in args.seeds.split(",")):
            rows.append(one(world, seed, log))
            (out / "results.json").write_text(json.dumps({"meta": meta, "runs": rows}, ensure_ascii=False, indent=1))
    log("[done]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
