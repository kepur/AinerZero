"""阶段 C3 登记段（C3R）的冻结清单与核对。

代码清单与核对逻辑沿用阶段 B 的 `B-I2R/b_freeze.py`（A39 复核过，B-I2R2 沿用）：运行时导入的仓库内全部源文件取传递闭包，
逐个算 SHA-256，另核对预登记稿、MLX 版本和权重与结果文件。这里只换权重与结果文件的清单：
  - 每个种子：原连通块检测器 T11c-1b（回归网络、速度读出与柱子网络按它建，T11d-2 复现也用它）、续训的连通块网络 T11c-1b-c1、
    盘心回归 T11g-c1、速度读出 T11e-1b、柱子网络 A3（a3-pillar）与它的起点 T11g-b；
  - 上游结果：σ(r) 校准 t11c1c、T11e-1b、T11g-c1、T11c-1b-c1 与它的确认 t11c1b-c1-confirm、A3（a3b）、T11d-2；
  - 本目录的判定脚本 judge_c3.py 与运行脚本 run_c3r.sh。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/C3R/c3_freeze.py write --prereg reports/V9-DIRECTION-CHECK/C3R/PREREG.md \
        --out reports/V9-DIRECTION-CHECK/C3R/FREEZE.json --budget '{"cap_total_sec": 18000}' --reviews <复核卡>
    .venv/bin/python reports/V9-DIRECTION-CHECK/C3R/c3_freeze.py check --freeze reports/V9-DIRECTION-CHECK/C3R/FREEZE.json
    .venv/bin/python reports/V9-DIRECTION-CHECK/C3R/c3_freeze.py artifacts      # 只列清单并核对文件都在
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
MAIN = "full_gc_bc_at30_lk180_w15_c180_vpn"               # 去掉结构化柱子观测的那条臂；判定见 judge_c3.py
SEEDS = (0, 1, 2)
CKPT = ("t11c1b/ckpt/detb-s{s}", "t11c1b-c1/ckpt/detb-s{s}", "t11g-c1/ckpt/detg-s{s}", "t11e1b/ckpt/detv-s{s}",
        "a3-pillar/ckpt/detp-s{s}", "t11g-b/ckpt/detg-s{s}")
RESULTS = ("T5/t11c1c/results.json", "T5/t11e1b/results.json", "T5/t11g-c1/results.json", "T5/t11c1b-c1/results.json",
           "T5/t11c1b-c1-confirm/results.json", "T5/a3b/results.json", "T10/t11d2/results.json")
EXTRA = ("C3R/judge_c3.py", "C3R/run_c3r.sh")
code_manifest = B.code_manifest
check = B.check                                           # 逐项核对 FREEZE.json 里记下的预登记稿、代码、文件与 MLX 版本


def artifacts() -> dict:
    keys = [f"T5/{c.format(s=s)}.safetensors" for s in SEEDS for c in CKPT] + list(RESULTS) + list(EXTRA)
    miss = [k for k in keys if not (B.DC / k).is_file()]
    if miss:
        raise RuntimeError("清单里的文件不在：" + "、".join(miss))
    return {k: B._sha(B.DC / k) for k in keys}


def write(prereg: Path, out: Path, budget: dict, reviews: list) -> dict:
    import mlx.core as mx
    if "cap_total_sec" not in budget:
        raise RuntimeError("预算要写 cap_total_sec")
    if out.exists():
        raise RuntimeError(f"{out} 已存在，不覆盖")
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
    sub.add_parser("artifacts")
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
    if args.cmd == "artifacts":
        a = artifacts()
        for k, v in a.items():
            print(v[:12], k)
        print(len(a), "个文件")
        return 0
    bad = check(args.freeze.resolve())
    print("冻结一致" if not bad else "冻结不一致：" + "；".join(bad))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
