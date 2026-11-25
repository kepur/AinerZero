"""放大计划阶段 B 重做（B-I2R2）的冻结清单与核对。

代码清单、核对逻辑沿用阶段 B 的 `B-I2R/b_freeze.py`（A39 复核过）：运行时导入的仓库内全部源文件取传递闭包，逐个算 SHA-256，
另核对预登记稿、MLX 版本和权重与结果文件。这里只改两处：
  1. 权重与结果文件在阶段 B 的清单上加本目录的判定脚本 `judge_b2.py` 与运行脚本 `run_b2.sh`（阶段 B 没有冻结判定脚本）；
  2. 主臂固定为预登记的 full_gc_bc_at30_lk180_w15。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/B-I2R2/b2_freeze.py write --prereg reports/V9-DIRECTION-CHECK/B-I2R2/PREREG.md \
        --out reports/V9-DIRECTION-CHECK/B-I2R2/FREEZE.json --budget '{"cap_total_sec": 18000}' --reviews ainerzero.V9.A43
    .venv/bin/python reports/V9-DIRECTION-CHECK/B-I2R2/b2_freeze.py check --freeze reports/V9-DIRECTION-CHECK/B-I2R2/FREEZE.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "B-I2R"))
import b_freeze as B  # noqa: E402

ROOT = B.ROOT
MAIN = "full_gc_bc_at30_lk180_w15"
EXTRA = ("B-I2R2/judge_b2.py", "B-I2R2/run_b2.sh")
code_manifest = B.code_manifest
check = B.check                                           # 逐项核对 FREEZE.json 里记下的预登记稿、代码、文件与 MLX 版本


def artifacts() -> dict:
    out = B.artifacts(MAIN)
    out.update({k: B._sha(B.DC / k) for k in EXTRA})
    return out


def write(prereg: Path, out: Path, budget: dict, reviews: list) -> dict:
    import mlx.core as mx
    if "cap_total_sec" not in budget:
        raise RuntimeError("预算要写 cap_total_sec")
    f = {"frozen_at": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime()), "main_arm": MAIN,
         "prereg_path": str(prereg.relative_to(ROOT)), "prereg_sha256": B._sha(prereg),
         "code": code_manifest(), "artifacts": artifacts(), "mlx": mx.__version__, "budget": budget, "reviews": reviews}
    out.write_text(json.dumps(f, ensure_ascii=False, indent=1))
    return f


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("write")
    w.add_argument("--prereg", type=Path, required=True)
    w.add_argument("--out", type=Path, required=True)
    w.add_argument("--budget", required=True)
    w.add_argument("--reviews", default="")
    c = sub.add_parser("check")
    c.add_argument("--freeze", type=Path, required=True)
    sub.add_parser("manifest")
    args = ap.parse_args()
    if args.cmd == "write":
        f = write(args.prereg.resolve(), args.out, json.loads(args.budget), [r for r in args.reviews.split(",") if r])
        print("已写冻结记录", args.out, f["code"]["combined_sha256"][:12], len(f["code"]["files"]), "个源文件",
              len(f["artifacts"]), "个文件")
        return 0
    if args.cmd == "manifest":
        cm = code_manifest()
        print(cm["combined_sha256"], len(cm["files"]))
        return 0
    bad = check(args.freeze.resolve())
    print("冻结一致" if not bad else "冻结不一致：" + "；".join(bad))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
