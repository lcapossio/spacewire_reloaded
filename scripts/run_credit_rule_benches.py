#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Leonardo Capossio - bard0 design
# Author: Leonardo Capossio - bard0 design - hello@bard0.com
"""Run the ECSS-E-ST-50-12C credit-rule benches in both HDLs.

The benches are adapted from the reproduction testbenches that Mohamed Ghonim
(Portland State University) shared in GitHub issue #7:

* spwstream_credit_rules_tb, SCEN 0: no credit error while the link
  initializes (12C 8.9.5a, 8.9.2.4a); the N-Char restarts initialization.
* spwstream_credit_rules_tb, SCEN 1 and 2: an FCT within eight of the maximum
  credit is not added and raises a credit error (12C 8.3i, 8.3j), with one
  byte in flight (credit 55) and at exactly 56.
* spw_axi_top_credit_init_tb: the SCEN 0 case through the AXI wrapper; ERROR
  stays 0 and irq stays low.

Verilog runs in Icarus Verilog, VHDL in GHDL. Each run passes only if the
simulator exits 0, prints a "PASS:" line and prints no "FAIL:" line. Work
files go to build/credit_rules/.

Usage: run_credit_rule_benches.py [--verilog | --vhdl]
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build" / "credit_rules"

VERILOG_CORE = [
    "rtl/verilog/syncdff.v",
    "rtl/verilog/spwram.v",
    "rtl/verilog/spwlink.v",
    "rtl/verilog/spwxmit.v",
    "rtl/verilog/spwxmit_fast.v",
    "rtl/verilog/spwrecv.v",
    "rtl/verilog/spwrecvfront_generic.v",
    "rtl/verilog/spwrecvfront_fast.v",
    "rtl/verilog/spwstream.v",
]
VERILOG_AXI = [
    "rtl/verilog/spw_axis_tx.v",
    "rtl/verilog/spw_axis_rx.v",
    "rtl/verilog/spw_axi_lite_regs.v",
    "rtl/verilog/spw_axi_top.v",
]
VHDL_SOURCES = [
    "rtl/vhdl/spwpkg.vhd",
    "rtl/vhdl/spwlink.vhd",
    "rtl/vhdl/spwrecv.vhd",
    "rtl/vhdl/spwxmit.vhd",
    "rtl/vhdl/spwxmit_fast.vhd",
    "rtl/vhdl/spwrecvfront_generic.vhd",
    "rtl/vhdl/spwrecvfront_fast.vhd",
    "rtl/vhdl/syncdff.vhd",
    "rtl/vhdl/spwram.vhd",
    "rtl/vhdl/spwstream.vhd",
    "rtl/vhdl/spw_axis_tx.vhd",
    "rtl/vhdl/spw_axis_rx.vhd",
    "rtl/vhdl/spw_axi_lite_regs.vhd",
    "rtl/vhdl/spw_axi_top.vhd",
    "bench/vhdl/spwstream_credit_rules_tb.vhd",
    "bench/vhdl/spw_axi_top_credit_init_tb.vhd",
]

SCENARIOS = {
    0: "credit error during initialization",
    1: "excess FCT, one byte in flight",
    2: "excess FCT at exactly 56",
}


def require_tool(name: str) -> None:
    if shutil.which(name) is None:
        raise SystemExit(f"ERROR: required tool not found on PATH: {name}")


def paths(sources: list[str]) -> list[str]:
    return [str(ROOT / src) for src in sources]


def build_step(args: list[str], cwd: Path) -> None:
    """Run a compile/elaborate step; stop on failure."""
    result = subprocess.run(args, cwd=cwd, text=True, capture_output=True)
    if result.returncode != 0:
        print("+ " + " ".join(args))
        print(result.stdout, end="")
        print(result.stderr, end="", file=sys.stderr)
        raise SystemExit(f"ERROR: build step failed ({result.returncode})")


def sim_step(label: str, args: list[str], cwd: Path, expect: str) -> bool:
    """Run one simulation and judge it by exit code and PASS/FAIL lines.

    The PASS line must also contain ``expect`` (e.g. "SCEN 1"), so a run in
    which a parameter or generic override was ignored cannot pass as another
    scenario.
    """
    result = subprocess.run(args, cwd=cwd, text=True, capture_output=True)
    output = result.stdout + result.stderr
    lines = output.splitlines()
    passed = (
        result.returncode == 0
        and any("PASS:" in line and expect in line for line in lines)
        and not any("FAIL:" in line for line in lines)
    )
    print(f"{'PASS' if passed else 'FAIL'}  {label}")
    if not passed:
        print(f"  exit code {result.returncode}")
        for line in lines:
            print(f"  | {line}")
    return passed


def run_verilog() -> list[bool]:
    require_tool("iverilog")
    require_tool("vvp")
    work = BUILD / "verilog"
    work.mkdir(parents=True, exist_ok=True)
    results = []
    for scen, title in SCENARIOS.items():
        vvp = work / f"spwstream_credit_rules_s{scen}.vvp"
        build_step(
            ["iverilog", "-g2001", "-Wall",
             "-P", f"spwstream_credit_rules_tb.SCEN={scen}",
             "-s", "spwstream_credit_rules_tb", "-o", str(vvp),
             str(ROOT / "bench/verilog/spwstream_credit_rules_tb.v"), *paths(VERILOG_CORE)],
            work,
        )
        results.append(sim_step(f"Verilog spwstream SCEN {scen}: {title}", ["vvp", "-n", str(vvp)], work,
                                f"credit rules SCEN {scen}:"))
    vvp = work / "spw_axi_top_credit_init.vvp"
    build_step(
        ["iverilog", "-g2001", "-Wall", "-s", "spw_axi_top_credit_init_tb", "-o", str(vvp),
         str(ROOT / "bench/verilog/spw_axi_top_credit_init_tb.v"),
         *paths(VERILOG_CORE), *paths(VERILOG_AXI)],
        work,
    )
    results.append(sim_step("Verilog spw_axi_top: credit error during initialization",
                            ["vvp", "-n", str(vvp)], work, "spw_axi_top credit init:"))
    return results


def run_vhdl() -> list[bool]:
    require_tool("ghdl")
    work = BUILD / "vhdl"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    # Run every GHDL step inside the work directory so that backends which
    # write object files or executables keep them there.
    opts = ["--std=08", "-fsynopsys", f"--workdir={work}"]
    build_step(["ghdl", "-a", *opts, *paths(VHDL_SOURCES)], work)
    results = []
    for top in ("spwstream_credit_rules_tb", "spw_axi_top_credit_init_tb"):
        build_step(["ghdl", "-e", *opts, top], work)
    for scen, title in SCENARIOS.items():
        results.append(sim_step(
            f"VHDL spwstream SCEN {scen}: {title}",
            ["ghdl", "-r", *opts, "spwstream_credit_rules_tb", f"-gSCEN={scen}",
             "--assert-level=error", "--ieee-asserts=disable"],
            work,
            f"credit rules SCEN {scen}:",
        ))
    results.append(sim_step(
        "VHDL spw_axi_top: credit error during initialization",
        ["ghdl", "-r", *opts, "spw_axi_top_credit_init_tb",
         "--assert-level=error", "--ieee-asserts=disable"],
        work,
        "spw_axi_top credit init:",
    ))
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--verilog", action="store_true", help="run only the Verilog benches")
    group.add_argument("--vhdl", action="store_true", help="run only the VHDL benches")
    args = parser.parse_args()

    results: list[bool] = []
    if not args.vhdl:
        results += run_verilog()
    if not args.verilog:
        results += run_vhdl()
    failed = results.count(False)
    if failed:
        print(f"\nFAIL: {failed} of {len(results)} credit-rule bench runs failed")
        return 1
    print(f"\nPASS: all {len(results)} credit-rule bench runs passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
