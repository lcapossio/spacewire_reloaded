# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Leonardo Capossio - bard0 design
# Author: Leonardo Capossio - bard0 design - hello@bard0.com
"""DMA build of the loopback example (spw_loopback_dma.v, HOST_DMA = 1).

Checks what the register build has no counterpart for: the host address map
(engine / axidmaZero Lite registers / buffer RAM / DECERR), RAM bursts and
byte strobes, packets of many sizes with EOP and EEP, RX backpressure with
no buffer posted, RX truncation, a STOP / RESET of RX in the middle of a
packet, switching between self-test and DMA modes, and DMA faults from a
buffer outside the RAM. The common example checks (self-test, data-mover
loopback, EEP) run on this build from spw_loopback_cocotb.py.
"""

import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge

from spw_dma_host import (
    CH_ADDR, CH_ERROR_INFO, CH_IRQ_STATUS, CH_LEN, CH_RESULT, CH_STATUS, DMA_RX, DMA_TX,
    EXAMPLE_CAPS, LITE_ID, LITE_INFO, LITE_VERSION, MEM, MEM_BYTES, Q_CONFIGURE,
    Q_ENABLE, Q_RESET, Q_STOP, RESP_DECERR, RESP_OKAY, RX_BUF, S_DISABLED, S_FAULT,
    S_QUIESCENT, S_RUNNING, ST_ABORTED, ST_BAD, ST_BUSY, ST_DONE_VALID, ST_RESYNC,
    ST_TRUNCATED, axi_read_burst, axi_write_burst, chan_cmd, dma_roundtrip,
    dma_rx_post, dma_rx_result, dma_start, dma_tx, dma_wait, mem_read,
    wait_state,
)
from spw_loopback_cocotb import (
    CTRL, CTRL_SELFTEST_EN, CTRL_SELFTEST_STRT, ERRCOUNT, PKTCOUNT, RXDATA,
    ST_LINK_RUNNING, ST_SELFTEST_DONE, ST_SELFTEST_PASS, STATUS, TXCOUNT, TXDATA,
    SELFTEST_PKTS, axi_read, axi_write, poll_until, poll_until_clear, reset,
)

LITE_ID_AXDZ = 0x4158445A
IRQ_NORES = 1 << 4


async def start(dut, dma_mode=True):
    """Clock, reset, optionally take the data-mover (DMA) mode, wait for the link."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await reset(dut)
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
