# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Leonardo Capossio - bard0 design
# Author: Leonardo Capossio - bard0 design - hello@bard0.com
"""Loopback engine against AXI-Lite error responses (spw_loopback_sim_top with
tb/axil_stall_shim error injection).

The shim answers one engine transfer with SLVERR (a failed read also returns
0xDEADBEEF). The scenario comes from SPW_AXIL_FAULT, which the runner sets
together with the matching ERR_* generics:

- id, ver, ctrl: the CORE_ID read, the VERSION read or the CONTROL=6 write of
  the first bring-up fails. STATUS[7] (axil_err) must rise, bring-up must not
  complete, the self-check must not start, and the poison must not reach
  SPW_COREID / SPW_VERSION. A soft reset must then bring the link up cleanly.
- stat, tcrx: a STATUS poll or a TIMECODE_RX mirror read after bring-up
  fails. STATUS[7] must rise while bringup_done stays set, the engine's copy
  must keep a good value, and the self-check must still pass. A soft reset
  clears the flag.
"""

import os

import cocotb
from cocotb.triggers import RisingEdge

from spw_loopback_cocotb import (
    CTRL, CTRL_SELFTEST_EN, CTRL_SOFT_RESET, PKTCOUNT, SPW_COREID, SPW_STATUS,
    SPW_VERSION, ST_AXIL_ERR, ST_BRINGUP_DONE, ST_LINK_RUNNING, ST_SELFTEST_BUSY,
    ST_SELFTEST_DONE, ST_SELFTEST_PASS, STATUS, axi_read, axi_write, poll_until,
)
from spw_loopback_stall_cocotb import CORE_ID, CORE_VERSION, check_identity, start

POISON = 0xDEADBEEF
FAULT = os.environ.get("SPW_AXIL_FAULT", "")


async def wait_clocks(dut, n):
    for _ in range(n):
        await RisingEdge(dut.clk)


def engine(dut):
    """The spw_loopback_axi instance. The Verilog spw_loopback_sim_top picks
    it in a generate branch (g_reg), or inside spw_loopback_dma (g_dma); the
    VHDL top instantiates it directly."""
    for path in (("g_reg", "u_engine"), ("g_dma", "u_engine", "u_engine"), ("u_engine",)):
        obj = dut
        try:
            for name in path:
                obj = getattr(obj, name)
        except AttributeError:
            continue
        return obj
    raise AttributeError("spw_loopback_axi instance not found under the sim top")


class PoisonWatch:
    """Watches the engine's copies of the core registers every clock. The host
    cannot see a STATUS or TIMECODE_RX copy that held the poison for one poll
    cycle before the next poll overwrote it, so check the registers directly."""

    REGS = ("spw_coreid_r", "spw_version_r", "spw_status_r", "spw_tc_rx_r")

    def __init__(self, dut):
        self.eng = engine(dut)
        self.seen = []

    async def run(self):
        while True:
            await RisingEdge(self.eng.clk)
            for name in self.REGS:
                val = getattr(self.eng, name).value
                if val.is_resolvable and int(val) == POISON and name not in self.seen:
                    self.seen.append(name)

    def check(self):
        assert not self.seen, f"failed read data was captured in {self.seen}"


async def recover(dut, mon):
    """Soft reset: the flag clears, bring-up completes with the right identity
    and the self-check passes."""
    n = len(mon.crst)
    await axi_write(dut, CTRL, CTRL_SELFTEST_EN | CTRL_SOFT_RESET)
    # the restart is deferred to the next idle point: wait for it before
    # trusting bringup_done (it can still be set from before the reset)
    for _ in range(4000):
        if len(mon.crst) > n:
            break
        await RisingEdge(dut.clk)
    assert len(mon.crst) == n + 1, f"soft reset did not re-run bring-up: {mon.state()}"
    await poll_until(dut, STATUS, ST_BRINGUP_DONE)
    st = await axi_read(dut, STATUS)
    assert not st & ST_AXIL_ERR, f"axil_err still set after soft reset (STATUS={st:#x})"
    await check_identity(dut)
    st = await poll_until(dut, STATUS, ST_SELFTEST_DONE)
    assert st & ST_SELFTEST_PASS, f"self-check after recovery failed (STATUS={st:#x})"
    assert not st & ST_AXIL_ERR, f"axil_err set after recovery (STATUS={st:#x})"


@cocotb.test()
async def test_error_response(dut):
    """One SLVERR response from spw_axi_top is flagged, never cached, and
    (before bring-up completes) holds bring-up back until a soft reset."""
    assert FAULT in ("id", "ver", "ctrl", "stat", "tcrx"), f"SPW_AXIL_FAULT={FAULT!r}"
    mon = await start(dut)
    watch = PoisonWatch(dut)
    cocotb.start_soon(watch.run())
    st = await poll_until(dut, STATUS, ST_AXIL_ERR)

    if FAULT in ("stat", "tcrx"):
        # The fault lands after bring-up: only the flag records it.
        assert st & ST_BRINGUP_DONE, f"bring-up undone by a late fault (STATUS={st:#x})"
        st = await poll_until(dut, STATUS, ST_SELFTEST_DONE)
        assert st & ST_SELFTEST_PASS, f"self-check failed (STATUS={st:#x})"
        assert st & ST_AXIL_ERR, f"axil_err not sticky (STATUS={st:#x})"
        spw_st = await axi_read(dut, SPW_STATUS)
        assert spw_st != POISON, "failed STATUS read was cached"
        assert spw_st & 0x4, f"SPW_STATUS {spw_st:#010x} does not show the link running"
    else:
        # Bring-up is held: give it far longer than a normal bring-up and link
        # start, then check nothing moved on.
        await poll_until(dut, STATUS, ST_LINK_RUNNING)
        await wait_clocks(dut, 20000)
        st = await axi_read(dut, STATUS)
        assert not st & ST_BRINGUP_DONE, f"bring-up completed despite the fault (STATUS={st:#x})"
        assert not st & (ST_SELFTEST_BUSY | ST_SELFTEST_DONE), (
            f"self-check started despite the fault (STATUS={st:#x})")
        assert st & ST_AXIL_ERR, f"axil_err not sticky (STATUS={st:#x})"
        pkts = await axi_read(dut, PKTCOUNT)
        assert pkts == 0, f"PKTCOUNT={pkts} while bring-up is held"
        coreid = await axi_read(dut, SPW_COREID)
        version = await axi_read(dut, SPW_VERSION)
        # A failed read keeps the previous (reset) value; a good one is captured.
        assert coreid == (0 if FAULT == "id" else CORE_ID), f"SPW_COREID {coreid:#010x}"
        assert version == (0 if FAULT == "ver" else CORE_VERSION), (
            f"SPW_VERSION {version:#010x}")
        # the failed transfer did happen, once, in its normal place
        assert len(mon.crst) == 1, f"{len(mon.crst)} bring-ups before the soft reset"

    await recover(dut, mon)
    mon.check()
    watch.check()
    # the bring-up after the soft reset ran the normal sequence with good data
    assert mon.check_bringups(skip=1) == 1
    dut._log.info(f"error response '{FAULT}' ok: flagged, not cached, recovered by "
                  f"soft reset ({len(mon.log)} transfers)")
