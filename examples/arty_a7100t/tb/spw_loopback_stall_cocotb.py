# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Leonardo Capossio - bard0 design
# Author: Leonardo Capossio - bard0 design - hello@bard0.com
"""Loopback engine against a slow AXI-Lite slave (spw_loopback_sim_top, STALL > 0).

tb/axil_stall_shim delays every handshake between the engine and spw_axi_top.
A monitor on the engine side checks the AXI-Lite rules a master must keep
under such a slave (VALID and payload held until the handshake, one
transaction in flight per direction) and logs every completed transfer. The
tests then check that:

- bring-up still reads CORE_ID then VERSION exactly once each, and the self-check
  and time-code paths still work;
- a soft reset at any point of bring-up or of the STATUS poll loop restarts
  bring-up from an idle bus, so no stale read or write leaks into it and
  SPW_COREID / SPW_VERSION always hold the right values.
"""

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, ReadOnly

from spw_loopback_cocotb import (
    CTRL, CTRL_SELFTEST_EN, CTRL_SOFT_RESET, ERRCOUNT, EXAMPLE_VER, PKTCOUNT, SPW_COREID,
    SPW_VERSION, ST_BRINGUP_DONE, ST_LINK_RUNNING, ST_SELFTEST_DONE,
    ST_SELFTEST_PASS, STATUS, SELFTEST_PKTS, TIMECODE, axi_read, axi_write,
    poll_timecode, poll_until, reset,
)

# spw_axi_top register offsets the engine uses during bring-up
CORE_CONTROL  = 0x08
CORE_TXDIVCNT = 0x10
CORE_STATUS   = 0x0C
CORE_ID_REG   = 0x00
CORE_VER_REG  = 0x04
CORE_ID       = 0x53505752
CORE_VERSION  = 0x00010001


