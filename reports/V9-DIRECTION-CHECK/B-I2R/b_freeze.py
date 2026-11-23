"""放大计划阶段 B（集成 I2 登记确认段）的冻结清单与核对。

清单 = 运行时真正导入的、仓库内的全部源文件（src/ 与 reports/V9-DIRECTION-CHECK/ 下），取传递闭包：
在一个新进程里导入 t11e2 和它在函数里才导入的模块，再收集 sys.modules 里落在这两处的文件，逐个算 SHA-256。
另加权重、校准与 σ 表所在的结果文件、预登记稿。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/B-I2R/b_freeze.py write --prereg reports/V9-DIRECTION-CHECK/B-I2R/PREREG.md \
        --main full_gc_vp --out reports/V9-DIRECTION-CHECK/B-I2R/FREEZE.json
    .venv/bin/python reports/V9-DIRECTION-CHECK/B-I2R/b_freeze.py check --freeze reports/V9-DIRECTION-CHECK/B-I2R/FREEZE.json
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[3]
DC = ROOT / "reports" / "V9-DIRECTION-CHECK"
LAZY = ("ainerzero.v9.experiments.s5.student",)           # 只在函数里导入的模块
SEEDS = (0, 1, 2)


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def code_manifest() -> dict:
    for d in (DC / "T10", DC / "T5"):
        if str(d) not in sys.path:
            sys.path.insert(0, str(d))
    importlib.import_module("t11e2")
    for m in LAZY:
        importlib.import_module(m)
    files = set()
    for mod in list(sys.modules.values()):
        f = getattr(mod, "__file__", None)
        if not f:
            continue
        p = Path(f).resolve()
        if p.suffix == ".py" and (str(p).startswith(str(ROOT / "src")) or str(p).startswith(str(DC))):
            files.add(p)
    rows = {str(p.relative_to(ROOT)): _sha(p) for p in sorted(files)}
    combined = hashlib.sha256("".join(f"{k}:{v}\n" for k, v in rows.items()).encode()).hexdigest()
    return {"files": rows, "combined_sha256": combined}


def artifacts(main_arm: str) -> dict:
    out = {}
    for s in SEEDS:
        out[f"T5/t11c1b/ckpt/detb-s{s}.safetensors"] = None
        out[f"T5/t11g-b/ckpt/detg-s{s}.safetensors"] = None
        out[f"T5/t11e1b/ckpt/detv-s{s}.safetensors"] = None      # 速度读出（t11e2 --vdir 默认 t11e1b），A39 指出漏列
        if "_vp" in main_arm:
            out[f"T5/a3-pillar/ckpt/detp-s{s}.safetensors"] = None
    for j in ("T5/t11c1c/results.json", "T5/t11g-b/results.json", "T5/t11g3/results.json", "T5/t11e1b/results.json",
              "T10/t11d2/results.json"):
        out[j] = None
    if "_vp" in main_arm:
        out["T5/a3-pillar/results.json"] = None
    return {k: _sha(DC / k) for k in out}


def write(prereg: Path, main_arm: str, out: Path, budget: dict, reviews: list) -> dict:
    import mlx.core as mx
    f = {"frozen_at": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime()), "main_arm": main_arm,
         "prereg_path": str(prereg.relative_to(ROOT)), "prereg_sha256": _sha(prereg),
         "code": code_manifest(), "artifacts": artifacts(main_arm), "mlx": mx.__version__, "budget": budget, "reviews": reviews}
    out.write_text(json.dumps(f, ensure_ascii=False, indent=1))
    return f


def check(freeze: Path) -> list:
    """返回不一致项的列表；空表示一致。"""
    import mlx.core as mx
    f = json.loads(freeze.read_text())
    bad = []
    if _sha(ROOT / f["prereg_path"]) != f["prereg_sha256"]:
        bad.append("预登记稿")
    cm = code_manifest()
    if cm["combined_sha256"] != f["code"]["combined_sha256"]:
        a, b = set(cm["files"].items()), set(f["code"]["files"].items())
        bad.append("代码：" + "，".join(sorted({k for k, _ in a ^ b})))
    for k, v in f["artifacts"].items():
        if _sha(DC / k) != v:
            bad.append(k)
    if mx.__version__ != f["mlx"]:
        bad.append(f"mlx {mx.__version__} 对 {f['mlx']}")
    return bad


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("write")
    w.add_argument("--prereg", type=Path, required=True)
    w.add_argument("--main", required=True)
    w.add_argument("--out", type=Path, required=True)
    w.add_argument("--budget", default="{}")
    w.add_argument("--reviews", default="")
    c = sub.add_parser("check")
    c.add_argument("--freeze", type=Path, required=True)
    m = sub.add_parser("manifest")
    args = ap.parse_args()
    if args.cmd == "write":
        f = write(args.prereg.resolve(), args.main, args.out, json.loads(args.budget), [r for r in args.reviews.split(",") if r])
        print("已写冻结记录", args.out, f["code"]["combined_sha256"][:12], len(f["code"]["files"]), "个源文件")
        return 0
    if args.cmd == "manifest":
        cm = code_manifest()
        print(cm["combined_sha256"], len(cm["files"]))
        return 0
    bad = check(args.freeze)
    print("冻结一致" if not bad else "冻结不一致：" + "；".join(bad))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
