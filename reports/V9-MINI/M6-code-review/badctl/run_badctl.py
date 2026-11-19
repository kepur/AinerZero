"""在 git archive 0eb00608 的隔离副本里做坏对照。不改仓库里的 src/ 与 tests/。"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path("/Users/mac/AinerWorkFlow/AinerZero")
HERE = Path("/Users/mac/AinerWorkFlow/AinerZero/reports/V9-MINI/M6-code-review/badctl")
PY = ROOT / ".venv/bin/python"
COMMIT = "0eb00608"
STAGING = Path("/tmp/m6-code-review-badctl")


def archive_into(dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    subprocess.check_call(
        ["git", "archive", COMMIT, "src/ainerzero", "tests/v9/mini/test_world_h.py"],
        cwd=ROOT, stdout=subprocess.Popen(["tar", "-x", "-C", str(dest)], stdin=subprocess.PIPE).stdin
        if False else subprocess.PIPE,
    )


def extract(dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    tar = subprocess.Popen(["tar", "-x", "-C", str(dest)], stdin=subprocess.PIPE)
    subprocess.check_call(
        ["git", "archive", COMMIT, "src/ainerzero", "tests/v9/mini/test_world_h.py"],
        cwd=ROOT, stdout=tar.stdin,
    )
    tar.stdin.close()
    rc = tar.wait()
    if rc != 0:
        raise SystemExit(f"tar exit {rc}")


def patch(path: Path, old: str, new: str) -> None:
    file = path / "src/ainerzero/v9/mini/world.py"
    text = file.read_text()
    n = text.count(old)
    if n != 1:
        raise SystemExit(f"{path.name}: pattern count {n}")
    file.write_text(text.replace(old, new, 1))


def run_pytest(dest: Path, node: str, log_name: str) -> int:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(dest / "src")
    env.pop("PYTHONSAFEPATH", None)
    cmd = [str(PY), "-m", "pytest", str(dest / "tests/v9/mini/test_world_h.py") + node, "-q", "--tb=short"]
    which = subprocess.check_output(
        [str(PY), "-c", "import ainerzero.v9.mini.world as W; print(W.__file__)"],
        cwd=ROOT, env=env, text=True,
    )
    proc = subprocess.run(cmd, cwd=ROOT, env=env, text=True, capture_output=True)
    log = HERE / log_name
    log.write_text(
        f"$ PYTHONPATH={dest / 'src'} {PY} -c 'import ainerzero.v9.mini.world as W; print(W.__file__)'\n"
        f"{which}\n"
        f"$ PYTHONPATH={dest / 'src'} {' '.join(cmd)}\n"
        f"exit {proc.returncode}\n"
        f"{proc.stdout}\n{proc.stderr}\n"
    )
    print(f"BAD {log_name} exit={proc.returncode} file={which.strip()}")
    return proc.returncode


def main() -> None:
    HERE.mkdir(parents=True, exist_ok=True)
    jobs = {
        "pad1": (
            "x + 2 * dx, y + 2 * dy",
            "x + 1 * dx, y + 1 * dy",
            "::test_pad_jumps_two_more_cells_and_over_walls",
        ),
        "gate2": (
            "        return not (GATE0 <= v < GATE0 + 4 and v - GATE0 != h)\n",
            "        return True\n",
            "::test_gate_enters_only_along_its_direction",
        ),
        "fewer": (
            "for c in rng.sample(free, k=layout.cfg.pads):",
            "for c in rng.sample(free, k=0):  # 坏对照：h2 不放跳板",
            "::test_h2_layouts_have_all_laws_and_no_traps",
        ),
        "noice": (
            "    for rx, ry in rng.sample(rooms, k=cfg.ice_rooms):\n",
            "    return  # 坏对照：h2 不放冰带\n    for rx, ry in rng.sample(rooms, k=cfg.ice_rooms):\n",
            "::test_h2_layouts_have_all_laws_and_no_traps",
        ),
    }
    # pad 那一行里 2* 出现两次（条件与赋值）。整段替换，避免只改一处。
    jobs["pad1"] = (
        "        if v == PAD and layout.passable(x + 2 * dx, y + 2 * dy) and is_floor(layout.grid[y + 2 * dy, x + 2 * dx]):\n"
        "            x, y = x + 2 * dx, y + 2 * dy\n",
        "        if v == PAD and layout.passable(x + 1 * dx, y + 1 * dy) and is_floor(layout.grid[y + 1 * dy, x + 1 * dx]):\n"
        "            x, y = x + 1 * dx, y + 1 * dy\n",
        "::test_pad_jumps_two_more_cells_and_over_walls",
    )
    for name, (old, new, node) in jobs.items():
        dest = STAGING / name
        extract(dest)
        patch(dest, old, new)
        diff = subprocess.check_output(["diff", "-u",
                                         str(STAGING / "fewer" / "src/ainerzero/v9/mini/world.py") if False else "/dev/null"],
                                        text=True) if False else ""
        real = ROOT / "src/ainerzero/v9/mini/world.py"
        d = subprocess.run(["diff", "-u", str(real), str(dest / "src/ainerzero/v9/mini/world.py")],
                           text=True, capture_output=True)
        (HERE / f"{name}.diff").write_text(d.stdout)
        run_pytest(dest, node, f"{name}.pytest.txt")
    print("STAGING", STAGING)
    chk = subprocess.run(["git", "diff", "--stat", "--", "src", "tests"], cwd=ROOT, text=True, capture_output=True)
    print("REAL_TREE_DIFF_BEGIN")
    print(chk.stdout)
    print("REAL_TREE_DIFF_END")


if __name__ == "__main__":
    main()
