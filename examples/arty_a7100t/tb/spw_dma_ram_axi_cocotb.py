# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Leonardo Capossio - bard0 design
# Author: Leonardo Capossio - bard0 design - hello@bard0.com
"""The DMA buffer RAM's AXI4 slave (spw_dma_ram_axi.v) on its own.

AXI forbids combinational paths from a slave's inputs to its outputs: WREADY
must not follow WVALID or RREADY within a clock. A read burst must also make
progress while a write burst has its AW accepted but no W data yet, and
concurrent read and write bursts with random gaps must move the right data,
with DECERR for beats outside the memory.
"""

import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, ReadOnly, RisingEdge, Timer

BASE = 0x1000_0000
WORDS = 64                     # AW = 6 in spw_dma_ram_axi_tb
OKAY, DECERR = 0, 3


async def start(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    for sig in ("s_axi_awvalid", "s_axi_wvalid", "s_axi_bready", "s_axi_arvalid",
                "s_axi_rready", "s_axi_awaddr", "s_axi_awlen", "s_axi_wdata",
                "s_axi_wstrb", "s_axi_wlast", "s_axi_araddr", "s_axi_arlen"):
        getattr(dut, sig).value = 0
    dut.rst.value = 1
    for _ in range(4):
        await RisingEdge(dut.clk)
    dut.rst.value = 0
    await RisingEdge(dut.clk)


async def aw(dut, addr, n):
    dut.s_axi_awaddr.value = addr
    dut.s_axi_awlen.value = n - 1
    dut.s_axi_awvalid.value = 1
    while True:
        await ReadOnly()
        hs = dut.s_axi_awready.value == 1
        await RisingEdge(dut.clk)
        if hs:
            dut.s_axi_awvalid.value = 0
            return


async def ar(dut, addr, n):
    dut.s_axi_araddr.value = addr
    dut.s_axi_arlen.value = n - 1
    dut.s_axi_arvalid.value = 1
    while True:
        await ReadOnly()
        hs = dut.s_axi_arready.value == 1
        await RisingEdge(dut.clk)
        if hs:
            dut.s_axi_arvalid.value = 0
            return


async def w_beats(dut, words, gap=0.0, rng=None):
    """W beats of one burst, with random idle clocks between them; then B."""
    for i, word in enumerate(words):
        while rng is not None and rng.random() < gap:
            dut.s_axi_wvalid.value = 0
            await RisingEdge(dut.clk)
        dut.s_axi_wdata.value = word
        dut.s_axi_wstrb.value = 0xF
        dut.s_axi_wlast.value = int(i == len(words) - 1)
        dut.s_axi_wvalid.value = 1
        while True:
            await ReadOnly()
            hs = dut.s_axi_wready.value == 1
            await RisingEdge(dut.clk)
            if hs:
                break
    dut.s_axi_wvalid.value = 0
    dut.s_axi_wlast.value = 0
    dut.s_axi_bready.value = 1
    while True:
        await ReadOnly()
        b = dut.s_axi_bvalid.value == 1
        resp = int(dut.s_axi_bresp.value) if b else None
        await RisingEdge(dut.clk)
        if b:
            dut.s_axi_bready.value = 0
            return resp


async def r_beats(dut, n, gap=0.0, rng=None):
    """R beats of one burst, RREADY dropped at random; returns (data, resp)."""
    data, resp = [], []
    while len(data) < n:
        dut.s_axi_rready.value = int(rng is None or rng.random() >= gap)
        await ReadOnly()
        hs = dut.s_axi_rvalid.value == 1 and dut.s_axi_rready.value == 1
        if hs:
            data.append(int(dut.s_axi_rdata.value))
            resp.append(int(dut.s_axi_rresp.value))
            last = dut.s_axi_rlast.value == 1
            assert last == (len(data) == n), f"RLAST on beat {len(data)} of {n}"
        await RisingEdge(dut.clk)
    dut.s_axi_rready.value = 0
    return data, resp


async def write(dut, addr, words, gap=0.0, rng=None):
    await aw(dut, addr, len(words))
    return await w_beats(dut, words, gap, rng)


async def read(dut, addr, n, gap=0.0, rng=None):
    await ar(dut, addr, n)
    return await r_beats(dut, n, gap, rng)


async def wready_follows(dut, sig):
    """Toggle one input between clock edges; True if WREADY moved with it."""
    await FallingEdge(dut.clk)
    old = int(sig.value)
    before = str(dut.s_axi_wready.value)
    sig.value = 1 - old
    await Timer(1, unit="ns")
    after = str(dut.s_axi_wready.value)
    sig.value = old
    await Timer(1, unit="ns")
    return before != after


async def wready_follows_rready(dut):
    """With WVALID high and an R beat stalled, toggle RREADY between clock
    edges; True if WREADY moved with it. WVALID is dropped again before the
    edge, so no W beat is taken."""
    await FallingEdge(dut.clk)
    dut.s_axi_wvalid.value = 1
    await Timer(1, unit="ns")
    before = str(dut.s_axi_wready.value)
    dut.s_axi_rready.value = 1
    await Timer(1, unit="ns")
    after = str(dut.s_axi_wready.value)
    dut.s_axi_rready.value = 0
    dut.s_axi_wvalid.value = 0
    await Timer(1, unit="ns")
    return before != after


@cocotb.test()
async def test_wready_not_combinational(dut):
    """WREADY does not follow WVALID or RREADY within a clock, with a write
    burst alone and with a read burst active alongside it."""
    await start(dut)
    assert await write(dut, BASE + 0x40, [9, 10, 11, 12]) == OKAY
    await aw(dut, BASE, 4)                       # write burst open, no W yet
    for _ in range(3):
        assert not await wready_follows(dut, dut.s_axi_wvalid), "WVALID -> WREADY path"
    await ar(dut, BASE + 0x40, 4)                # read burst open too
    for _ in range(6):
        assert not await wready_follows(dut, dut.s_axi_wvalid), "WVALID -> WREADY path"
        assert not await wready_follows(dut, dut.s_axi_rready), "RREADY -> WREADY path"
    assert await r_beats(dut, 4) == ([9, 10, 11, 12], [OKAY] * 4)
    assert await w_beats(dut, [1, 2, 3, 4]) == OKAY
    data, resp = await read(dut, BASE, 4)
    assert data == [1, 2, 3, 4] and resp == [OKAY] * 4, f"{data} {resp}"


@cocotb.test()
async def test_wready_not_combinational_rready(dut):
    """WREADY does not follow RREADY with WVALID high and an R beat stalled.
    Between probes one W beat is offered and held until it is taken (RREADY
    high meanwhile), and the probes fall on both arbitration slots."""
    await start(dut)
    assert await write(dut, BASE + 0x40, list(range(16))) == OKAY
    await aw(dut, BASE, 16)
    await ar(dut, BASE + 0x40, 16)
    slots = set()
    for i in range(8):
        for _ in range(40):                      # an R beat waits (RREADY low)
            await RisingEdge(dut.clk)
            if dut.s_axi_rvalid.value == 1:
                break
        else:
            raise AssertionError(f"probe {i}: no R beat stalled")
        await ClockCycles(dut.clk, i % 2)        # alternate the slot probed
        assert not await wready_follows_rready(dut), \
            f"RREADY -> WREADY path (WVALID high, R stalled), probe {i}"
        slot = getattr(dut.u_axi, "rd_slot", None)  # no clock edge since the probe
        slots.add(None if slot is None else int(slot.value))
        await FallingEdge(dut.clk)               # one W beat, held until taken
        dut.s_axi_wdata.value = i
        dut.s_axi_wstrb.value = 0xF
        dut.s_axi_wvalid.value = 1
        dut.s_axi_rready.value = 1
        for _ in range(20):
            await ReadOnly()                     # WREADY for the coming edge
            taken = dut.s_axi_wready.value == 1
            await RisingEdge(dut.clk)
            await FallingEdge(dut.clk)
            if taken:
                break
        else:
            raise AssertionError(f"W beat {i} never taken")
        dut.s_axi_wvalid.value = 0
        dut.s_axi_rready.value = 0
    assert slots == {0, 1}, f"probes fell on slots {slots} only"


@cocotb.test()
async def test_read_while_w_withheld(dut):
    """A read burst completes while a write burst waits for its W data."""
    await start(dut)
    assert await write(dut, BASE + 0x80, [0x11, 0x22, 0x33, 0x44]) == OKAY
    await aw(dut, BASE, 4)                       # AW taken, W held back
    await ar(dut, BASE + 0x80, 4)
    done = []

    async def reader():
        done.append(await r_beats(dut, 4))
    cocotb.start_soon(reader())
    for _ in range(40):
        await RisingEdge(dut.clk)
        if done:
            break
    assert done, "read burst stalled behind a write burst waiting for W"
    assert done[0] == ([0x11, 0x22, 0x33, 0x44], [OKAY] * 4), f"read {done[0]}"
    assert await w_beats(dut, [5, 6, 7, 8]) == OKAY
    data, _ = await read(dut, BASE, 4)
    assert data == [5, 6, 7, 8], f"write after the read {data}"


@cocotb.test()
async def test_concurrent_bursts(dut):
    """Concurrent write and read bursts with random gaps move the right data;
    beats past the memory answer DECERR (writes dropped, reads 0)."""
    await start(dut)
    rng = random.Random(7)
    mem = {}
    for a in range(0, WORDS, 16):                # define every word first
        words = [rng.getrandbits(32) for _ in range(16)]
        assert await write(dut, BASE + 4 * a, words) == OKAY
        mem.update({a + i: v for i, v in enumerate(words)})
    for rnd in range(12):
        n = rng.randint(1, 16)
        wa = rng.randrange(16, WORDS - n + 1)
        ra = rng.randrange(0, 16 - min(n, 16) + 1)
        words = [rng.getrandbits(32) for _ in range(n)]
        results = {}

        async def writer():
            results["b"] = await write(dut, BASE + 4 * wa, words, 0.3, rng)

        async def reader():
            results["r"] = await read(dut, BASE + 4 * ra, n, 0.3, rng)
        tw = cocotb.start_soon(writer())
        tr = cocotb.start_soon(reader())
        await tw
        await tr
        assert results["b"] == OKAY, f"round {rnd}: BRESP {results['b']}"
        data, resp = results["r"]
        assert data == [mem[ra + i] for i in range(n)] and resp == [OKAY] * n, \
            f"round {rnd}: read {data} {resp}"
        mem.update({wa + i: v for i, v in enumerate(words)})
    data, _ = await read(dut, BASE + 4 * 16, WORDS - 16)
    assert data == [mem[16 + i] for i in range(WORDS - 16)], "write data"
    # The last two beats fall outside the memory.
    assert await write(dut, BASE + 4 * (WORDS - 2), [0xA, 0xB, 0xC, 0xD]) == DECERR
    data, resp = await read(dut, BASE + 4 * (WORDS - 2), 4)
    assert data == [0xA, 0xB, 0, 0] and resp == [OKAY, OKAY, DECERR, DECERR], f"{data} {resp}"
