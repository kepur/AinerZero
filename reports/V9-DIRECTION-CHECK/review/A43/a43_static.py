"""记号、复现日志比较、冻结文件集。不调用 setup_episode / generate_episode，不跑 t11e2 主程序。"""
from __future__ import annotations

import hashlib
import importlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
PY = ROOT / ".venv" / "bin" / "python"
T10 = ROOT / "reports/V9-DIRECTION-CHECK/T10"
B2 = ROOT / "reports/V9-DIRECTION-CHECK/B-I2R2"
sys.path.insert(0, str(T10))
import t11e2 as X  # noqa: E402

ARMS = {
    "oracle": "oracle",
    "struct90m": "struct",
    "struct90m_lk180_w15": "struct",
    "full": "full",
    "full_gc": "full",
    "full_bc_at30_lk180_w15": "full",
    "full_gc_bc_at30_lk180_w15": "full",
    "full_gc_bc_at30_lk180_w15_shift": "full",
    "full_gc_bc_at30_lk180_w15_prior": "full",
}
PRIV = ("_tp", "_ms", "_km", "_r7", "_pl", "_nn", "_eq", "_bk", "_mp", "_gp", "_tt",
        "_rs", "_pm", "_v", "_vp", "_kf", "_s90", "_sig")


def flags(arm: str) -> dict:
    return {
        "diag_base": X.diag_base(arm),
        "gmode": "_g" in arm,
        "gcl": "_gc" in arm,
        "bc": "_bc" in arm,
        "at": bool(__import__("re").search(r"_at(\d+)", arm)),
        "lk": bool(__import__("re").search(r"_lk(\d+)", arm)),
        "w": bool(__import__("re").search(r"_w(\d+)", arm)),
        "shift": arm.endswith("_shift"),
        "prior": arm.endswith("_prior"),
        "vel": "_v" in arm.replace("_vp", ""),
        "priv": [t for t in PRIV if t in arm.replace("_vp", "") or (t == "_vp" and "_vp" in arm)],
    }


def repro(outcomes, refo, idx):
    """与 t11e2 主程序里按回合号比较的条件相同：越界就跳过，不报错。"""
    if max(idx, default=-1) < len(refo):
        return outcomes == [refo[i] for i in idx]
    return None


def file_set(label: str) -> tuple[str, list[str]]:
    """mlx 之后调用 b2_freeze.code_manifest。label 只打印。"""
    import mlx.core  # noqa: F401
    sys.path.insert(0, str(B2))
    import b2_freeze
    cm = b2_freeze.code_manifest()
    files = sorted(cm["files"])
    print(label, cm["combined_sha256"], len(files))
    return cm["combined_sha256"], files


def main() -> int:
    print("== tokens ==")
    bad = []
    for arm in X.B2_ARMS:
        f = flags(arm)
        print(arm, json.dumps(f, ensure_ascii=False))
        if f["priv"]:
            bad.append(f"priv {arm} {f['priv']}")
    d = "full_bc_at30_lk180_w15"
    m = "full_gc_bc_at30_lk180_w15"
    if flags(d)["gmode"] or flags(d)["gcl"]:
        bad.append("D has _g")
    if not flags(m)["gcl"] or not flags(m)["bc"]:
        bad.append("M missing _gc or _bc")
    if flags(d)["diag_base"] != "full" or flags(m)["diag_base"] != "full_gc":
        bad.append(f"diag_base {flags(d)['diag_base']} {flags(m)['diag_base']}")

    print("== repro index ==")
    refo = [f"e{i}" for i in range(100)]
    cases = {
        "n20": repro([f"e{i}" for i in range(20)], refo, list(range(20))),
        "n20-mismatch": repro(["no"] + [f"e{i}" for i in range(1, 20)], refo, list(range(20))),
        "n100": repro(refo, refo, list(range(100))),
        "n101-skip": repro([f"e{i}" for i in range(101)], refo, list(range(101))),
        "subset": repro(["e0", "e5", "e99"], refo, [0, 5, 99]),
        "subset-past-skip": repro(["e0", "e100"], refo, [0, 100]),
    }
    print(cases)
    expect = {"n20": True, "n20-mismatch": False, "n100": True, "n101-skip": None, "subset": True, "subset-past-skip": None}
    if cases != expect:
        bad.append(f"repro {cases}")

    print("== smoke look/bd ==")
    smoke = json.loads((B2 / "smoke/results.json").read_text())
    run = smoke["runs"][0]
    for arm in X.B2_ARMS:
        if arm not in run:
            print(arm, "ABSENT")
            continue
        v = run[arm]
        bd = v.get("bd", {})
        print(f"{arm} look={v.get('look_frac')} lag={v.get('lag_frac')} bd_n={bd.get('n_test') if isinstance(bd, dict) else None}")

    print("== manifest twice ==")
    hashes = []
    for i in (1, 2):
        p = subprocess.run([str(PY), str(B2 / "b2_freeze.py"), "manifest"], cwd=ROOT, capture_output=True, text=True)
        print(f"manifest{i}", p.stdout.strip(), "rc", p.returncode)
        hashes.append(p.stdout.split()[0])
    if hashes[0] != hashes[1]:
        bad.append("manifest sha differs")

    print("== file set with mlx (import b2_freeze, same as write/check) ==")
    # 本进程已经会 import。另开两个进程：一个先 import t11e2 再 code_manifest，一个只走 b2_freeze。
    code = r'''
import json, sys
from pathlib import Path
root = Path(%r)
sys.path[:0] = [str(root / "reports/V9-DIRECTION-CHECK/T10"), str(root / "reports/V9-DIRECTION-CHECK/B-I2R2")]
mode = sys.argv[1]
import mlx.core
if mode == "t11e2":
    import t11e2
import b2_freeze
cm = b2_freeze.code_manifest()
art = b2_freeze.artifacts()
print(json.dumps({"sha": cm["combined_sha256"], "n": len(cm["files"]), "files": sorted(cm["files"]),
                  "artifacts": sorted(art), "has_judge": "B-I2R2/judge_b2.py" in art, "has_run": "B-I2R2/run_b2.sh" in art}))
''' % str(ROOT)
    sets = {}
    for mode in ("freeze", "t11e2"):
        p = subprocess.run([str(PY), "-c", code, mode], cwd=ROOT, capture_output=True, text=True)
        if p.returncode != 0:
            print(mode, "FAIL", p.stderr[-500:])
            bad.append(mode)
            continue
        sets[mode] = json.loads(p.stdout)
        print(mode, sets[mode]["sha"], sets[mode]["n"], "judge", sets[mode]["has_judge"], "run", sets[mode]["has_run"])
    if len(sets) == 2:
        a, b = set(sets["freeze"]["files"]), set(sets["t11e2"]["files"])
        print("file set equal", a == b, "only_freeze", sorted(a - b), "only_t11e2", sorted(b - a))
        print("manifest sha vs mlx sha", hashes[0] == sets["freeze"]["sha"])
        if a != b:
            bad.append("file sets differ")
    print("BAD" if bad else "STATIC_OK", bad)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