class AxilMonitor:
    """Engine-side AXI-Lite checker and transfer log (cs_* nets of the sim top)."""

    def __init__(self, dut):
        self.dut = dut
        self.log = []            # ("R"|"W", addr, data) in completion order
        self.crst = []           # log index of each core-reset (CONTROL=1) write
        self.errors = []
        self.ar_out = 0          # accepted reads awaiting their R
        self.ar_addr = None
        self.aw_q = []           # accepted write addresses awaiting B
        self.w_q = []            # accepted write data awaiting B

    def fail(self, msg):
        if len(self.errors) < 20:
            self.errors.append(f"{cocotb.utils.get_sim_time('ns'):.0f} ns: {msg}")

    def state(self):
        """Outstanding transfers and the live handshake nets, for a hang report."""
        nets = " ".join(f"{n}={int(getattr(self.dut, 'cs_' + n).value)}" for n in (
            "arvalid", "arready", "rvalid", "rready", "awvalid", "awready",
            "wvalid", "wready", "bvalid", "bready"))
        return (f"reads outstanding={self.ar_out} AW queued={self.aw_q} "
                f"W queued={self.w_q}; {nets}")

    def check(self):
        assert not self.errors, "AXI-Lite master violations:\n" + "\n".join(self.errors)

    async def run(self):
        d = self.dut
        prev = None
        while True:
            await RisingEdge(d.clk)
            await ReadOnly()
            if d.rst.value == 1:
                prev = None
                self.ar_out = 0
                self.aw_q.clear()
                self.w_q.clear()
                continue
            s = {n: int(getattr(d, "cs_" + n).value) for n in (
                "arvalid", "arready", "araddr", "rvalid", "rready", "rdata",
                "awvalid", "awready", "awaddr", "wvalid", "wready", "wdata",
                "bvalid", "bready")}
            if prev is not None:
                # A request that was not accepted must stay, unchanged.
                if prev["arvalid"] and not prev["arready"]:
                    if not s["arvalid"] or s["araddr"] != prev["araddr"]:
                        self.fail(f"AR {prev['araddr']:#04x} withdrawn or changed before ARREADY")
                if prev["awvalid"] and not prev["awready"]:
                    if not s["awvalid"] or s["awaddr"] != prev["awaddr"]:
                        self.fail(f"AW {prev['awaddr']:#04x} withdrawn or changed before AWREADY")
                if prev["wvalid"] and not prev["wready"]:
                    if not s["wvalid"] or s["wdata"] != prev["wdata"]:
                        self.fail(f"W {prev['wdata']:#010x} withdrawn or changed before WREADY")
            # One transfer in flight per direction: no new request while the
            # previous one still waits for its response (a master that does so
            # can deadlock a slave that holds BVALID/RVALID until consumed).
            if s["arvalid"] and self.ar_out:
                self.fail(f"AR {s['araddr']:#04x} raised while a read awaits its R")
            if s["awvalid"] and self.aw_q:
                self.fail(f"AW {s['awaddr']:#04x} raised while a write awaits its B")
            if s["wvalid"] and self.w_q:
                self.fail(f"W {s['wdata']:#010x} raised while a write awaits its B")
            # Handshakes that complete at the coming edge.
            if s["rvalid"] and s["rready"]:
                if self.ar_out != 1:
                    self.fail(f"R handshake with {self.ar_out} reads outstanding")
                else:
                    self.log.append(("R", self.ar_addr, s["rdata"]))
                self.ar_out = max(0, self.ar_out - 1)
            if s["arvalid"] and s["arready"]:
                if self.ar_out != 0:
                    self.fail(f"AR {s['araddr']:#04x} accepted with a read still outstanding")
                self.ar_out += 1
                self.ar_addr = s["araddr"]
            if s["awvalid"] and s["awready"]:
                if self.aw_q:
                    self.fail(f"AW {s['awaddr']:#04x} accepted with a write still outstanding")
                self.aw_q.append(s["awaddr"])
            if s["wvalid"] and s["wready"]:
                if self.w_q:
                    self.fail("W accepted with a write still outstanding")
                self.w_q.append(s["wdata"])
            if s["bvalid"] and s["bready"]:
                if not (self.aw_q and self.w_q):
                    self.fail("B handshake without an accepted AW and W")
                else:
                    addr, data = self.aw_q.pop(0), self.w_q.pop(0)
                    if addr == CORE_CONTROL and data == 1:
                        # bring-up starts from an idle read channel
                        if self.ar_out or s["arvalid"]:
                            self.fail("core-reset write completed with a read pending")
                        self.crst.append(len(self.log))
                    self.log.append(("W", addr, data))
            prev = s

    def check_bringups(self, skip=0):
        """Every bring-up (from its core-reset write until the next one) runs the
        exact sequence: CONTROL=1, CONTROL=6, TXDIVCNT, read CORE_ID, read
        VERSION, and nothing slips in between. The first `skip` bring-ups are
        left out (an injected fault makes their data wrong on purpose)."""
        bounds = self.crst + [len(self.log)]
        complete = 0
        for i, start in enumerate(self.crst):
            if i < skip:
                continue
            seg = self.log[start:bounds[i + 1]]
            want = [("W", CORE_CONTROL), ("W", CORE_CONTROL), ("W", CORE_TXDIVCNT),
                    ("R", CORE_ID_REG), ("R", CORE_VER_REG)]
            got = [(k, a) for k, a, _ in seg[:len(want)]]
            assert got == want[:len(got)], (
                f"bring-up {i}: transfer sequence {got} (expected {want})")
            if len(got) == len(want):
                assert seg[1][2] == 6, f"bring-up {i}: CONTROL write {seg[1][2]:#x}"
                assert seg[3][2] == CORE_ID, f"bring-up {i}: CORE_ID read {seg[3][2]:#010x}"
                assert seg[4][2] == CORE_VERSION, f"bring-up {i}: VERSION read {seg[4][2]:#010x}"
                # the only later reads are STATUS polls and TIMECODE_RX mirrors
                bad = [t for t in seg[5:] if t[0] == "R" and t[1] in (CORE_ID_REG, CORE_VER_REG)]
                assert not bad, f"bring-up {i}: extra identity read {bad}"
                complete += 1
        return complete


