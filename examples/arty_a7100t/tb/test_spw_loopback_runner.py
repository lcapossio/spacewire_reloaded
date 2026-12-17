# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Leonardo Capossio - bard0 design
# Author: Leonardo Capossio - bard0 design - hello@bard0.com
"""Pytest entry point for the Arty loopback example functional sim (Icarus)."""

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import axidmazero_gen  # noqa: E402
from tests.cocotb.cocotb_runner import run_ghdl, run_icarus  # noqa: E402

RTL = [
    "rtl/verilog/syncdff.v",
    "rtl/verilog/spwram.v",
    "rtl/verilog/spwlink.v",
    "rtl/verilog/spwxmit.v",
    "rtl/verilog/spwxmit_fast.v",
    "rtl/verilog/spwrecv.v",
    "rtl/verilog/spwrecvfront_generic.v",
    "rtl/verilog/spwrecvfront_fast.v",
    "rtl/verilog/spwstream.v",
    "rtl/verilog/spw_axis_tx.v",
    "rtl/verilog/spw_axis_rx.v",
    "rtl/verilog/spw_axi_lite_regs.v",
    "rtl/verilog/spw_axi_top.v",
    "examples/arty_a7100t/rtl/spw_loopback_axi.v",
]

FCAPZ = ROOT / "examples" / "arty_a7100t" / "fpgacapZero"
FCAPZ_XILINX7_RTL = (
    "reset_sync", "dpram", "trig_compare", "fcapz_ela", "fcapz_core_manager",
    "fcapz_debug_multi_core", "fcapz_hub_reset", "fcapz_debug_multi",
    "fcapz_debug_multi_xilinx7", "jtag_reg_iface", "jtag_pipe_iface",
    "jtag_burst_read", "jtag_tap/jtag_tap_xilinx7", "fcapz_async_fifo",
    "fcapz_ejtagaxi", "fcapz_ejtagaxi_xilinx7", "fcapz_eio",
)

VHDL_RTL = [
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
    "examples/arty_a7100t/rtl/spw_loopback_axi.vhd",
    "examples/arty_a7100t/tb/axil_stall_shim.vhd",
    "examples/arty_a7100t/tb/spw_loopback_sim_top.vhd",
]

# AXI-Lite handshake stalls for the engine bus regression: 0 is the bundled
# slave as-is, 3 a slow slave that delays every handshake.
STALL_CYCLES = (0, 3)

# Engine error-response regression: one SLVERR from the core, injected by the
# shim (see spw_loopback_resp_cocotb.py). scenario -> shim generics.
AXIL_FAULTS = {
    "id":   {"ERR_RD_ADDR": 0x00, "ERR_SKIP": 0},   # first CORE_ID read
    "ver":  {"ERR_RD_ADDR": 0x04, "ERR_SKIP": 0},   # first VERSION read
    "ctrl": {"ERR_WR_ADDR": 0x08, "ERR_SKIP": 1},   # first CONTROL=6 write
    "stat": {"ERR_RD_ADDR": 0x0C, "ERR_SKIP": 40},  # a STATUS poll after bring-up
    "tcrx": {"ERR_RD_ADDR": 0x18, "ERR_SKIP": 40},  # a TIMECODE_RX mirror read
}


def run_dma(test_module, name):
    """The DMA build (HOST_DMA = 1): the engine plus the axidmaZero Lite DMA."""
    test_dir = Path(__file__).resolve().parent
    axidmazero_gen.generate_headers()
    run_icarus(
        top="spw_loopback_sim_top",
        test_module=test_module,
        verilog_sources=[*(ROOT / p for p in RTL), *axidmazero_gen.dma_sources(),
                         test_dir / "axil_stall_shim.v", test_dir / "spw_loopback_sim_top.v"],
        include_dirs=tuple(axidmazero_gen.include_dirs()),
        parameters={"HOST_DMA": 1},
        test_dir=test_dir,
        build_dir=ROOT / "build" / "cocotb" / name,
    )


def test_spw_arty_loopback_dma_verilog():
    """The common example checks on the DMA build."""
    run_dma("spw_loopback_cocotb", "spw_arty_loopback_dma_verilog")


def test_spw_arty_dma_verilog():
    """DMA-specific checks: host map, packets, backpressure, STOP/RESET, faults."""
    run_dma("spw_loopback_dma_cocotb", "spw_arty_dma_verilog")


def test_spw_arty_loopback_verilog():
    test_dir = Path(__file__).resolve().parent
    run_icarus(
        top="spw_loopback_sim_top",
        test_module="spw_loopback_cocotb",
        verilog_sources=[*(ROOT / p for p in RTL), test_dir / "axil_stall_shim.v",
                         test_dir / "spw_loopback_sim_top.v"],
        test_dir=test_dir,
        build_dir=ROOT / "build" / "cocotb" / "spw_arty_loopback_verilog",
    )


