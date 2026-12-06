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


def run_suite(hdl: str, clock_khz: int, tb: Path) -> None:
    full_suite = clock_khz == 20_000
    build_dir = ROOT / "build" / "talha_regression" / f"{hdl}_{clock_khz}"
    options = {
        "test_module": "test_spwstream",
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
    passed = [case.get("name") for case in cases if len(case) == 0]
    valid = (
        len(cases) == len(passed) == FULL_SUITE_COUNT
        if full_suite
        else set(passed) == TIMING_TESTS
    )
    if not valid:
        expected = f"all {FULL_SUITE_COUNT} tests" if full_suite else ", ".join(sorted(TIMING_TESTS))
        raise RuntimeError(f"{hdl} at {clock_khz} kHz: expected {expected} to pass, got {passed}")
    print(f"{hdl} at {clock_khz / 1000:g} MHz: {len(passed)} passed", flush=True)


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
