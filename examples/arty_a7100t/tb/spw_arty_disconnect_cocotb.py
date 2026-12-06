# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Leonardo Capossio - bard0 design
# Author: Leonardo Capossio - bard0 design - hello@bard0.com

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, First, Timer, ValueChange, with_timeout
from cocotb.utils import get_sim_time

from tests.cocotb.spw_axi_top.spw_axi_top_line_cocotb import SpaceWireLineDriver


@cocotb.parametrize(gap_ns=(170, 700))
async def test_arty_receiver_keeps_link_running(dut, gap_ns):
    """Drive a 10 Mbit/s peer through the Arty example's external D/S pins."""
    dut.btn.value = 1
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    peer = SpaceWireLineDriver(dut.spw_di_pin, dut.spw_si_pin, 10_000_000)
    peer.reset()
    await ClockCycles(dut.clk, 8)
    dut.btn.value = 0
    await Timer(3, unit="ns")
    core = dut.u_spw
    for _ in range(100):
        await peer.null()
        if int(core.connecting.value):
            break
    else:
        raise AssertionError("Arty link did not enter Connecting")

    for _ in range(8):
        await peer.fct()
        if int(core.running.value):
            break
    else:
        raise AssertionError("Arty link did not enter Run")

    await peer.null()
    bit_ns = peer.bit_period_ps // 1000
    # The line driver waits one bit period after the final edge of the NULL.
    last_edge_ns = get_sim_time(unit="ns") - bit_ns

    async def resume_nulls():
        await Timer(gap_ns - bit_ns, unit="ns")
        await peer.null_stream()

    cocotb.start_soon(resume_nulls())
    await with_timeout(First(ValueChange(peer.data), ValueChange(peer.strobe)), 1000, "ns")
    assert get_sim_time(unit="ns") - last_edge_ns == gap_ns
    await Timer(1000, unit="ns")
    assert int(core.running.value) == 1, f"Arty link left Run after a {gap_ns} ns D/S gap"