@pytest.mark.parametrize("stall", STALL_CYCLES)
def test_spw_arty_loopback_stall_verilog(stall):
    test_dir = Path(__file__).resolve().parent
    run_icarus(
        top="spw_loopback_sim_top",
        test_module="spw_loopback_stall_cocotb",
        verilog_sources=[*(ROOT / p for p in RTL), test_dir / "axil_stall_shim.v",
                         test_dir / "spw_loopback_sim_top.v"],
        parameters={"STALL": stall},
        test_dir=test_dir,
        build_dir=ROOT / "build" / "cocotb" / f"spw_arty_loopback_stall{stall}_verilog",
    )


@pytest.mark.parametrize("fault", AXIL_FAULTS)
def test_spw_arty_loopback_resp_verilog(fault):
    test_dir = Path(__file__).resolve().parent
    run_icarus(
        top="spw_loopback_sim_top",
        test_module="spw_loopback_resp_cocotb",
        verilog_sources=[*(ROOT / p for p in RTL), test_dir / "axil_stall_shim.v",
                         test_dir / "spw_loopback_sim_top.v"],
        parameters=AXIL_FAULTS[fault],
        extra_env={"SPW_AXIL_FAULT": fault},
        test_dir=test_dir,
        build_dir=ROOT / "build" / "cocotb" / f"spw_arty_loopback_resp_{fault}_verilog",
    )


def test_spw_arty_disconnect_gap_verilog():
    test_dir = Path(__file__).resolve().parent
    axidmazero_gen.generate_headers()   # the Verilog top's DMA (spw_loopback_dma)
    run_icarus(
        top="spw_arty_a7100t_top",
        test_module="spw_arty_disconnect_cocotb",
        verilog_sources=[
            *(ROOT / p for p in RTL),
            *axidmazero_gen.dma_sources(),
            test_dir.parent / "rtl" / "spw_arty_a7100t_top.v",
            *(FCAPZ / "rtl" / f"{name}.v" for name in FCAPZ_XILINX7_RTL),
            FCAPZ / "sim" / "bscane2_stub.v",
            FCAPZ / "sim" / "xpm_fifo_async_stub.v",
        ],
        include_dirs=(FCAPZ / "rtl", *axidmazero_gen.include_dirs()),
        parameters={"LOOPBACK_INTERNAL": 0},
        test_dir=test_dir,
        build_dir=ROOT / "build" / "cocotb" / "spw_arty_disconnect_verilog",
    )


@pytest.mark.skipif(
    os.environ.get("SPW_RUN_VHDL_COCOTB") != "1",
    reason="VHDL cocotb tests are enabled by build.py test --hdl vhdl/all",
)
def test_spw_arty_loopback_vhdl():
    test_dir = Path(__file__).resolve().parent
    run_ghdl(
        top="spw_loopback_sim_top",
        test_module="spw_loopback_cocotb",
        vhdl_sources=[ROOT / p for p in VHDL_RTL],
        test_dir=test_dir,
        build_dir=ROOT / "build" / "cocotb" / "spw_arty_loopback_vhdl",
    )


@pytest.mark.skipif(
    os.environ.get("SPW_RUN_VHDL_COCOTB") != "1",
    reason="VHDL cocotb tests are enabled by build.py test --hdl vhdl/all",
)
@pytest.mark.parametrize("stall", STALL_CYCLES)
def test_spw_arty_loopback_stall_vhdl(stall):
    test_dir = Path(__file__).resolve().parent
    run_ghdl(
        top="spw_loopback_sim_top",
        test_module="spw_loopback_stall_cocotb",
        vhdl_sources=[ROOT / p for p in VHDL_RTL],
        generics={"STALL": stall},
        test_dir=test_dir,
        build_dir=ROOT / "build" / "cocotb" / f"spw_arty_loopback_stall{stall}_vhdl",
    )


@pytest.mark.skipif(
    os.environ.get("SPW_RUN_VHDL_COCOTB") != "1",
    reason="VHDL cocotb tests are enabled by build.py test --hdl vhdl/all",
)
@pytest.mark.parametrize("fault", AXIL_FAULTS)
def test_spw_arty_loopback_resp_vhdl(fault):
    test_dir = Path(__file__).resolve().parent
    run_ghdl(
        top="spw_loopback_sim_top",
        test_module="spw_loopback_resp_cocotb",
        vhdl_sources=[ROOT / p for p in VHDL_RTL],
        generics=AXIL_FAULTS[fault],
        extra_env={"SPW_AXIL_FAULT": fault},
        test_dir=test_dir,
        build_dir=ROOT / "build" / "cocotb" / f"spw_arty_loopback_resp_{fault}_vhdl",
    )
