#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Leonardo Capossio - bard0 design
# Author: Leonardo Capossio - bard0 design - hello@bard0.com
"""Project build, lint, and regression entry point."""

from __future__ import annotations

import argparse
import importlib.util
import os
import platform
import shutil
import shlex
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def require_tool(name: str) -> None:
    if shutil.which(name) is None:
        raise SystemExit(f"ERROR: required tool not found on PATH: {name}")


def require_python_package(name: str) -> None:
    if importlib.util.find_spec(name) is None:
        raise SystemExit(f"ERROR: required Python package is not installed: {name}")


def run(args: list[str], *, env: dict[str, str] | None = None) -> None:
    print("+ " + " ".join(args), flush=True)
    result = subprocess.run(args, cwd=ROOT, env=env)
    if result.returncode != 0:
        raise SystemExit(result.returncode)


def is_windows() -> bool:
    return platform.system().lower() == "windows"


def wsl_has_distro() -> bool:
    if not is_windows() or shutil.which("wsl") is None:
        return False
    result = subprocess.run(
        ["wsl", "-l", "-q"],
        cwd=ROOT,
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        return False
    return bool(result.stdout.replace("\x00", "").strip())


def wsl_repo_path() -> str:
    result = subprocess.run(
        ["wsl", "-e", "wslpath", "-a", str(ROOT)],
        cwd=ROOT,
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        stderr = result.stderr.replace("\x00", "")
        raise SystemExit(f"ERROR: failed to convert repo path for WSL: {stderr.strip()}")
    return result.stdout.strip()


def run_test_wsl(args: argparse.Namespace) -> None:
    require_tool("wsl")
    if not wsl_has_distro():
        raise SystemExit("ERROR: WSL is installed but no WSL distribution is visible to this user")
    pytest_args = " -v" if args.verbose else ""
    command = (
        f"cd {shlex.quote(wsl_repo_path())} && "
        f"python3 build.py test --runner local --hdl {shlex.quote(args.hdl)}{pytest_args}"
    )
    run(["wsl", "-e", "bash", "-lc", command])


def cmd_lint(args: argparse.Namespace) -> None:
    lint_args = [sys.executable, "scripts/lint_hdl.py"]
    if args.vhdl:
        lint_args.append("--vhdl")
    if args.verilog:
        lint_args.append("--verilog")
    if args.skip_yosys:
        lint_args.append("--skip-yosys")
    run(lint_args)


def windows_temp_args(env: dict[str, str]) -> list[str]:
    """Point pytest and simulator temp files at build/tmp/win (Windows only).

    The shared %TEMP%\\pytest-of-<user> root can hold directories created by a
    different account (e.g. a sandbox) that this user cannot open or delete,
    which fails tests before simulation. Linux/WSL keep the system temp: an
    unlinked temp file on a /mnt/c (drvfs) path breaks pytest's own capture.
    """
    tmp_root = ROOT / "build" / "tmp" / "win"
    basetemp = tmp_root / "pytest"
    sys_tmp = tmp_root / "sys"
    hint = ("it may have been created by another account (e.g. a sandbox); "
            "delete it as administrator")
    try:
        sys_tmp.mkdir(parents=True, exist_ok=True)
        probe = sys_tmp / f"write_probe_{os.getpid()}"
        probe.write_text("ok")
        probe.unlink()
    except OSError as exc:
        raise SystemExit(f"ERROR: temp directory {sys_tmp} is not writable ({exc}); {hint}")
    if basetemp.exists():
        try:
            list(basetemp.iterdir())
        except OSError as exc:
            raise SystemExit(f"ERROR: pytest basetemp {basetemp} is not accessible ({exc}); {hint}")
    for name in ("TMP", "TEMP", "TMPDIR"):
        env[name] = str(sys_tmp)
    return ["--basetemp", str(basetemp)]


def cmd_test(args: argparse.Namespace) -> None:
    if args.runner == "wsl" or (args.runner == "auto" and is_windows() and wsl_has_distro()):
        run_test_wsl(args)
        return

    if args.hdl in ("verilog", "all"):
        require_tool("iverilog")
        require_tool("vvp")
    if args.hdl in ("vhdl", "all"):
        require_tool("ghdl")
    require_python_package("pytest")
    require_python_package("cocotb")
    require_python_package("cocotbext.axi")
    if args.hdl in ("vhdl", "all"):
        require_python_package("cocotb_tools.runner")

    env = os.environ.copy()
    temp_args = windows_temp_args(env) if is_windows() else []
    # tests/cocotb: AXI core regressions; examples/arty_a7100t/tb: the Arty
    # loopback example functional sim (engine + core, no fpgacapZero submodule
    # needed for simulation); examples/de25_nano/tb: the DE25-Nano board-level
    # sim (reset-release stub instead of the Quartus-only vendor wrapper);
    # examples/mpfs_disco_kit/tb: the PolarFire SoC Discovery Kit board-level
    # sim (debug stub instead of the Libero-only UJTAG wrapper).
    pytest_args = [sys.executable, "-m", "pytest",
                   *temp_args,
                   "tests/cocotb", "examples/arty_a7100t/tb", "examples/de25_nano/tb",
                   "examples/mpfs_disco_kit/tb"]
    if args.hdl == "verilog":
        pytest_args.extend(["-k", "verilog"])
    elif args.hdl == "vhdl":
        env["SPW_RUN_VHDL_COCOTB"] = "1"
        pytest_args.extend(["-k", "vhdl"])
    else:
        env["SPW_RUN_VHDL_COCOTB"] = "1"
    if args.verbose:
        pytest_args.append("-v")
    run(pytest_args, env=env)


def cmd_vivado(args: argparse.Namespace) -> None:
    """Build an FPGA bitstream via the Arty A7-100T example flow."""
    example_build = ROOT / "examples" / "arty_a7100t" / "build.py"
    submodule = ROOT / "examples" / "arty_a7100t" / "fpgacapZero" / "rtl"
    if args.dry_run:
        missing = []
        if shutil.which(args.vivado or "vivado") is None:
            missing.append(f"vivado (looked for {args.vivado or 'vivado'} on PATH)")
        if not submodule.is_dir():
            missing.append("fpgacapZero submodule (git submodule update --init "
                           "examples/arty_a7100t/fpgacapZero)")
        if args.hdl == "verilog":
            dma = ROOT / "third_party" / "axidmaZero"
            if not (dma / "scripts" / "gen_abi.py").is_file():
                missing.append("axidmaZero submodule (git submodule update --init "
                               "third_party/axidmaZero)")
            if sys.version_info < (3, 11):
                missing.append("Python 3.11+ (axidmaZero header generation uses tomllib)")
        if not example_build.is_file():
            missing.append(str(example_build))
        if missing:
            raise SystemExit("ERROR: Vivado flow not ready:\n  - " + "\n  - ".join(missing))
        kind = f"{args.hdl}{' fast' if args.fast else ''}"
        print(f"Vivado flow dry run passed; would build the Arty A7-100T {kind} bitstream.")
        return

    cmd = [sys.executable, str(example_build), "--hdl", args.hdl]
    if args.fast:
        cmd.append("--fast")
    if args.vivado:
        cmd.extend(["--vivado", args.vivado])
    run(cmd)


def cmd_quartus(args: argparse.Namespace) -> None:
    """Build the DE25-Nano example with Quartus Prime Pro (outputs in quartus/)."""
    cmd = [sys.executable, str(ROOT / "examples" / "de25_nano" / "build.py"),
           "--hdl", args.hdl, "--flow", args.flow]
    if args.quartus_bin:
        cmd.extend(["--quartus-bin", args.quartus_bin])
    if args.program:
        cmd.append("--program")
    if args.dry_run:
        cmd.append("--dry-run")
    run(cmd)


def cmd_libero(args: argparse.Namespace) -> None:
    """Build the PolarFire SoC Discovery Kit example with Libero SoC (outputs in libero/)."""
    cmd = [sys.executable, str(ROOT / "examples" / "mpfs_disco_kit" / "build.py"),
           "--hdl", args.hdl, "--flow", args.flow]
    if args.libero_bin:
        cmd.extend(["--libero-bin", args.libero_bin])
    if args.program:
        cmd.append("--program")
    if args.dry_run:
        cmd.append("--dry-run")
    run(cmd)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    lint_parser = subparsers.add_parser("lint", help="run HDL lint checks")
    lint_parser.add_argument("--vhdl", action="store_true", help="run only VHDL lint")
    lint_parser.add_argument("--verilog", action="store_true", help="run only Verilog lint")
    lint_parser.add_argument("--skip-yosys", action="store_true", help="skip Yosys structural checks")
    lint_parser.set_defaults(func=cmd_lint)

    test_parser = subparsers.add_parser("test", help="run cocotb regressions")
    test_parser.add_argument(
        "--runner",
        choices=("auto", "local", "wsl"),
        default=os.environ.get("SPW_TEST_RUNNER", "auto"),
        help="choose where cocotb runs; auto prefers WSL on Windows when available",
    )
    test_parser.add_argument("-v", "--verbose", action="store_true", help="pass verbose output to pytest")
    test_parser.add_argument(
        "--hdl",
        choices=("verilog", "vhdl", "all"),
        default="verilog",
        help="choose cocotb HDL targets; VHDL requires a working GHDL cocotb VPI install",
    )
    test_parser.set_defaults(func=cmd_test)

    vivado_parser = subparsers.add_parser("vivado", help="build the Arty A7-100T example bitstream with Vivado")
    vivado_parser.add_argument("--hdl", choices=("verilog", "vhdl"), default="verilog",
                               help="HDL flavor of the example to build")
    vivado_parser.add_argument("--fast", action="store_true",
                               help="fast multi-clock 100 Mbit/s build (exercises the CDC + spw_cdc_rx/tx.xdc)")
    vivado_parser.add_argument("--vivado", default=None, help="path to the vivado executable")
    vivado_parser.add_argument("--dry-run", action="store_true", help="check flow wiring without building")
    vivado_parser.set_defaults(func=cmd_vivado)

    quartus_parser = subparsers.add_parser(
        "quartus", help="build the DE25-Nano (Agilex 5) example with Quartus Prime Pro")
    quartus_parser.add_argument("--hdl", choices=("verilog", "vhdl"), default="verilog",
                                help="HDL flavor of the example to build")
    quartus_parser.add_argument("--flow", choices=("full", "synth"), default="full",
                                help="full = compile to .sof; synth = synthesis only")
    quartus_parser.add_argument("--quartus-bin", default=None,
                                help="Quartus bin64 directory (default: tools on PATH)")
    quartus_parser.add_argument("--program", action="store_true",
                                help="program the board over JTAG after the compile")
    quartus_parser.add_argument("--dry-run", action="store_true",
                                help="check flow wiring without building")
    quartus_parser.set_defaults(func=cmd_quartus)

    libero_parser = subparsers.add_parser(
        "libero", help="build the PolarFire SoC Discovery Kit example with Libero SoC")
    libero_parser.add_argument("--hdl", choices=("verilog", "vhdl"), default="verilog",
                               help="HDL flavor of the example to build")
    libero_parser.add_argument("--flow", choices=("full", "synth"), default="full",
                               help="full = through programming data; synth = synthesis only")
    libero_parser.add_argument("--libero-bin", default=None,
                               help="Libero SoC Designer/bin directory (default: libero on PATH)")
    libero_parser.add_argument("--program", action="store_true",
                               help="program the board (embedded FlashPro5) after the build")
    libero_parser.add_argument("--dry-run", action="store_true",
                               help="check flow wiring without building")
    libero_parser.set_defaults(func=cmd_libero)

    args = parser.parse_args()
    if getattr(args, "vhdl", False) and getattr(args, "verilog", False):
        raise SystemExit("ERROR: choose at most one of --vhdl or --verilog")
    args.func(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
