# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Leonardo Capossio - bard0 design
# Author: Leonardo Capossio - bard0 design - hello@bard0.com

import argparse
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from tests.cocotb.cocotb_runner import ROOT, run_ghdl, run_icarus


STREAM_MODULES = (
    "spwlink", "spwrecv", "spwxmit", "spwxmit_fast",
    "spwrecvfront_generic", "spwrecvfront_fast", "syncdff", "spwram", "spwstream",
)
TIMING_TESTS = {"test_02_link_init_timing", "test_06b_disconnect_timeout_ecss_window"}
FULL_SUITE_COUNT = 17
DISCONNECT_MODULE = "tests.cocotb.spwstream_disconnect_timing_cocotb"
DISCONNECT_SUITE_COUNT = 15


def run_suite(hdl: str, clock_khz: int, tb: Path) -> None:
    full_suite = clock_khz == 20_000
    build_dir = ROOT / "build" / "talha_regression" / f"{hdl}_{clock_khz}"
    options = {
        "test_module": f"test_spwstream,{DISCONNECT_MODULE}" if full_suite else "test_spwstream",
        "test_dir": tb,
        "build_dir": build_dir,
        "extra_env": {"SYSFREQ_KHZ": str(clock_khz), "RXFIFO_BITS": "6", "TXFIFO_BITS": "6"},
        "test_filter": None if full_suite else rf"(?:{'|'.join(sorted(TIMING_TESTS))})$",
    }
    rtl = ROOT / "rtl" / hdl

    if hdl == "verilog":
        run_icarus(
            top="spwstream",
            verilog_sources=[rtl / f"{name}.v" for name in STREAM_MODULES],
            parameters={
                "SYS_CLOCK_HZ": clock_khz * 1000,
                "TX_CLOCK_HZ": clock_khz * 1000,
                "RXFIFOSIZE_BITS": 6,
                "TXFIFOSIZE_BITS": 6,
            },
            **options,
        )
    else:
        run_ghdl(
            top="tb_top",
            vhdl_sources=[
                rtl / "spwpkg.vhd",
                *(rtl / f"{name}.vhd" for name in STREAM_MODULES),
                tb / "tb_top.vhd",
            ],
            generics={"sysfreq_khz": clock_khz, "rxfifosize_bits": 6, "txfifosize_bits": 6},
            **options,
        )

    cases = ET.parse(build_dir / "results.xml").findall(".//testcase")
    passed = [case for case in cases if len(case) == 0]
    upstream = {case.get("name") for case in passed if case.get("classname") == "test_spwstream"}
    context = f"{hdl} at {clock_khz / 1000:g} MHz"
    if full_suite:
        disconnect_count = sum(case.get("classname") == DISCONNECT_MODULE for case in passed)
        if len(upstream) != FULL_SUITE_COUNT or disconnect_count != DISCONNECT_SUITE_COUNT:
            raise RuntimeError(
                f"{context}: expected {FULL_SUITE_COUNT} upstream and {DISCONNECT_SUITE_COUNT} "
                f"disconnect tests to pass, got {len(upstream)} and {disconnect_count}"
            )
        print(f"{context}: {len(upstream)} Talha and {disconnect_count} disconnect tests passed", flush=True)
    else:
        if upstream != TIMING_TESTS:
            raise RuntimeError(f"{context}: expected {sorted(TIMING_TESTS)} to pass, got {sorted(upstream)}")
        print(f"{context}: {len(upstream)} Talha timing tests passed", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Talha Demir's SpaceWire tests on Reloaded")
    parser.add_argument("suite", type=Path, help="path to the pinned upstream suite checkout")
    args = parser.parse_args()
    tb = args.suite.resolve() / "tb"
    for filename in ("spw_bfm.py", "test_spwstream.py", "tb_top.vhd"):
        if not (tb / filename).is_file():
            parser.error(f"upstream test fixture not found: {tb / filename}")

    # The GHDL cocotb runner constructs its simulator path from sys.path.
    sys.path.insert(0, str(tb))
    for hdl in ("verilog", "vhdl"):
        for clock_khz in (20_000, 40_000, 100_000):
            run_suite(hdl, clock_khz, tb)


if __name__ == "__main__":
    main()
