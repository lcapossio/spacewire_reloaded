# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Leonardo Capossio - bard0 design
# Author: Leonardo Capossio - bard0 design - hello@bard0.com
"""DMA build of the loopback example (spw_loopback_dma.v, HOST_DMA = 1).

Checks what the register build has no counterpart for: the host address map
(engine / axidmaZero Lite registers / buffer RAM / DECERR), RAM bursts and
byte strobes, packets of many sizes with EOP and EEP, RX backpressure with
no buffer posted, RX truncation, a STOP / RESET of RX in the middle of a
packet, switching between self-test and DMA modes, and DMA faults from a
buffer outside the RAM. A packet cut by a mode switch or a soft reset reaches
the DMA closed with an EEP, on both streams; the hardware host script's DMA
recovery (host_loopback_test.dma_init) is run on the simulated bus. Hold
monitors watch the RX stream to the DMA and the router's engine port in every
test. The common example checks (self-test, data-mover loopback, EEP) run on
this build from spw_loopback_cocotb.py.
"""

import collections
import random

import cocotb
from cocotb.clock import Clock
from cocotb.handle import Force, Release
from cocotb.task import bridge
from cocotb.triggers import (ClockCycles, FallingEdge, ReadOnly, ReadWrite, RisingEdge,
                             with_timeout)

from spw_dma_host import (
    CH_ADDR, CH_ERROR_INFO, CH_IRQ_STATUS, CH_LEN, CH_RESULT, CH_STATUS, DMA_RX, DMA_TX,
    EXAMPLE_CAPS, LITE_ID, LITE_INFO, LITE_VERSION, MEM, MEM_BYTES, Q_CONFIGURE,
    Q_ENABLE, Q_RESET, Q_STOP, RESP_DECERR, RESP_OKAY, RX_BUF, S_DISABLED, S_FAULT,
    S_QUIESCENT, S_RUNNING, ST_ABORTED, ST_BAD, ST_BUSY, ST_DONE_VALID, ST_RESYNC,
    ST_TRUNCATED, axi_read_burst, axi_write_burst, chan_cmd, dma_roundtrip,
    dma_rx_post, dma_rx_result, dma_start, dma_tx, dma_wait, load_host_script,
    mem_read, stall_tx, start_dma_monitors, wait_state,
)
from spw_loopback_cocotb import (
    BEAT_TLAST, BEAT_TUSER, CTRL, CTRL_SELFTEST_EN, CTRL_SELFTEST_LOOP, CTRL_SELFTEST_STRT,
    CTRL_SOFT_RESET,
    ERRCOUNT, PKTCOUNT, RXCOUNT, RXDATA, SCRATCH, ST_BRINGUP_DONE, ST_LINK_RUNNING,
    ST_SELFTEST_DONE, ST_SELFTEST_PASS, STATUS, TXCOUNT, TXDATA, SELFTEST_PKTS,
    axi_read, axi_write, poll_until, poll_until_clear, reset,
)

LITE_ID_AXDZ = 0x4158445A
IRQ_NORES = 1 << 4


