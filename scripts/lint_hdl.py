#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Leonardo Capossio - bard0 design
# Author: Leonardo Capossio - bard0 design - hello@bard0.com
"""Lint the self-contained Verilog and VHDL sources.

The legacy AMBA/LEON3 files depend on external GRLIB/techmap libraries and are
not included here. This script covers the standalone RTL, translated Verilog
benches, VHDL benches, and the VHDL synthesis wrappers used by CI.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import axidmazero_gen

ROOT = Path(__file__).resolve().parents[1]
# GHDL library + object files (the GCC/LLVM backends write one .o per design
# unit) go here, under the ignored build/ tree, never into the repo root.
GHDL_WORKDIR = ROOT / "build" / "ghdl_lint"
GHDL_OPTS = ["--std=08", "-fsynopsys", f"--workdir={GHDL_WORKDIR}"]

VERILOG_SOURCES = [
    "bench/verilog/spwstream_smoke_tb.v",
    "bench/verilog/spwstream_fast_smoke_tb.v",
    "bench/verilog/spwstream_loopback_tb.v",
    "bench/verilog/spwlink_tb.v",
    "bench/verilog/spwlink_tb_all.v",
    "bench/verilog/streamtest_tb.v",
    "bench/verilog/streamtest_trace_tb.v",
    "bench/verilog/spwstream_credit_rules_tb.v",
    "bench/verilog/spw_axi_top_credit_init_tb.v",
    "rtl/verilog/syncdff.v",
    "rtl/verilog/spwram.v",
    "rtl/verilog/spwlink.v",
    "rtl/verilog/spwxmit.v",
    "rtl/verilog/spwxmit_fast.v",
    "rtl/verilog/spwrecv.v",
    "rtl/verilog/spwrecvfront_generic.v",
    "rtl/verilog/spwrecvfront_fast.v",
    "rtl/verilog/spwstream.v",
    "rtl/verilog/streamtest.v",
    "rtl/verilog/spw_axis_tx.v",
    "rtl/verilog/spw_axis_rx.v",
    "rtl/verilog/spw_axi_lite_regs.v",
    "rtl/verilog/spw_axi_top.v",
    "examples/arty_a7100t/rtl/spw_loopback_axi.v",
    # The DMA build's glue around the axidmaZero Lite core, and the core
    # itself (third-party, linted as a library: it is part of every Verilog
    # example image; its headers come from scripts/axidmazero_gen.py).
    *axidmazero_gen.DMA_GLUE_RTL,
    *axidmazero_gen.LITE_RTL,
    "examples/arty_a7100t/tb/axil_stall_shim.v",
    "examples/arty_a7100t/tb/spw_loopback_sim_top.v",
    # DE25-Nano top with its vendor-wrapper sim stubs. The Quartus-only wrappers
    # (examples/de25_nano/rtl/intel/: Altera Reset Release IP, fcapz Intel
    # sld_virtual_jtag cores) are checked by Quartus synthesis instead.
    "examples/de25_nano/tb/de25_reset_release_sim.v",
    "examples/de25_nano/tb/de25_debug_sim.v",
    "examples/de25_nano/rtl/spw_de25_nano_top.v",
    # PolarFire SoC Discovery Kit top with its vendor-wrapper sim stubs. The
    # Libero-only wrappers (examples/mpfs_disco_kit/rtl/microchip/: INIT fabric
    # power-on reset, fcapz cores on the UJTAG primitive) are checked by Libero
    # synthesis instead.
    "examples/mpfs_disco_kit/tb/mpfs_por_sim.v",
    "examples/mpfs_disco_kit/tb/mpfs_debug_sim.v",
    "examples/mpfs_disco_kit/rtl/spw_mpfs_disco_kit_top.v",
    "tests/cocotb/spw_axi_top/spw_axi_top_loop_tb.v",
]

VERILOG_RTL_SOURCES = [
    "rtl/verilog/syncdff.v",
    "rtl/verilog/spwram.v",
    "rtl/verilog/spwlink.v",
    "rtl/verilog/spwxmit.v",
    "rtl/verilog/spwxmit_fast.v",
    "rtl/verilog/spwrecv.v",
    "rtl/verilog/spwrecvfront_generic.v",
    "rtl/verilog/spwrecvfront_fast.v",
    "rtl/verilog/spwstream.v",
    "rtl/verilog/streamtest.v",
    "rtl/verilog/spw_axis_tx.v",
    "rtl/verilog/spw_axis_rx.v",
    "rtl/verilog/spw_axi_lite_regs.v",
    "rtl/verilog/spw_axi_top.v",
    "examples/arty_a7100t/rtl/spw_loopback_axi.v",
    # The DMA build's glue around the axidmaZero Lite core, and the core
    # itself (third-party, linted as a library: it is part of every Verilog
    # example image; its headers come from scripts/axidmazero_gen.py).
    *axidmazero_gen.DMA_GLUE_RTL,
    *axidmazero_gen.LITE_RTL,
    "examples/de25_nano/tb/de25_reset_release_sim.v",
    "examples/de25_nano/tb/de25_debug_sim.v",
    "examples/de25_nano/rtl/spw_de25_nano_top.v",
    "examples/mpfs_disco_kit/tb/mpfs_por_sim.v",
    "examples/mpfs_disco_kit/tb/mpfs_debug_sim.v",
    "examples/mpfs_disco_kit/rtl/spw_mpfs_disco_kit_top.v",
]


@dataclass(frozen=True)
class YosysTop:
    label: str
    top: str
    chparams: tuple[tuple[str, str], ...] = ()


YOSYS_TOPS = [
    YosysTop("spwlink controller", "spwlink"),
    YosysTop("spwstream generic", "spwstream"),
    YosysTop(
        "spwstream fast",
        "spwstream",
        (("RXIMPL", "1"), ("TXIMPL", "1"), ("RXCHUNK", "4")),
    ),
    YosysTop("streamtest generic", "streamtest"),
    YosysTop(
        "streamtest fast",
        "streamtest",
        (("RXIMPL", "1"), ("TXIMPL", "1"), ("RXCHUNK", "4")),
    ),
    YosysTop("AXI stream TX bridge", "spw_axis_tx"),
    YosysTop("AXI stream RX bridge", "spw_axis_rx"),
    YosysTop("AXI-Lite register block", "spw_axi_lite_regs"),
    YosysTop("AXI top wrapper", "spw_axi_top"),
    YosysTop("Arty loopback engine", "spw_loopback_axi"),
    YosysTop("Arty loopback engine with DMA", "spw_loopback_dma"),
    YosysTop("DE25-Nano loopback top", "spw_de25_nano_top"),
    YosysTop("Discovery Kit loopback top", "spw_mpfs_disco_kit_top"),
]

VHDL_COMMON = [
    "rtl/vhdl/spwpkg.vhd",
    "rtl/vhdl/spwlink.vhd",
    "rtl/vhdl/spwrecv.vhd",
    "rtl/vhdl/spwxmit.vhd",
    "rtl/vhdl/spwxmit_fast.vhd",
    "rtl/vhdl/spwrecvfront_generic.vhd",
    "rtl/vhdl/spwrecvfront_fast.vhd",
    "rtl/vhdl/syncdff.vhd",
    "rtl/vhdl/spwram.vhd",
]

VHDL_SYNTH_SOURCES = VHDL_COMMON + ["rtl/vhdl/spwstream.vhd", "syn/vhdl/spwstream_synth_wrappers.vhd"]

VHDL_GROUPS = [
    (
        "standalone VHDL RTL",
        VHDL_COMMON + ["rtl/vhdl/spwstream.vhd", "rtl/vhdl/streamtest.vhd"],
    ),
    (
        "VHDL spwlink benches",
        VHDL_COMMON + ["bench/vhdl/spwlink_tb.vhd", "bench/vhdl/spwlink_tb_all.vhd"],
    ),
    (
        "VHDL stream benches",
        VHDL_COMMON
        + [
            "rtl/vhdl/spwstream.vhd",
            "rtl/vhdl/streamtest.vhd",
            "bench/vhdl/streamtest_tb.vhd",
            "bench/vhdl/streamtest_trace_tb.vhd",
        ],
    ),
    (
        "VHDL credit-rule benches",
        VHDL_COMMON
        + [
            "rtl/vhdl/spwstream.vhd",
            "rtl/vhdl/spw_axis_tx.vhd",
            "rtl/vhdl/spw_axis_rx.vhd",
            "rtl/vhdl/spw_axi_lite_regs.vhd",
            "rtl/vhdl/spw_axi_top.vhd",
            "bench/vhdl/spwstream_credit_rules_tb.vhd",
            "bench/vhdl/spw_axi_top_credit_init_tb.vhd",
        ],
    ),
    (
        "VHDL synthesis wrappers",
        VHDL_SYNTH_SOURCES,
    ),
    (
        "VHDL AXI wrappers",
        VHDL_COMMON
        + [
            "rtl/vhdl/spwstream.vhd",
            "rtl/vhdl/spw_axis_tx.vhd",
            "rtl/vhdl/spw_axis_rx.vhd",
            "rtl/vhdl/spw_axi_lite_regs.vhd",
            "rtl/vhdl/spw_axi_top.vhd",
            "syn/vhdl/spw_axi_synth_wrappers.vhd",
        ],
    ),
    (
        "VHDL Arty loopback example",
        VHDL_COMMON
        + [
            "rtl/vhdl/spwstream.vhd",
            "rtl/vhdl/spw_axis_tx.vhd",
            "rtl/vhdl/spw_axis_rx.vhd",
            "rtl/vhdl/spw_axi_lite_regs.vhd",
            "rtl/vhdl/spw_axi_top.vhd",
            "examples/arty_a7100t/rtl/spw_loopback_axi.vhd",
            "examples/arty_a7100t/tb/axil_stall_shim.vhd",
            "examples/arty_a7100t/tb/spw_loopback_sim_top.vhd",
        ],
    ),
    (
        "VHDL DE25-Nano example",
        VHDL_COMMON
        + [
            "rtl/vhdl/spwstream.vhd",
            "rtl/vhdl/spw_axis_tx.vhd",
            "rtl/vhdl/spw_axis_rx.vhd",
            "rtl/vhdl/spw_axi_lite_regs.vhd",
            "rtl/vhdl/spw_axi_top.vhd",
            "examples/arty_a7100t/rtl/spw_loopback_axi.vhd",
            "examples/de25_nano/tb/de25_reset_release_sim.vhd",
            "examples/de25_nano/tb/de25_debug_sim.vhd",
            "examples/de25_nano/rtl/spw_de25_nano_top.vhd",
        ],
    ),
    (
        "VHDL Discovery Kit example",
        VHDL_COMMON
        + [
            "rtl/vhdl/spwstream.vhd",
            "rtl/vhdl/spw_axis_tx.vhd",
            "rtl/vhdl/spw_axis_rx.vhd",
            "rtl/vhdl/spw_axi_lite_regs.vhd",
            "rtl/vhdl/spw_axi_top.vhd",
            "examples/arty_a7100t/rtl/spw_loopback_axi.vhd",
            "examples/mpfs_disco_kit/tb/mpfs_por_sim.vhd",
            "examples/mpfs_disco_kit/tb/mpfs_debug_sim.vhd",
            "examples/mpfs_disco_kit/rtl/spw_mpfs_disco_kit_top.vhd",
        ],
    ),
]


def require_tool(name: str) -> None:
    if shutil.which(name) is None:
        raise SystemExit(f"ERROR: required tool not found on PATH: {name}")


def run(args: list[str], *, quiet: bool = False, input_text: str | None = None) -> None:
    print("+ " + " ".join(args), flush=True)
    result = subprocess.run(
        args,
        cwd=ROOT,
        text=True,
        input=input_text,
        capture_output=quiet,
    )
    if result.returncode != 0:
        if quiet:
            if result.stdout:
                print(result.stdout, end="")
            if result.stderr:
                print(result.stderr, end="", file=sys.stderr)
        raise SystemExit(result.returncode)


def ghdl_clean() -> None:
    shutil.rmtree(GHDL_WORKDIR, ignore_errors=True)
    GHDL_WORKDIR.mkdir(parents=True, exist_ok=True)


def ghdl_analyze(label: str, sources: list[str]) -> None:
    print(f"\n== {label} ==")
    ghdl_clean()
    run(["ghdl", "-a", *GHDL_OPTS, *sources])


def yosys_check(top: YosysTop) -> None:
    print(f"\n== Verilog structural check: {top.label} ==")
    commands = [f"read_verilog {include_args()} {' '.join(VERILOG_RTL_SOURCES)}"]
    for name, value in top.chparams:
        commands.append(f"chparam -set {name} {value} {top.top}")
    commands += [
        f"hierarchy -check -top {top.top}",
        "proc",
        "check -assert",
    ]
    run(["yosys", "-q", "-"], input_text="\n".join(commands) + "\n")


def include_args() -> str:
    """-I options for the axidmaZero headers (repo-relative, '/' separators)."""
    return " ".join(f"-I{d.relative_to(ROOT).as_posix()}" for d in axidmazero_gen.include_dirs())


def lint_verilog(*, skip_yosys: bool) -> None:
    require_tool("iverilog")
    if not skip_yosys:
        require_tool("yosys")
    axidmazero_gen.generate_headers()
    includes = include_args().split()

    print("== Verilog 2001 lint ==")
    run(["iverilog", "-g2001", "-Wall", "-tnull", *includes, *VERILOG_SOURCES])

    # The sources are Verilog 2001, but users may read them into SystemVerilog
    # flows; this catches identifiers that are SystemVerilog keywords (e.g. "do").
    print("\n== SystemVerilog keyword-compatibility parse ==")
    run(["iverilog", "-g2012", "-Wall", "-tnull", *includes, *VERILOG_SOURCES])

    if skip_yosys:
        print("\nSKIP: Verilog structural multi-driver checks (--skip-yosys)")
    else:
        for top in YOSYS_TOPS:
            yosys_check(top)


def lint_vhdl() -> None:
    require_tool("ghdl")

    for label, sources in VHDL_GROUPS:
        ghdl_analyze(label, sources)

    print("\n== VHDL synthesis elaboration ==")
    ghdl_clean()
    run(["ghdl", "-a", *GHDL_OPTS, *VHDL_SYNTH_SOURCES])
    run(
        ["ghdl", "--synth", *GHDL_OPTS, "spwstream_synth_generic"],
        quiet=True,
    )
    run(
        ["ghdl", "--synth", *GHDL_OPTS, "spwstream_synth_fast"],
        quiet=True,
    )

    ghdl_clean()


def main() -> int:
    args = sys.argv[1:]
    skip_yosys = "--skip-yosys" in args
    verilog_only = "--verilog" in args
    vhdl_only = "--vhdl" in args
    unknown = [
        arg for arg in args if arg not in {"--skip-yosys", "--verilog", "--vhdl"}
    ]
    if unknown:
        raise SystemExit(f"ERROR: unknown arguments: {' '.join(unknown)}")
    if verilog_only and vhdl_only:
        raise SystemExit("ERROR: choose at most one of --verilog or --vhdl")
    if skip_yosys and vhdl_only:
        raise SystemExit("ERROR: --skip-yosys only applies to Verilog lint")

    if not vhdl_only:
        lint_verilog(skip_yosys=skip_yosys)
    if not verilog_only:
        lint_vhdl()
    print("\nPASS: HDL lint completed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