async def start(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    mon = AxilMonitor(dut)
    cocotb.start_soon(mon.run())
    await reset(dut)
    return mon


async def check_identity(dut):
    coreid = await axi_read(dut, SPW_COREID)
    version = await axi_read(dut, SPW_VERSION)
    assert coreid == CORE_ID, f"SPW_COREID {coreid:#010x}"
    assert version == CORE_VERSION, f"SPW_VERSION {version:#010x}"


@cocotb.test()
async def test_stalled_bringup(dut):
    """Bring-up, self-check and time-codes through a slave that stalls every
    handshake: CORE_ID and VERSION are each read exactly once, in order."""
    mon = await start(dut)
    ver = await axi_read(dut, EXAMPLE_VER)
    assert (ver >> 8) == 0x000101, f"example version mismatch {ver:#010x}"

    await poll_until(dut, STATUS, ST_BRINGUP_DONE)
    await check_identity(dut)
    st = await poll_until(dut, STATUS, ST_SELFTEST_DONE)
    assert st & ST_LINK_RUNNING, f"link not running (STATUS={st:#x})"
    assert st & ST_SELFTEST_PASS, f"self-check did not pass (STATUS={st:#x})"
    pkts = await axi_read(dut, PKTCOUNT)
    assert pkts == SELFTEST_PKTS, f"PKTCOUNT={pkts}"

    await axi_write(dut, CTRL, 0x0)
    for tc in (0x95, 0x2A):
        await axi_write(dut, TIMECODE, tc)
        val = await poll_timecode(dut, tc)
        assert (val & 0xFF) == tc, f"time-code {val:#010x} (sent {tc:#04x})"

    mon.check()
    assert len(mon.crst) == 1, f"{len(mon.crst)} bring-ups (expected 1)"
    assert mon.check_bringups() == 1
    dut._log.info(f"stalled bring-up ok: {len(mon.log)} transfers, self-check "
                  f"{pkts} packets, time-codes looped back")


async def soft_reset_at(dut, mon, ref_event, delay):
    """Wait for ref_event, then `delay` clocks, then request a soft reset and
    wait for the bring-up it causes."""
    await ref_event()
    for _ in range(delay):
        await RisingEdge(dut.clk)
    n = len(mon.crst)
    await axi_write(dut, CTRL, CTRL_SELFTEST_EN | CTRL_SOFT_RESET)
    for _ in range(4000):
        await RisingEdge(dut.clk)
        if len(mon.crst) > n:
            return
    mon.check()  # a protocol violation is the likelier cause: report it first
    raise TimeoutError(f"soft reset (delay {delay}) never restarted bring-up: "
                       f"{mon.state()}")


@cocotb.test()
async def test_soft_reset_every_phase(dut):
    """Soft reset requested at every clock offset across bring-up (core-reset,
    CONTROL and TXDIVCNT writes, CORE_ID and VERSION reads) and across the
    STATUS / TIMECODE_RX poll loop. Each restart must begin from an idle bus,
    and every bring-up must read CORE_ID and VERSION cleanly."""
    mon = await start(dut)
    await poll_until(dut, STATUS, ST_BRINGUP_DONE)

    async def after_crst():
        n = len(mon.crst)
        while len(mon.crst) == n:
            await RisingEdge(dut.clk)

    async def after_status_ar():
        # an engine STATUS read request has just been raised
        while True:
            await RisingEdge(dut.clk)
            await ReadOnly()
            if dut.cs_arvalid.value == 1 and int(dut.cs_araddr.value) == CORE_STATUS:
                break
        await RisingEdge(dut.clk)

    resets = 0
    # Back-to-back: each soft reset lands `delay` clocks into the bring-up the
    # previous one started, sweeping every bring-up phase.
    n0 = len(mon.crst)
    await axi_write(dut, CTRL, CTRL_SELFTEST_EN | CTRL_SOFT_RESET)
    resets += 1
    while len(mon.crst) == n0:
        await RisingEdge(dut.clk)
    for delay in range(0, 72):
        await soft_reset_at(dut, mon, lambda: RisingEdge(dut.clk), delay)
        resets += 1
    # Steady state: offsets across a STATUS / TIMECODE_RX poll cycle.
    for delay in range(0, 24):
        await poll_until(dut, STATUS, ST_BRINGUP_DONE)
        await soft_reset_at(dut, mon, after_status_ar, delay)
        resets += 1

    await poll_until(dut, STATUS, ST_BRINGUP_DONE)
    await poll_until(dut, STATUS, ST_LINK_RUNNING)
    await check_identity(dut)
    # the self-check run the soft resets kept interrupting finishes cleanly
    st = await poll_until(dut, STATUS, ST_SELFTEST_DONE)
    assert st & ST_SELFTEST_PASS, f"self-check after the sweep failed (STATUS={st:#x})"
    errs = await axi_read(dut, ERRCOUNT)
    assert errs == 0, f"ERRCOUNT={errs} after the soft-reset sweep"
    mon.check()
    assert len(mon.crst) == resets + 1, (
        f"{len(mon.crst)} bring-ups for {resets} soft resets + power-on")
    done = mon.check_bringups()
    dut._log.info(f"soft reset every phase ok: {resets} soft resets, {done} complete "
                  f"bring-ups, {len(mon.log)} transfers, no AXI-Lite violation")