async def start(dut, dma_mode=True):
    """Clock, reset, optionally take the data-mover (DMA) mode, wait for the link."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await reset(dut)
    start_dma_monitors(dut)
    if dma_mode:
        await axi_write(dut, CTRL, 0x0)
    await poll_until(dut, STATUS, ST_LINK_RUNNING)
    for _ in range(50):
        await RisingEdge(dut.clk)


def check_bytes(got, want, what):
    """Compare received bytes, naming the length and the first difference."""
    got = list(got)
    if got == want:
        return
    i = next((k for k, (a, b) in enumerate(zip(got, want)) if a != b), min(len(got), len(want)))
    raise AssertionError(f"{what}: {len(got)} bytes, expected {len(want)}; first difference "
                         f"at byte {i}: got {got[i:i + 4]} expected {want[i:i + 4]}")


async def read_resp(dut, addr):
    data, resp = await axi_read_burst(dut, addr, 1)
    return data[0], resp[0]


@cocotb.test()
async def test_dma_address_map(dut):
    """Host map: engine, Lite registers, RAM (bursts, strobes, edges), DECERR."""
    await start(dut)

    assert await axi_read(dut, EXAMPLE_CAPS) == 1, "EXAMPLE_CAPS should report the DMA"
    assert await axi_read(dut, LITE_ID) == LITE_ID_AXDZ, "Lite ID not at 0x0001_0000"
    ver = await axi_read(dut, LITE_VERSION)
    assert (ver >> 16) == 0x0008, f"Lite ABI should be 0.8 (TX_USER), got {ver:#010x}"
    info = await axi_read(dut, LITE_INFO)
    assert info & 1 == 0, f"LITE_INFO: expected the direct tier ({info:#010x})"
    assert info & (1 << 25), f"LITE_INFO: TX_USER not built ({info:#010x})"
    # A CSR burst: one AXI-Lite transfer per beat.
    data, resp = await axi_read_burst(dut, LITE_ID, 2)
    assert data == [LITE_ID_AXDZ, ver] and resp == [RESP_OKAY] * 2, f"CSR burst {data} {resp}"

    # The engine answers 0 above its map (no aliasing), and the register
    # data-mover is gone in this build.
    assert await axi_read(dut, 0x100) == 0, "engine 0x100 aliased"
    assert await axi_read(dut, 0xFFFC) == 0, "engine 0xFFFC aliased"
    txc = await axi_read(dut, TXCOUNT)
    await axi_write(dut, TXDATA, 0x155)
    for _ in range(200):
        await RisingEdge(dut.clk)
    assert await axi_read(dut, TXCOUNT) == txc, "TXDATA write sent a char in the DMA build"
    assert await axi_read(dut, RXDATA) == 0, "RXDATA should read 0 in the DMA build"

    # RAM: a burst, then byte strobes.
    words = [random.getrandbits(32) for _ in range(16)]
    assert await axi_write_burst(dut, MEM + 0x40, words) == RESP_OKAY
    data, resp = await axi_read_burst(dut, MEM + 0x40, 16)
    assert data == words and resp == [RESP_OKAY] * 16, "RAM burst readback mismatch"
    assert await axi_write_burst(dut, MEM + 0x40, [0xAABBCCDD], strb=0b0101) == RESP_OKAY
    want = (words[0] & 0xFF00FF00) | 0x00BB00DD
    assert await axi_read(dut, MEM + 0x40) == want, "RAM byte strobes not honoured"

    # RAM edges: last word OK, one past it DECERR; a burst across the end
    # answers per beat.
    last = MEM + MEM_BYTES - 4
    assert await axi_write_burst(dut, last, [0x12345678]) == RESP_OKAY
    assert await read_resp(dut, last) == (0x12345678, RESP_OKAY)
    assert await read_resp(dut, last + 4) == (0, RESP_DECERR), "read past RAM end"
    assert await axi_write_burst(dut, last + 4, [1]) == RESP_DECERR, "write past RAM end"
    data, resp = await axi_read_burst(dut, last, 2)
    assert resp == [RESP_OKAY, RESP_DECERR], f"burst across the RAM end: {resp}"
    assert await axi_write_burst(dut, last, [0xCAFEF00D, 2]) == RESP_DECERR
    assert await axi_read(dut, last) == 0xCAFEF00D, "in-range beat of a DECERR burst lost"
    # Unmapped space.
    for addr in (0x0002_0000, 0x2000_0000, MEM - 4, 0xFFFF_FFFC):
        assert await read_resp(dut, addr) == (0, RESP_DECERR), f"read {addr:#x}"
        assert await axi_write_burst(dut, addr, [3]) == RESP_DECERR, f"write {addr:#x}"
    dut._log.info("DMA host map ok: engine, Lite CSR, RAM bursts/strobes/edges, DECERR")


@cocotb.test()
async def test_dma_packet_sizes(dut):
    """Packets of many sizes, EOP and EEP, through TX DMA -> link -> RX DMA."""
    await start(dut)
    rng = random.Random(7)
    txc0 = await axi_read(dut, TXCOUNT)
    sent = 0
    for n, eep in ((0, False), (1, False), (0, True), (3, False), (4, True), (5, False),
                   (63, False), (64, True), (255, False), (511, False)):
        payload = [rng.randrange(256) for _ in range(n)]
        data, rx_st, tx_st = await dma_roundtrip(dut, payload, eep)
        check_bytes(data[:-1], payload, f"{n}-byte packet")
        assert data[-1] == int(eep), f"{n}-byte packet: marker {data[-1]:#x} eep={eep}"
        assert bool(rx_st & ST_BAD) == eep, f"{n}-byte packet: RX BAD={rx_st:#x} eep={eep}"
        assert not rx_st & (ST_TRUNCATED | ST_ABORTED), f"RX flags {rx_st:#x}"
        # RESULT_CLASS: 0 NONE, 1 BAD_FRAME (an EEP); TX is always NONE.
        assert (rx_st >> 24) == int(eep) and (tx_st >> 24) == 0, \
            f"result class RX {rx_st:#x} TX {tx_st:#x}"
        sent += n + 1
    assert await axi_read(dut, TXCOUNT) - txc0 == sent, "engine TXCOUNT != chars sent"
    assert await axi_read(dut, ERRCOUNT) == 0, "link errors"
    dut._log.info(f"DMA packets ok: 10 packets, {sent} chars incl. markers")


@cocotb.test()
async def test_dma_rx_backpressure(dut):
    """No RX buffer posted: packets wait in the link (flow control), none lost."""
    await start(dut)
    await dma_start(dut)
    first = list(range(40))
    second = [(7 * i + 3) & 0xFF for i in range(300)]
    await dma_tx(dut, first)
    await dma_wait(dut, DMA_TX)
    await dma_tx(dut, second, eep=True, addr=MEM + 0x800)
    await dma_wait(dut, DMA_TX)
    for _ in range(40000):   # both packets' time on the link several times over
        await RisingEdge(dut.clk)
    st = await axi_read(dut, DMA_RX + CH_STATUS)
    assert not st & (ST_BUSY | ST_DONE_VALID), f"RX moved with no buffer: {st:#x}"
    assert await axi_read(dut, DMA_RX + CH_IRQ_STATUS) & IRQ_NORES, "NORES not raised"

    await dma_rx_post(dut, 64)
    data, st = await dma_rx_result(dut)
    check_bytes(data, first + [0], "first packet")
    assert not st & ST_BAD, f"first packet STATUS {st:#x}"
    await dma_rx_post(dut, 512)
    data, st = await dma_rx_result(dut)
    check_bytes(data, second + [1], "second (EEP) packet")
    assert st & ST_BAD, f"second (EEP) packet STATUS {st:#x}"
    assert await axi_read(dut, ERRCOUNT) == 0, "link errors under backpressure"
    dut._log.info("RX backpressure ok: 2 packets held by flow control, delivered intact")


@cocotb.test()
async def test_dma_rx_truncated(dut):
    """A packet longer than the RX buffer: capacity written, TRUNCATED, no desync."""
    await start(dut)
    await dma_start(dut)
    payload = list(range(100, 120))
    await dma_rx_post(dut, 8)
    await dma_tx(dut, payload)
    await dma_wait(dut, DMA_TX)
    data, st = await dma_rx_result(dut)
    assert st & ST_TRUNCATED and len(data) == 8, f"STATUS {st:#x}, {len(data)} bytes"
    assert list(data) == payload[:8], "truncated packet head mismatch"
    data, rx_st, _ = await dma_roundtrip(dut, [0x5A, 0xA5])
    assert list(data) == [0x5A, 0xA5, 0] and not rx_st & ST_TRUNCATED, "packet after truncation"
    dut._log.info("RX truncation ok")


@cocotb.test()
async def test_dma_rx_stop_reset_mid_packet(dut):
    """STOP RX in the middle of a packet: ABORTED result with the head; the
    tail is discarded under RESYNC; RESET, re-enable, the next packet is whole."""
    await start(dut)
    await dma_start(dut)
    payload = [(i * 13) & 0xFF for i in range(400)]
    await dma_rx_post(dut, 1024)
    await dma_tx(dut, payload)
    await dma_wait(dut, DMA_TX)              # in the link FIFOs; ~1 us per char
    for _ in range(10000):                   # about 100 chars in
        await RisingEdge(dut.clk)
    await chan_cmd(dut, DMA_RX, Q_STOP)
    st = await wait_state(dut, DMA_RX, S_QUIESCENT)
    assert st & ST_DONE_VALID and st & ST_ABORTED, f"STOP mid-packet: STATUS {st:#x}"
    n = (await axi_read(dut, DMA_RX + CH_RESULT)) & 0xFFFF
    assert 0 < n < len(payload), f"aborted result of {n} bytes"
    assert list(await mem_read(dut, RX_BUF, n)) == payload[:n], "aborted head mismatch"
    await chan_cmd(dut, DMA_RX, Q_RESET)
    await wait_state(dut, DMA_RX, S_DISABLED)
    await chan_cmd(dut, DMA_RX, Q_CONFIGURE)
    await chan_cmd(dut, DMA_RX, Q_ENABLE)
    await wait_state(dut, DMA_RX, S_RUNNING)
    for _ in range(100000):                  # the tail drains through TLAST
        if not await axi_read(dut, DMA_RX + CH_STATUS) & ST_RESYNC:
            break
    else:
        raise TimeoutError("RESYNC never cleared")
    data, rx_st, _ = await dma_roundtrip(dut, [1, 2, 3, 4, 5])
    assert list(data) == [1, 2, 3, 4, 5, 0] and not rx_st & ST_ABORTED, f"after RESET {list(data)}"
    assert await axi_read(dut, ERRCOUNT) == 0, "link errors"
    dut._log.info(f"RX STOP/RESET mid-packet ok: {n} bytes aborted, tail discarded")


@cocotb.test()
async def test_dma_mode_switch(dut):
    """DMA traffic waits while the self-test owns the streams; the self-test
    still passes after DMA traffic."""
    await start(dut, dma_mode=False)
    st = await poll_until(dut, STATUS, ST_SELFTEST_DONE)
    assert st & ST_SELFTEST_PASS, f"self-test failed before DMA use ({st:#x})"
    await dma_start(dut)
    await dma_rx_post(dut, 64)
    await dma_tx(dut, [0x11, 0x22, 0x33])
    for _ in range(3000):
        await RisingEdge(dut.clk)
    st = await axi_read(dut, DMA_TX + CH_STATUS)
    assert st & ST_BUSY and not st & ST_DONE_VALID, f"TX moved in self-test mode: {st:#x}"

    await axi_write(dut, CTRL, 0x0)          # data-mover (DMA) mode
    await dma_wait(dut, DMA_TX)
    data, st = await dma_rx_result(dut)
    assert list(data) == [0x11, 0x22, 0x33, 0], f"packet after mode switch {list(data)}"

    await axi_write(dut, CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_STRT)
    await poll_until_clear(dut, STATUS, ST_SELFTEST_DONE)   # a new run started
    st = await poll_until(dut, STATUS, ST_SELFTEST_DONE)
    assert st & ST_SELFTEST_PASS, f"self-test failed after DMA use ({st:#x})"
    assert await axi_read(dut, PKTCOUNT) == SELFTEST_PKTS, "self-test run incomplete"
    assert await axi_read(dut, ERRCOUNT) == 0, "errors across mode switches"
    dut._log.info("mode switch ok: DMA held in self-test mode, self-test passes after")


@cocotb.test()
async def test_dma_fault_outside_ram(dut):
    """A buffer outside the RAM: DECERR faults the channel; RESET recovers it."""
    await start(dut)
    await dma_start(dut)

    # TX reads from unmapped space.
    await axi_write(dut, DMA_TX + CH_ADDR, 0x2000_0000)
    await axi_write(dut, DMA_TX + CH_LEN, 16)
    st = await wait_state(dut, DMA_TX, S_FAULT)
    info = await axi_read(dut, DMA_TX + CH_ERROR_INFO)
    assert info & 1 and (info >> 8) & 3 == RESP_DECERR, f"TX ERROR_INFO {info:#x}"
    txc = await axi_read(dut, TXCOUNT)
    await chan_cmd(dut, DMA_TX, Q_RESET)
    await wait_state(dut, DMA_TX, S_DISABLED)
    assert await axi_read(dut, TXCOUNT) == txc, "a faulted TX packet reached the link"

    # RX writes past the end of the RAM: the first word fits, the next does not.
    await dma_start(dut)
    await dma_rx_post(dut, 64, addr=MEM + MEM_BYTES - 4)
    await dma_tx(dut, list(range(32)))
    await dma_wait(dut, DMA_TX)
    st = await wait_state(dut, DMA_RX, S_FAULT, timeout=20000)
    info = await axi_read(dut, DMA_RX + CH_ERROR_INFO)
    assert info & 1 and (info >> 8) & 3 == RESP_DECERR, f"RX ERROR_INFO {info:#x}"
    for _ in range(100000):
        st = await axi_read(dut, DMA_RX + CH_STATUS)
        if st & (1 << 4):                     # MEM_QUIET
            break
    await chan_cmd(dut, DMA_RX, Q_RESET)
    await wait_state(dut, DMA_RX, S_DISABLED)

    await dma_start(dut)
    for _ in range(100000):                   # the faulted packet's tail drains
        if not await axi_read(dut, DMA_RX + CH_STATUS) & ST_RESYNC:
            break
    data, rx_st, _ = await dma_roundtrip(dut, [9, 8, 7])
    assert list(data) == [9, 8, 7, 0], f"packet after RX fault {list(data)}"
    dut._log.info("DMA faults ok: TX read and RX write DECERR, both channels recover")


def check_cut_head(data, st, payload, what, max_len=None, exact=None):
    """A packet cut by a mode switch or a soft reset: the head the RX side had
    captured (exact: that many bytes, the engine RX FIFO's RXCOUNT gain over
    a stall), then the EEP marker (0x01) with STATUS.BAD."""
    n = len(data) - 1
    assert st & ST_BAD and n >= 0 and data[-1] == 1, (
        f"{what}: expected the cut head closed with EEP, got {len(data)} bytes ending "
        f"{list(data[-4:])}, STATUS {st:#x}")
    assert not st & (ST_TRUNCATED | ST_ABORTED), f"{what}: STATUS {st:#x}"
    assert 0 < n < len(payload) and (max_len is None or n <= max_len), \
        f"{what}: cut head of {n} bytes"
    assert exact is None or n == exact, \
        f"{what}: cut head of {n} bytes, the engine RX FIFO held {exact}"
    check_bytes(data[:-1], payload[:n], f"{what} (head)")
    return n


async def selftest_run(dut):
    """Hand the streams to the self-test, run it once, check it passed."""
    await axi_write(dut, CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_STRT)
    await poll_until_clear(dut, STATUS, ST_SELFTEST_DONE)
    st = await poll_until(dut, STATUS, ST_SELFTEST_DONE)
    assert st & ST_SELFTEST_PASS, f"self-test failed after the cut ({st:#x})"


async def soft_reset(dut):
    """CTRL soft reset, staying in data-mover mode; wait for the link again."""
    await axi_write(dut, CTRL, CTRL_SOFT_RESET)
    await poll_until_clear(dut, STATUS, ST_BRINGUP_DONE)
    await poll_until(dut, STATUS, ST_BRINGUP_DONE)
    await poll_until(dut, STATUS, ST_LINK_RUNNING)


@cocotb.test()
async def test_dma_selftest_cuts_rx_packet(dut):
    """A packet half held in the engine RX FIFO (no RX buffer posted) when the
    self-test takes the streams: the DMA later gets its head closed with an
    EEP, the RX stream never withdraws a beat, and the next packet is whole."""
    await start(dut)
    await dma_start(dut)
    payload = [(7 * i + 1) & 0xFF for i in range(101)]
    rxc = await axi_read(dut, RXCOUNT)
    await dma_tx(dut, payload)
    await dma_wait(dut, DMA_TX)
    await ClockCycles(dut.clk, 20000)            # the packet crosses the link
    st = await axi_read(dut, DMA_RX + CH_STATUS)
    assert not st & (ST_BUSY | ST_DONE_VALID), f"RX moved with no buffer: {st:#x}"
    held = await axi_read(dut, RXCOUNT) - rxc    # bytes in the engine RX FIFO
    assert 0 < held < len(payload), f"engine RX FIFO holds {held} bytes"
    await selftest_run(dut)
    await axi_write(dut, CTRL, 0x0)
    await dma_rx_post(dut, 512)
    data, st = await dma_rx_result(dut, timeout=3000)
    n = check_cut_head(data, st, payload, "packet cut by the self-test", max_len=64,
                       exact=held)
    data, rx_st, _ = await dma_roundtrip(dut, [0x5A, 0xA5])
    assert list(data) == [0x5A, 0xA5, 0] and not rx_st & ST_BAD, f"next packet {list(data)}"
    dut._log.info(f"self-test cut ok: {n}-byte head + EEP, next packet whole")


@cocotb.test()
async def test_dma_selftest_cuts_tx_packet(dut):
    """A DMA TX packet stalled in the middle of the stream when the self-test
    takes the streams: the rest is taken and dropped, so the TX transfer
    completes and no tail turns into a packet later; the self-test passes."""
    await start(dut)
    await dma_start(dut)
    rxc = await axi_read(dut, RXCOUNT)
    payloads = await stall_tx(dut)
    held = await axi_read(dut, RXCOUNT) - rxc     # bytes in the engine RX FIFO
    await axi_write(dut, CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_STRT)
    await dma_wait(dut, DMA_TX, timeout=3000)    # the stalled packet's rest dropped
    await poll_until_clear(dut, STATUS, ST_SELFTEST_DONE)
    st = await poll_until(dut, STATUS, ST_SELFTEST_DONE)
    assert st & ST_SELFTEST_PASS, f"self-test failed after the cut ({st:#x})"
    await axi_write(dut, CTRL, 0x0)
    await dma_rx_post(dut, 2048)
    data, st = await dma_rx_result(dut, timeout=3000)
    n = check_cut_head(data, st, payloads[0], "packet cut by the self-test", max_len=64,
                       exact=held)
    data, rx_st, _ = await dma_roundtrip(dut, [1, 2, 3, 4])
    assert list(data) == [1, 2, 3, 4, 0] and not rx_st & ST_BAD, f"next packet {list(data)}"
    dut._log.info(f"self-test TX cut ok: {len(payloads)} packets, the last cut; "
                  f"{n}-byte RX head + EEP")


@cocotb.test()
async def test_dma_soft_reset_cuts_rx_packet(dut):
    """A soft reset while RX DMA has taken part of a packet: the core reset
    loses the tail, the DMA gets the head closed with an EEP (it does not
    swallow the next packet), and EEP and EOP packets follow intact."""
    await start(dut)
    await dma_start(dut)
    payload = [(5 * i + 3) & 0xFF for i in range(400)]
    await dma_rx_post(dut, 1024)
    rxc = await axi_read(dut, RXCOUNT)
    await dma_tx(dut, payload)
    for _ in range(2000):
        if await axi_read(dut, RXCOUNT) >= rxc + 106:
            break
        await ClockCycles(dut.clk, 50)
    else:
        raise AssertionError("RX never took 106 bytes of the packet")
    await soft_reset(dut)
    held = await axi_read(dut, RXCOUNT) - rxc    # all the RX side took (not cleared)
    data, st = await dma_rx_result(dut, timeout=3000)
    n = check_cut_head(data, st, payload, "packet cut by the soft reset", exact=held)
    data, rx_st, _ = await dma_roundtrip(dut, [0x42], eep=True)
    assert list(data) == [0x42, 1] and rx_st & ST_BAD, f"EEP packet {list(data)} {rx_st:#x}"
    data, rx_st, _ = await dma_roundtrip(dut, [7, 8, 9])
    assert list(data) == [7, 8, 9, 0] and not rx_st & ST_BAD, f"EOP packet {list(data)}"
    dut._log.info(f"soft reset RX cut ok: {n}-byte head + EEP")


@cocotb.test()
async def test_dma_soft_reset_cuts_tx_packet(dut):
    """A soft reset while a DMA TX packet is stalled mid-stream: its rest is
    dropped (TX completes) and the RX FIFO's open head is closed with an EEP.
    The beat the engine was offering the core when the reset came stays
    offered (AXIS): the released core takes it and bring-up resets the core
    once more (M_STALE), so it is never sent; the char the core's RX bridge
    was offering is dropped. Nothing else follows, and the next packet is
    whole."""
    await start(dut)
    await dma_start(dut)
    eng = dut.g_dma.u_engine.u_engine
    rxc = await axi_read(dut, RXCOUNT)
    payloads = await stall_tx(dut)
    held = await axi_read(dut, RXCOUNT) - rxc     # bytes in the engine RX FIFO
    restarts = []

    async def watch_stale():
        while True:
            await RisingEdge(dut.clk)
            if eng.mstate.value == M_STALE:
                restarts.append(1)
                while eng.mstate.value == M_STALE:
                    await RisingEdge(dut.clk)

    watcher = cocotb.start_soon(watch_stale())
    await soft_reset(dut)
    watcher.cancel()
    assert len(restarts) == 1, f"core re-reset {len(restarts)} times, expected once"
    await dma_wait(dut, DMA_TX, timeout=3000)
    await dma_rx_post(dut, 2048)
    data, st = await dma_rx_result(dut, timeout=3000)
    n = check_cut_head(data, st, payloads[0], "packet cut by the soft reset", max_len=64,
                       exact=held)
    for _ in range(3):                           # nothing else arrives
        await ClockCycles(dut.clk, 5000)
    nxt = [0x33, 0x44]
    await dma_tx(dut, nxt)
    seen = await drain_until(dut, nxt, "after the soft reset")
    assert not seen, f"fragments after the reset: {seen}"
    dut._log.info(f"soft reset TX cut ok: {n}-byte RX head + EEP, next packet whole")


@cocotb.test()
async def test_host_dma_init_recovers(dut):
    """The hardware host script's DMA bring-up (host_loopback_test.dma_init)
    on a DMA left with a TX packet stalled behind a full link and no RX buffer:
    it recovers both channels (TX STOP needs RX drained meanwhile), discards
    the stale packets, and its round trip (host_roundtrip) then passes."""
    await start(dut)
    await dma_start(dut)
    await stall_tx(dut)
    host, bus = load_host_script(dut)
    await bridge(host.dma_init)(bus)
    for ch in (DMA_TX, DMA_RX):
        st = await axi_read(dut, ch + CH_STATUS)
        assert st & 0x7 == S_RUNNING and not st & ST_BUSY, f"channel {ch:#x}: {st:#x}"
    payload = [0xA5, 0x5A, 0x00, 0xFF, 0x10]
    got = await bridge(host.host_roundtrip)(bus, payload, False, True)
    assert [g & 0xFF for g in got] == payload + [0], f"round trip {[hex(g) for g in got]}"
    assert got[-1] & BEAT_TLAST and not got[-1] & BEAT_TUSER, f"end marker {got[-1]:#x}"
    got = await bridge(host.host_roundtrip)(bus, [0x42], True, True)
    assert [g & 0xFF for g in got] == [0x42, 1] and got[-1] & BEAT_TUSER, "EEP round trip"
    dut._log.info("host dma_init recovered a stalled DMA; round trips pass")


@cocotb.test()
async def test_dma_router_early_w(dut):
    """AXI lets a host offer the next write's W beat before its AW. Offered
    while an engine write waits for its B, the beat must not reach the engine
    (the hold monitor on the engine's W channel) and must land in the RAM
    write it belongs to."""
    await start(dut)
    dut.s_axi_awaddr.value = SCRATCH
    dut.s_axi_awlen.value = 0
    dut.s_axi_awvalid.value = 1
    dut.s_axi_wdata.value = 0x1234_5678
    dut.s_axi_wstrb.value = 0xF
    dut.s_axi_wlast.value = 1
    dut.s_axi_wvalid.value = 1
    dut.s_axi_bready.value = 0
    aw = w = False
    while not (aw and w):
        await ReadOnly()
        aw_hs = not aw and dut.s_axi_awready.value == 1
        w_hs = not w and dut.s_axi_wready.value == 1
        await RisingEdge(dut.clk)
        if aw_hs:
            dut.s_axi_awvalid.value = 0
            aw = True
        if w_hs:
            w = True
            dut.s_axi_wdata.value = 0xCAFE_F00D   # the next write's beat, ahead of its AW
    stalled = 0
    for _ in range(64):                          # B waits; the early beat stays offered
        await ReadOnly()
        early_taken = dut.s_axi_wready.value == 1
        stalled += dut.s_axi_bvalid.value == 1
        await RisingEdge(dut.clk)
        assert not early_taken, "the early W beat was taken while B waited"
        if stalled == 8:
            break
    assert stalled == 8, f"B response offered on only {stalled} of 64 clocks"
    dut.s_axi_bready.value = 1
    while True:
        await ReadOnly()
        b = dut.s_axi_bvalid.value == 1
        early_taken = dut.s_axi_wready.value == 1
        await RisingEdge(dut.clk)
        assert not early_taken, "the early W beat was taken by the engine write"
        if b:
            dut.s_axi_bready.value = 0
            break
    dut.s_axi_awaddr.value = MEM + 0x100
    dut.s_axi_awvalid.value = 1
    aw = w = False
    while not (aw and w):
        await ReadOnly()
        aw_hs = not aw and dut.s_axi_awready.value == 1
        w_hs = not w and dut.s_axi_wready.value == 1
        await RisingEdge(dut.clk)
        if aw_hs:
            dut.s_axi_awvalid.value = 0
            aw = True
        if w_hs:
            dut.s_axi_wvalid.value = 0
            dut.s_axi_wlast.value = 0
            w = True
    dut.s_axi_bready.value = 1
    while True:
        await ReadOnly()
        b = dut.s_axi_bvalid.value == 1
        resp = int(dut.s_axi_bresp.value) if b else 0
        await RisingEdge(dut.clk)
        if b:
            dut.s_axi_bready.value = 0
            break
    assert resp == RESP_OKAY, f"RAM write BRESP {resp}"
    assert await axi_read(dut, SCRATCH) == 0x1234_5678, "engine write"
    data, resp = await axi_read_burst(dut, MEM + 0x100, 1)
    assert data == [0xCAFE_F00D] and resp == [RESP_OKAY], f"RAM write {data} {resp}"
    dut._log.info("router early W ok: engine write intact, early beat landed in the RAM")


M_STALE = 19    # engine bring-up state: the core takes a stale TX beat
FLUSH_IDLE = 16 * 10 * (9 + 1)  # engine self-test flush, LINK_TXDIVCNT 9 (sim top)
T_FLUSH = 1     # engine self-test state: discarding stale RX before a run
M_CTRL_AW = 3   # engine bring-up state: the core is in reset
M_CTRL_B = 4    # engine bring-up state: the write releasing the core reset
M_STAT_AR = 9   # engine bring-up state: STATUS poll (where a soft reset starts)
T_DATA = 2      # engine self-test TX state: PRBS data bytes


def _selftest_payloads():
    """Every payload a self-test packet can carry: 16 consecutive states of
    the engine's PRBS (Galois LFSR, polynomial 0xB8, seed 0xFF, period 255;
    a loop run continues it across packets, so any start)."""
    s, seq = 0xFF, []
    for _ in range(255):
        seq.append(s)
        s = (s >> 1) ^ 0xB8 if s & 1 else s >> 1
    return {tuple((seq * 2)[i:i + 16]) for i in range(255)}


SELFTEST_PAYLOADS = _selftest_payloads()


def is_selftest_packet(data, st):
    """A whole self-test packet (SELFTEST_LEN PRBS bytes + EOP) that was in
    flight when the DMA took the streams back."""
    return (not st & ST_BAD and len(data) == 17 and data[-1] == 0 and
            tuple(data[:16]) in SELFTEST_PAYLOADS)


async def drain_until(dut, want, what, max_results=12, timeout=3000):
    """Post RX buffers until the packet want (payload + EOP marker) arrives.
    Only packets closed with an EEP (cut fragments) and whole in-flight
    self-test packets may come before it."""
    seen = []
    for _ in range(max_results):
        await dma_rx_post(dut, 2048)
        data, st = await dma_rx_result(dut, timeout=timeout)
        data = list(data)
        assert not st & (ST_TRUNCATED | ST_ABORTED), f"{what}: STATUS {st:#x}"
        assert data and data[-1] == (1 if st & ST_BAD else 0), (
            f"{what}: end marker {data[-1:]} with STATUS {st:#x}")
        if data == list(want) + [0]:
            return seen
        assert st & ST_BAD or is_selftest_packet(data, st), (
            f"{what}: unexpected good packet {data[:20]}{'...' if len(data) > 20 else ''} "
            f"({len(data)} bytes, STATUS {st:#x}) before {list(want)}")
        seen.append(data)
    raise AssertionError(f"{what}: {list(want)} never arrived (got {seen})")


@cocotb.test()
async def test_dma_switch_from_selftest_mid_packet(dut):
    """Switching from a self-test run back to the DMA on any clock of the
    run's burst: the self-test packet left open is closed with an EEP, and a
    DMA packet that was waiting for the stream goes out whole (its first
    byte is not lost to the closing EEP's handshake). CTRL is written 0-15
    clocks into the burst."""
    await start(dut)
    await dma_start(dut)
    for k in range(16):
        await axi_write(dut, CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_STRT)
        pkt = [0xA1, 0xB2, k]
        await dma_tx(dut, pkt)                   # waits: the self-test owns the stream
        for want_zero in (True, False):          # the run starts (counts cleared),
            for _ in range(5000):                # then its burst after the flush
                if (await axi_read(dut, TXCOUNT) == 0) == want_zero:
                    break
            else:
                raise TimeoutError(f"self-test run {k}: TXCOUNT never moved as expected")
        await ClockCycles(dut.clk, k)
        await axi_write(dut, CTRL, 0x0)
        await dma_wait(dut, DMA_TX, timeout=3000)
        await drain_until(dut, pkt, f"switch {k} clocks into the burst")
    dut._log.info("self-test -> DMA switch ok on 16 clock alignments")


@cocotb.test()
async def test_dma_switch_back_during_soft_reset(dut):
    """RX held (no buffer posted, the core's RX bridge offering a beat), then
    CTRL = self-test + soft reset and, 0-15 clocks later, CTRL = 0: whatever
    the alignment with the bring-up's core reset, the DMA gets the cut head
    closed with an EEP and the next packet whole (no stale char of the cut
    packet joins it)."""
    await start(dut)
    await dma_start(dut)
    eng = dut.g_dma.u_engine.u_engine
    for k in range(16):
        payload = [(11 * k + 5 * i) & 0xFF for i in range(101)]
        rxc = await axi_read(dut, RXCOUNT)
        await dma_tx(dut, payload)
        await dma_wait(dut, DMA_TX)
        await ClockCycles(dut.clk, 20000)        # crosses the link; RX held
        held = await axi_read(dut, RXCOUNT) - rxc  # bytes in the engine RX FIFO
        # Bring-up can restart and finish before a STATUS poll sees it, so
        # its restart is watched in the engine.
        async def bringup_restarts():
            await FallingEdge(eng.bringup_done_r)

        restart = cocotb.start_soon(bringup_restarts())
        await axi_write(dut, CTRL, CTRL_SELFTEST_EN | CTRL_SOFT_RESET)
        await ClockCycles(dut.clk, k)
        await axi_write(dut, CTRL, 0x0)
        await with_timeout(restart, 200, "us")
        await poll_until(dut, STATUS, ST_BRINGUP_DONE)
        await poll_until(dut, STATUS, ST_LINK_RUNNING)
        await dma_rx_post(dut, 2048)
        data, st = await dma_rx_result(dut, timeout=3000)
        check_cut_head(data, st, payload, f"head cut at offset {k}", max_len=64,
                       exact=held)
        nxt = [0x33, k]
        await dma_tx(dut, nxt)
        got = await drain_until(dut, nxt, f"after the soft reset at offset {k}")
        assert not got, f"offset {k}: received before the check packet: {got}"
    dut._log.info("switch back during soft reset ok on 16 clock alignments")


@cocotb.test()
async def test_dma_cut_back_on_dropped_tlast(dut):
    """A DMA TX packet cut into self-test mode mid-stream is dropped through
    its TLAST; a cut back to the DMA on the clocks around that TLAST must not
    leave the drop armed for the next packet. White-box: CTRL[0]
    (selftest_en_r) is deposited to place both cuts on exact clocks."""
    await start(dut)
    await dma_start(dut)
    eng = dut.g_dma.u_engine.u_engine
    n = 40

    async def takes(count):
        taken = 0
        while taken < count:
            await RisingEdge(dut.clk)
            await ReadOnly()
            if eng.dma_tx_tvalid.value == 1 and eng.dma_tx_tready.value == 1:
                taken += 1
        await RisingEdge(dut.clk)

    for d in (-1, 0, 1, 2):
        payload = [(d * 7 + i) & 0xFF for i in range(n)]
        await dma_tx(dut, payload)
        await takes(10)
        eng.selftest_en_r.value = 1              # cut into self-test mid-packet
        if d < 0:
            await takes(n - 12)                  # back one beat before the TLAST
        else:
            await takes(n - 11)
            await ClockCycles(dut.clk, d)
        eng.selftest_en_r.value = 0              # back to the DMA
        await dma_wait(dut, DMA_TX, timeout=3000)
        txc = await axi_read(dut, TXCOUNT)
        nxt = [0x5A, d & 0xFF]
        await dma_tx(dut, nxt)
        await dma_wait(dut, DMA_TX, timeout=3000)
        assert await axi_read(dut, TXCOUNT) != txc, f"offset {d}: next packet dropped"
        await drain_until(dut, nxt, f"cut back at offset {d}")
    dut._log.info("cut back around a dropped TLAST ok")


@cocotb.test()
async def test_dma_soft_reset_held_eop(dut):
    """A soft reset while the beat the engine offers the core is the EOP of a
    stalled packet: that EOP must not go out after the reset as an empty
    good packet. The first stall measures how many characters the loop
    takes, so the second one stalls exactly on an EOP."""
    await start(dut)
    await dma_start(dut)
    eng = dut.g_dma.u_engine.u_engine
    host, bus = load_host_script(dut)
    base = await axi_read(dut, TXCOUNT)
    await stall_tx(dut, sizes=[2047, 2047, 1000])
    cap = await axi_read(dut, TXCOUNT) - base    # chars taken before the stall
    await soft_reset(dut)
    await bridge(host.dma_init)(bus)
    # The loop takes a char or so more or less from run to run: size the
    # last packet from each attempt until the beat held is its EOP.
    for attempt in range(6):
        base = await axi_read(dut, TXCOUNT)
        rxc = await axi_read(dut, RXCOUNT)
        sizes = [2047, 2047, cap - 4096]
        payloads = []
        for k, size in enumerate(sizes):
            payload = [(31 * k + 3 * i + 1) & 0xFF for i in range(size)]
            payloads.append(payload)
            await dma_tx(dut, payload)
            await dma_wait(dut, DMA_TX, timeout=100000)
        last = None
        while True:                              # wait for the link to stall
            await ClockCycles(dut.clk, 5000)
            txc = await axi_read(dut, TXCOUNT)
            if txc == last:
                break
            last = txc
        taken = txc - base
        in_fifo = await axi_read(dut, RXCOUNT) - rxc  # bytes in the engine RX FIFO
        held = (int(eng.m_axis_tvalid.value), int(eng.m_axis_tlast.value),
                int(eng.m_axis_tuser.value))
        dut._log.info(f"attempt {attempt}: sizes {sizes}, {taken} chars taken, "
                      f"beat valid/last/user {held}")
        if held == (1, 1, 0):
            break
        cap = taken if held[0] else taken + 1
        await soft_reset(dut)
        await bridge(host.dma_init)(bus)
    else:
        raise AssertionError("setup: the stall never held the EOP")
    await soft_reset(dut)
    await dma_wait(dut, DMA_TX, timeout=3000)
    await dma_rx_post(dut, 2048)
    data, st = await dma_rx_result(dut, timeout=3000)
    check_cut_head(data, st, payloads[0], "packet cut by the soft reset", max_len=64,
                   exact=in_fifo)
    nxt = [0x77, 0x88]
    await dma_tx(dut, nxt)
    seen = await drain_until(dut, nxt, "after the soft reset with an EOP held")
    assert not seen, f"fragments after the reset: {seen}"
    dut._log.info(f"held EOP ok: loop capacity {cap} chars, nothing leaked")


CUT_STRESS_MIN_DMA = 10  # the seeded run (random.Random(1)) gets 14 back


@cocotb.test()
async def test_dma_cut_stress(dut):
    """Seeded random mode switches, soft resets, short DMA packets and RX
    buffers posted or withheld, on random clocks. Every good packet the DMA
    receives must be one that was sent, whole, or a whole self-test packet;
    afterwards the host bring-up recovers and a round trip is exact."""
    await start(dut)
    await dma_start(dut)
    rng = random.Random(1)
    sent = collections.Counter()                 # DMA packets sent, not yet received
    ctrl = 0
    rx_posted = rx_hold = False
    tx_busy = False
    goods = dma_goods = 0
    for step in range(220):
        op = rng.choices(("tx", "st", "dm", "sr", "hold", "wait"),
                         (5, 2, 3, 1, 1, 3))[0]
        if op == "tx" and not tx_busy:
            pkt = [rng.randrange(256) for _ in range(rng.randint(1, 24))]
            sent[tuple(pkt)] += 1
            await dma_tx(dut, pkt)
            tx_busy = True
        elif op == "st":
            ctrl = CTRL_SELFTEST_EN | CTRL_SELFTEST_STRT
            await axi_write(dut, CTRL, ctrl)
            ctrl = CTRL_SELFTEST_EN
        elif op == "dm":
            ctrl = 0
            await axi_write(dut, CTRL, 0)
        elif op == "sr":
            await axi_write(dut, CTRL, ctrl | CTRL_SOFT_RESET)
        elif op == "hold":
            rx_hold = not rx_hold
        await ClockCycles(dut.clk, rng.choice((0, 1, 2, 3, 5, 8, 40, 300, 2500)))
        if tx_busy and await axi_read(dut, DMA_TX + CH_STATUS) & ST_DONE_VALID:
            tx_busy = False
        if rx_posted:
            st = await axi_read(dut, DMA_RX + CH_STATUS)
            if st & ST_DONE_VALID:
                rx_posted = False
                n = await axi_read(dut, DMA_RX + CH_RESULT) & 0xFFFF
                data = list(await mem_read(dut, RX_BUF, n))
                assert not st & (ST_TRUNCATED | ST_ABORTED), f"step {step}: {st:#x}"
                if not st & ST_BAD:
                    key = tuple(data[:-1])
                    assert data and data[-1] == 0 and (
                        sent[key] or is_selftest_packet(data, st)), (
                        f"step {step}: good packet that was never sent (or a replay): "
                        f"{data[:24]} ({n} bytes)")
                    if sent[key]:
                        sent[key] -= 1
                        dma_goods += 1
                    goods += 1
                else:
                    assert data and data[-1] == 1, f"step {step}: BAD without EEP {data}"
        if not rx_posted and not rx_hold:
            await dma_rx_post(dut, 2048)
            rx_posted = True
    await axi_write(dut, CTRL, 0)
    await poll_until(dut, STATUS, ST_LINK_RUNNING)
    host, bus = load_host_script(dut)
    await bridge(host.dma_init)(bus)
    got = await bridge(host.host_roundtrip)(bus, [0x12, 0x34, 0x56], False, True)
    assert [g & 0xFF for g in got] == [0x12, 0x34, 0x56, 0], f"final round trip {got}"
    assert dma_goods >= CUT_STRESS_MIN_DMA, (
        f"only {dma_goods} DMA packets came back whole ({goods} good in all)")
    dut._log.info(f"cut stress ok: {goods} good packets checked, {dma_goods} of them "
                  f"DMA packets")


@cocotb.test()
async def test_dma_switch_on_rx_char(dut):
    """Data-mover mode returning one clock or so before the first char of
    the next self-test packet reaches the engine: that packet reaches the
    DMA whole or not at all (no char dropped from its head). White-box:
    CTRL[0] (selftest_en_r) is deposited at clock offsets from the
    previous EOP, around the measured gap to the next char."""
    await start(dut)
    await dma_start(dut)
    eng = dut.g_dma.u_engine.u_engine

    async def eop_taken():
        while True:                              # sampled between clock edges
            await FallingEdge(dut.clk)
            if (eng.s_axis_tvalid.value == 1 and eng.s_axis_tready.value == 1 and
                    eng.s_axis_tlast.value == 1 and eng.check_active.value == 1):
                return

    await axi_write(dut, CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_STRT)
    await with_timeout(eop_taken(), 2, "ms")
    gap = 0
    while True:                                  # clocks to the next char
        await FallingEdge(dut.clk)
        gap += 1
        if eng.s_axis_tvalid.value == 1:
            break
    dut._log.info(f"EOP to next char: {gap} clocks")
    for d in range(max(0, gap - 5), gap + 2):   # one-shot runs: few packets in flight
        await axi_write(dut, CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_STRT)
        await with_timeout(eop_taken(), 2, "ms")
        await ClockCycles(dut.clk, d)
        eng.selftest_en_r.value = 0              # data-mover mode from here
        nxt = [0x5C, d & 0xFF]
        await dma_tx(dut, nxt)
        await drain_until(dut, nxt, f"switch {d} clocks after an EOP",
                          max_results=SELFTEST_PKTS + 4)
    dut._log.info("switch on the first char of a packet ok")


@cocotb.test()
async def test_dma_soft_reset_selftest_stale(dut):
    """A soft reset in self-test loop mode, the DMA taking the streams back
    after the core reset is released (before the link restarts): no TX beat
    of the self-test outlives the reset. Two alignments of the reset, by
    depositing the soft-reset request on an exact clock: an EOP stalled on
    the core (the released core takes it; bring-up must reset the core once
    more), the last data byte of a packet being taken on the reset clock (no
    EOP may be presented after it), and the first data clock of a run (no
    first byte may be offered). Nothing may reach the DMA before its own
    check packet."""
    await start(dut)
    await dma_start(dut)
    eng = dut.g_dma.u_engine.u_engine

    async def next_cycle():                      # after the edge, writable:
        await RisingEdge(dut.clk)                # a force here holds for the
        await ReadWrite()                        # whole cycle, like a register

    async def eop_stalled():
        """Request the reset on a clock an EOP is stalled on the full core."""
        await ClockCycles(dut.clk, 20000)        # the core TX FIFO has filled
        for _ in range(30000):
            await FallingEdge(dut.clk)
            if (eng.mstate.value == M_STAT_AR and eng.m_axis_tvalid.value == 1 and
                    eng.m_axis_tlast.value == 1 and eng.m_axis_tready.value == 0):
                eng.soft_reset_pending.value = 1
                return True
        return False

    async def last_byte_fills():
        """The last data byte of a packet taken into the last free core TX
        FIFO slot on the reset clock: the core's txrdy is held low (both the
        bridge's READY and its write follow it), raised for that one clock
        when the FIFO really has room (txfull low), then held low through the core
        reset."""
        txrdy = dut.u_spw.txrdy
        for _ in range(30000):
            await next_cycle()
            if (eng.tstate.value == T_DATA and eng.tx_idx.value == 15 and
                    eng.m_axis_tvalid.value == 1 and eng.m_axis_tready.value == 0):
                break
        else:
            return False
        txrdy.value = Force(0)
        for _ in range(30000):
            await next_cycle()
            if eng.mstate.value == M_STAT_AR and dut.u_spw.core_inst.txfull.value == 0:
                txrdy.value = Force(1)
                eng.soft_reset_pending.value = 1
                break
        else:
            txrdy.value = Release()
            return False
        await next_cycle()
        txrdy.value = Force(0)
        while eng.mstate.value != M_CTRL_AW:     # the core is in reset
            await next_cycle()
        txrdy.value = Release()
        return True

    async def first_byte_at_reset():
        """The first T_DATA clock of a run (its first byte not yet offered,
        TVALID low) on the reset clock, the core's txrdy held low from then
        through the core reset, so a byte offered on that clock would
        outlive it. The flush before the run is held (its idle count
        deposited) while the bring-up's STATUS poll period is measured, then
        released to end one clock before a poll's M_STAT_AR."""
        txrdy = dut.u_spw.txrdy
        hold = FLUSH_IDLE // 2
        for _ in range(20):
            await axi_write(dut, CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_LOOP |
                            CTRL_SELFTEST_STRT)
            while not (eng.tstate.value == T_FLUSH and eng.flush_cnt.value.to_unsigned() >= hold):
                await next_cycle()               # the line has gone quiet
            polls, cyc = [], 0
            while eng.tstate.value == T_FLUSH and eng.s_axis_tvalid.value == 0:
                if eng.mstate.value == M_STAT_AR:
                    polls.append(cyc)
                period = polls[-1] - polls[-2] if len(polls) >= 3 else 0
                if period and polls[-2] - polls[-3] == period and cyc == polls[-1] + period - 1:
                    eng.flush_cnt.value = FLUSH_IDLE - 1   # T_DATA on the next clock
                    await next_cycle()
                    break
                eng.flush_cnt.value = hold
                await next_cycle()
                cyc += 1
            if (eng.tstate.value == T_DATA and eng.m_axis_tvalid.value == 0 and
                    eng.mstate.value == M_STAT_AR):
                txrdy.value = Force(0)
                eng.soft_reset_pending.value = 1
                while eng.mstate.value != M_CTRL_AW:  # the core is in reset
                    await next_cycle()
                txrdy.value = Release()
                return True
        return False

    seen = []

    async def watch_stale():
        while True:
            await RisingEdge(dut.clk)
            if eng.mstate.value == M_STALE:
                seen.append(1)
                while eng.mstate.value == M_STALE:
                    await RisingEdge(dut.clk)

    watcher = cocotb.start_soon(watch_stale())
    failures = []
    for what, align, restarts in (("EOP stalled", eop_stalled, 1),
                                  ("last byte fills the FIFO", last_byte_fills, 0),
                                  ("first byte on the reset clock", first_byte_at_reset, 0)):
        for rep in range(2):
            await axi_write(dut, CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_LOOP |
                            CTRL_SELFTEST_STRT)
            assert await align(), f"{what}: alignment never found"
            seen.clear()
            while eng.mstate.value != M_CTRL_B:  # until the core is released
                await RisingEdge(dut.clk)
            while eng.mstate.value == M_CTRL_B:
                await RisingEdge(dut.clk)
            await axi_write(dut, CTRL, 0x0)      # the DMA owns the streams now
            while eng.bringup_done_r.value == 0:
                await RisingEdge(dut.clk)
            if len(seen) != restarts:
                failures.append(f"{what}: core re-reset {len(seen)} times, "
                                f"expected {restarts}")
            await poll_until(dut, STATUS, ST_LINK_RUNNING)
            nxt = [0x6D, rep]
            await dma_tx(dut, nxt)
            try:
                got = await drain_until(dut, nxt, f"{what}, run {rep}")
                assert not got, f"{what}, run {rep}: received before the check packet: {got}"
            except AssertionError as err:
                failures.append(str(err))
                await axi_write(dut, CTRL, CTRL_SOFT_RESET)  # start the next clean
                await poll_until(dut, STATUS, ST_LINK_RUNNING)
                host, bus = load_host_script(dut)
                await bridge(host.dma_init)(bus)
    watcher.cancel()
    assert not failures, "; ".join(failures)
    dut._log.info("soft reset in self-test: no stale beat after the reset")
