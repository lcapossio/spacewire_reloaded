# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Leonardo Capossio - bard0 design
# Author: Leonardo Capossio - bard0 design - hello@bard0.com
"""Functional sim of the Arty loopback example engine + SpaceWire core.

Drives the engine's AXI4 slave with single-beat transactions, exactly as the
fpgacapZero EJTAG-AXI bridge does on hardware, and checks: example ID, the
SpaceWire CORE_ID read back over AXI-Lite, automatic link bring-up, the fabric
self-check result/counters, and a host-driven data-mover loopback, through
the TXDATA/RXDATA registers or, in the DMA build (EXAMPLE_CAPS[0], top
parameter HOST_DMA = 1), through the axidmaZero DMA (spw_dma_host.py).
"""

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, ReadOnly

# Register byte offsets (see spw_loopback_axi.v)
EXAMPLE_ID  = 0x00
EXAMPLE_VER = 0x04
SCRATCH     = 0x08
CTRL        = 0x0C
STATUS      = 0x10
SPW_COREID  = 0x14
SPW_STATUS  = 0x18
TXDATA      = 0x1C
RXDATA      = 0x20
TXCOUNT     = 0x24
RXCOUNT     = 0x28
ERRCOUNT    = 0x2C
PKTCOUNT    = 0x30
ERRINJ      = 0x34
TIMECODE    = 0x38
SPW_VERSION = 0x3C
EXAMPLE_CAPS = 0x40     # [0]: host data path is the axidmaZero DMA

TC_VALID    = 1 << 31   # TIMECODE read: a time-code was received
# RXDATA / TXDATA beat fields
BEAT_TLAST  = 1 << 8
BEAT_TUSER  = 1 << 9    # tuser -> EEP (error end of packet)
BEAT_VALID  = 1 << 31

# spw link-error bits within STATUS[11:8]
ERR_DISC = 1 << 8
ERR_PAR  = 1 << 9
ERR_ESC  = 1 << 10
ERR_CRED = 1 << 11
ERR_ANY  = 0xF << 8

INJ_FREEZE = 1 << 0
INJ_INVERT = 1 << 1

# STATUS bits
ST_LINK_RUNNING  = 1 << 0
ST_SELFTEST_BUSY = 1 << 1
ST_SELFTEST_DONE = 1 << 2
ST_SELFTEST_PASS = 1 << 3
ST_BRINGUP_DONE  = 1 << 6
ST_AXIL_ERR      = 1 << 7   # sticky: a core AXI-Lite transfer got an error response

# CTRL bits
CTRL_SELFTEST_EN   = 1 << 0
CTRL_SELFTEST_STRT = 1 << 1
CTRL_SOFT_RESET    = 1 << 2
CTRL_SELFTEST_LOOP = 1 << 3

SELFTEST_LEN = 16
SELFTEST_PKTS = 4


async def axi_write(dut, addr, data, strb=0xF):
    dut.s_axi_awaddr.value = addr
    dut.s_axi_awlen.value = 0
    dut.s_axi_awvalid.value = 1
    dut.s_axi_wdata.value = data
    dut.s_axi_wstrb.value = strb
    dut.s_axi_wlast.value = 1
    dut.s_axi_wvalid.value = 1
    dut.s_axi_bready.value = 1
    aw = w = False
    while True:
        await ReadOnly()
        aw_hs = (not aw) and dut.s_axi_awready.value == 1
        w_hs = (not w) and dut.s_axi_wready.value == 1
        await RisingEdge(dut.clk)
        if aw_hs:
            dut.s_axi_awvalid.value = 0
            aw = True
        if w_hs:
            dut.s_axi_wvalid.value = 0
            w = True
        if aw and w:
            break
    while True:
        await ReadOnly()
        b = dut.s_axi_bvalid.value == 1
        await RisingEdge(dut.clk)
        if b:
            dut.s_axi_bready.value = 0
            break


async def axi_read(dut, addr):
    dut.s_axi_araddr.value = addr
    dut.s_axi_arlen.value = 0
    dut.s_axi_arvalid.value = 1
    dut.s_axi_rready.value = 1
    ar = False
    data = 0
    while True:
        await ReadOnly()
        ar_hs = (not ar) and dut.s_axi_arready.value == 1
        r_hs = dut.s_axi_rvalid.value == 1
        if r_hs:
            data = int(dut.s_axi_rdata.value)
        await RisingEdge(dut.clk)
        if ar_hs:
            dut.s_axi_arvalid.value = 0
            ar = True
        if r_hs:
            dut.s_axi_rready.value = 0
            break
    return data


async def poll_until(dut, addr, mask, timeout=200000):
    for _ in range(timeout):
        val = await axi_read(dut, addr)
        if val & mask:
            return val
        await RisingEdge(dut.clk)
    raise TimeoutError(f"bit(s) {mask:#x} never set at {addr:#x} (last={val:#x})")


async def poll_until_clear(dut, addr, mask, timeout=200000):
    for _ in range(timeout):
        val = await axi_read(dut, addr)
        if not (val & mask):
            return val
        await RisingEdge(dut.clk)
    raise TimeoutError(f"bit(s) {mask:#x} never cleared at {addr:#x} (last={val:#x})")


async def tx_axis_hold_monitor(dut):
    """AXI-Stream rule on the engine -> core TX stream: once TVALID is high
    without TREADY, TVALID must stay high and the beat (data/last/user) stable
    until the handshake. Runs alongside every test; a violation fails it."""
    pending = None
    while True:
        await RisingEdge(dut.clk)
        await ReadOnly()
        if str(dut.rst.value) != "0":
            pending = None
            continue
        valid = str(dut.tx_tvalid.value) == "1"
        beat = (str(dut.tx_tdata.value), str(dut.tx_tlast.value), str(dut.tx_tuser.value))
        if pending is not None:
            assert valid, f"TX AXIS: TVALID retracted before handshake (beat {pending})"
            assert beat == pending, f"TX AXIS: beat changed while stalled {pending} -> {beat}"
        pending = beat if valid and str(dut.tx_tready.value) != "1" else None


async def reset(dut):
    cocotb.start_soon(tx_axis_hold_monitor(dut))
    dut.rst.value = 1
    for sig in ("s_axi_awvalid", "s_axi_wvalid", "s_axi_bready",
                "s_axi_arvalid", "s_axi_rready", "s_axi_awlen", "s_axi_arlen",
                "s_axi_awaddr", "s_axi_wdata", "s_axi_wstrb", "s_axi_wlast",
                "s_axi_araddr"):
        getattr(dut, sig).value = 0
    for _ in range(16):
        await RisingEdge(dut.clk)
    dut.rst.value = 0
    for _ in range(4):
        await RisingEdge(dut.clk)


async def host_roundtrip(dut, payload, eep=False):
    """Send one packet through the host data path and receive it.

    Returns the received beats as {tuser, tlast, data} (RXDATA layout): the
    payload bytes, then the end marker with BEAT_TLAST, and BEAT_TUSER for
    an EEP. The DMA build's marker byte (0x00 EOP / 0x01 EEP) and STATUS.BAD
    are mapped onto the same layout.
    """
    # spw_dma_host imports this module, so import it here, not at the top
    from spw_dma_host import CH_RESULT, DMA_TX, ST_BAD, dma_roundtrip, has_dma
    if await has_dma(dut):
        data, rx_st, _ = await dma_roundtrip(dut, payload, eep)
        res = await axi_read(dut, DMA_TX + CH_RESULT)
        assert res & 0xFFFF == len(payload) + 1, f"TX RESULT_BYTES {res:#x}"
        bad = bool(rx_st & ST_BAD)
        assert len(data) == len(payload) + 1, f"RX length {len(data)} for {len(payload)} bytes"
        assert data[-1] == int(bad), f"marker byte {data[-1]:#04x} with BAD={bad}"
        return list(data[:-1]) + [data[-1] | BEAT_TLAST | (BEAT_TUSER if bad else 0)]

    for b in payload:
        await axi_write(dut, TXDATA, b)                                 # data char
    await axi_write(dut, TXDATA, BEAT_TLAST | (BEAT_TUSER if eep else 0))  # EOP/EEP
    got = []
    for _ in range(20000):
        val = await axi_read(dut, RXDATA)
        if val & BEAT_VALID:
            got.append(val & 0x3FF)
            if val & BEAT_TLAST:
                return got
        else:
            await RisingEdge(dut.clk)
    raise TimeoutError("no end of packet received in data-mover loopback")


@cocotb.test()
async def test_loopback_selftest(dut):
    """Identity, AXI-Lite CORE_ID and VERSION readback, link bring-up, self-check."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await reset(dut)

    assert await axi_read(dut, EXAMPLE_ID) == 0x5350574C, "example ID mismatch"
    ver = await axi_read(dut, EXAMPLE_VER)
    caps = await axi_read(dut, EXAMPLE_CAPS)
    # low byte is an ASCII HDL fingerprint ('V'=Verilog, 'H'=VHDL); 1.02 is
    # the DMA build (EXAMPLE_CAPS[0]), 1.01 the register data-mover build
    want = 0x000102 if caps & 1 else 0x000101
    assert caps in (0, 1), f"EXAMPLE_CAPS {caps:#010x}"
    assert (ver >> 8) == want, f"example version mismatch {ver:#010x} (CAPS={caps})"
    assert (ver & 0xFF) in (ord("V"), ord("H")), f"unknown HDL tag {ver:#010x}"

    # Scratch register R/W sanity (what a host 'probe' would do first).
    await axi_write(dut, SCRATCH, 0xDEADBEEF)
    assert await axi_read(dut, SCRATCH) == 0xDEADBEEF, "scratch R/W failed"

    # The engine auto-brings up the link via AXI-Lite; CORE_ID is read back.
    await poll_until(dut, STATUS, ST_BRINGUP_DONE)
    assert await axi_read(dut, SPW_COREID) == 0x53505752, "spw CORE_ID readback wrong"
    spw_ver = await axi_read(dut, SPW_VERSION)
    assert spw_ver == 0x00010100, f"spw VERSION readback wrong {spw_ver:#010x}"

    # Link establishes in loopback, then the fabric self-check runs.
    await poll_until(dut, STATUS, ST_LINK_RUNNING)
    st = await poll_until(dut, STATUS, ST_SELFTEST_DONE)
    assert st & ST_SELFTEST_PASS, f"self-check did not pass (STATUS={st:#x})"

    txc = await axi_read(dut, TXCOUNT)
    rxc = await axi_read(dut, RXCOUNT)
    errc = await axi_read(dut, ERRCOUNT)
    pkts = await axi_read(dut, PKTCOUNT)
    expected = SELFTEST_PKTS * (SELFTEST_LEN + 1)  # PRBS bytes + EOP, per packet
    assert txc == expected, f"TXCOUNT={txc} (expected {expected})"
    assert rxc == expected, f"RXCOUNT={rxc} (expected {expected})"
    assert pkts == SELFTEST_PKTS, f"PKTCOUNT={pkts} (expected {SELFTEST_PKTS})"
    assert errc == 0, f"ERRCOUNT={errc}"
    dut._log.info(f"self-check pass: {pkts} back-to-back PRBS packets, "
                  f"TX={txc} RX={rxc} ERR={errc}")


@cocotb.test()
async def test_host_data_mover(dut):
    """Host-driven loopback (registers or DMA) after taking manual control."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await reset(dut)

    # Take manual control before the link comes up so the fabric self-check
    # never engages the AXI-Stream; then wait for link bring-up.
    await axi_write(dut, CTRL, 0x0)
    await poll_until(dut, STATUS, ST_LINK_RUNNING)
    for _ in range(50):
        await RisingEdge(dut.clk)

    # One packet: data bytes then EOP, looped back.
    payload = [0xA5, 0x5A, 0x00, 0xFF, 0x10]
    got = await host_roundtrip(dut, payload)

    rx_data = [g & 0xFF for g in got[:-1]]
    assert rx_data == payload, f"data-mover loopback mismatch: {rx_data} != {payload}"
    assert got[-1] & (1 << 8), "last beat not marked tlast"
    assert (got[-1] & (1 << 9)) == 0, "EOP should have tuser=0"
    dut._log.info(f"data-mover loopback ok: {rx_data}")


@cocotb.test()
async def test_rx_fifo_no_overrun(dut):
    """Bug 84: a packet longer than the 64-entry RX FIFO, not popped while it
    arrives, is held by flow control and then read back whole (no char lost
    as the FIFO fills). Register build; the DMA build has its own check
    (spw_loopback_dma_cocotb.test_dma_rx_backpressure)."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await reset(dut)
    if await axi_read(dut, EXAMPLE_CAPS) & 1:
        dut._log.info("DMA build: covered by test_dma_rx_backpressure")
        return
    await axi_write(dut, CTRL, 0x0)
    await poll_until(dut, STATUS, ST_LINK_RUNNING)
    payload = [(5 * i + 1) & 0xFF for i in range(100)]
    for b in payload:
        await axi_write(dut, TXDATA, b)
    await axi_write(dut, TXDATA, BEAT_TLAST)
    for _ in range(20000):        # ~150 char times: the FIFO fills, the rest waits
        await RisingEdge(dut.clk)
    got = []
    for _ in range(2000):
        val = await axi_read(dut, RXDATA)
        assert val & BEAT_VALID, f"RX ran dry after {len(got)} beats"
        got.append(val & 0x3FF)
        if val & BEAT_TLAST:
            break
    rx = [g & 0xFF for g in got[:-1]]
    assert rx == payload, (f"{len(rx)} of {len(payload)} chars; first difference at "
                           f"{next((i for i, (x, y) in enumerate(zip(rx, payload)) if x != y), min(len(rx), len(payload)))}")
    dut._log.info("RX FIFO full: 100-char packet held by flow control, read back whole")


@cocotb.test()
async def test_continuous_loop(dut):
    """Continuous (loop) mode: free-running back-to-back PRBS, ERRCOUNT stays 0."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await reset(dut)

    # Enter continuous mode before the link comes up so the first self-check run
    # free-runs from a clean state (no mid-run restart / residual data). On
    # hardware the host instead restarts into loop mode after the power-on
    # one-shot run has finished and the link is idle.
    await axi_write(dut, CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_LOOP)
    await poll_until(dut, STATUS, ST_LINK_RUNNING)

    pkts = 0
    for _ in range(60):
        for _ in range(1000):
            await RisingEdge(dut.clk)
        pkts = await axi_read(dut, PKTCOUNT)
        errs = await axi_read(dut, ERRCOUNT)
        assert errs == 0, f"errors during loop run: ERRCOUNT={errs} (PKTCOUNT={pkts})"
        if pkts >= 12:
            break
    else:
        raise TimeoutError(f"loop did not advance enough (PKTCOUNT={pkts})")

    # Confirm it is still busy (never 'done' in loop mode), then stop it.
    st = await axi_read(dut, STATUS)
    assert st & ST_SELFTEST_BUSY, f"loop should stay busy (STATUS={st:#x})"
    await axi_write(dut, CTRL, 0x0)  # selftest_en=0 -> stop
    txc = await axi_read(dut, TXCOUNT)
    rxc = await axi_read(dut, RXCOUNT)
    assert rxc >= pkts * (SELFTEST_LEN + 1), f"RXCOUNT={rxc} too low for {pkts} pkts"
    dut._log.info(f"continuous loop ok: {pkts} back-to-back packets, "
                  f"TX={txc} RX={rxc} ERR=0")


async def loop_until_packets(dut, n, what, polls=80):
    """Wait until PKTCOUNT >= n with ERRCOUNT 0 throughout; return (pkts, tx, rx).
    Polls every 1000 clocks, at most `polls` times."""
    pkts = 0
    for _ in range(polls):
        for _ in range(1000):
            await RisingEdge(dut.clk)
        pkts = await axi_read(dut, PKTCOUNT)
        errs = await axi_read(dut, ERRCOUNT)
        assert errs == 0, f"{what}: ERRCOUNT={errs} (PKTCOUNT={pkts})"
        if pkts >= n:
            return pkts, await axi_read(dut, TXCOUNT), await axi_read(dut, RXCOUNT)
    raise TimeoutError(f"{what}: loop did not advance (PKTCOUNT={pkts})")


@cocotb.test()
async def test_loop_stop_restart(dut):
    """Stop continuous mode mid-stream, then restart it (with and without the
    start pulse): the new run must flush the stale tail still in flight and
    count 0 errors (regression for the restart PRBS misalignment, Bug 32)."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await reset(dut)
    await poll_until(dut, STATUS, ST_LINK_RUNNING)
    await poll_until(dut, STATUS, ST_SELFTEST_DONE)       # power-on one-shot run

    await axi_write(dut, CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_LOOP | CTRL_SELFTEST_STRT)
    await loop_until_packets(dut, 6, "first loop run")

    for restart in (CTRL_SELFTEST_EN | CTRL_SELFTEST_LOOP | CTRL_SELFTEST_STRT,
                    CTRL_SELFTEST_EN | CTRL_SELFTEST_LOOP):
        await axi_write(dut, CTRL, 0x0)                    # stop mid-stream
        for _ in range(200):
            await RisingEdge(dut.clk)
        await axi_write(dut, CTRL, restart)
        # The stale tail is up to a full core TX FIFO (2048 chars, kept full in
        # loop mode) still draining at link rate (~100 clocks/char here): the
        # flush takes ~205k clocks before the new run starts.
        pkts, txc, rxc = await loop_until_packets(dut, 6, f"restart CTRL={restart:#x}",
                                                  polls=400)
        # counters restart with the run: RX never exceeds TX (no stale chars)
        assert rxc <= txc, f"stale RX counted after restart: TX={txc} RX={rxc}"
        dut._log.info(f"restart CTRL={restart:#x}: {pkts} packets, TX={txc} RX={rxc} ERR=0")
    await axi_write(dut, CTRL, 0x0)


@cocotb.test()
async def test_start_while_running(dut):
    """START while continuous mode is running (selftest_en kept high): the new
    run must stop checking at once and flush the old stream before it checks
    again (regression for Bug 33: the checker stayed on through the flush)."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await reset(dut)
    await poll_until(dut, STATUS, ST_LINK_RUNNING)
    await poll_until(dut, STATUS, ST_SELFTEST_DONE)       # power-on one-shot run

    run = CTRL_SELFTEST_EN | CTRL_SELFTEST_LOOP | CTRL_SELFTEST_STRT
    await axi_write(dut, CTRL, run)
    await loop_until_packets(dut, 6, "first loop run")
    for n in range(2):
        await axi_write(dut, CTRL, run)                    # restart, no stop first
        pkts, txc, rxc = await loop_until_packets(dut, 6, f"START while running #{n}",
                                                  polls=400)
        assert rxc <= txc, f"stale RX counted after START: TX={txc} RX={rxc}"
        dut._log.info(f"START while running #{n}: {pkts} packets, TX={txc} RX={rxc} ERR=0")
    await axi_write(dut, CTRL, 0x0)


@cocotb.test()
async def test_soft_reset_mid_run(dut):
    """Soft reset while continuous mode is running: the core reset discards the
    characters in flight, so the run must be aborted and re-run (flushed) after
    bring-up instead of carrying on with a stale PRBS (regression for Bug 34)."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await reset(dut)
    await poll_until(dut, STATUS, ST_LINK_RUNNING)
    await poll_until(dut, STATUS, ST_SELFTEST_DONE)       # power-on one-shot run

    await axi_write(dut, CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_LOOP | CTRL_SELFTEST_STRT)
    p_old, _, _ = await loop_until_packets(dut, 6, "loop run before soft reset")

    await axi_write(dut, CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_LOOP | CTRL_SOFT_RESET)
    await poll_until(dut, STATUS, ST_LINK_RUNNING)
    # Wait for the re-run to start (its counters restart from 0); no error may
    # be counted at any point, including while the link is coming back up.
    for _ in range(400):
        for _ in range(1000):
            await RisingEdge(dut.clk)
        errs = await axi_read(dut, ERRCOUNT)
        assert errs == 0, f"soft reset mid-run: ERRCOUNT={errs}"
        if await axi_read(dut, PKTCOUNT) < p_old:
            break
    else:
        raise TimeoutError("soft reset mid-run: the self-check run was not restarted")
    pkts, txc, rxc = await loop_until_packets(dut, 6, "run after soft reset", polls=400)
    assert rxc <= txc, f"stale RX counted after soft reset: TX={txc} RX={rxc}"
    dut._log.info(f"soft reset mid-run: re-run {pkts} packets, TX={txc} RX={rxc} ERR=0")
    await axi_write(dut, CTRL, 0x0)


@cocotb.test()
async def test_error_injection(dut):
    """Inject errors on the internal loopback line and check link-error detection
    (sticky spw error bits + link drop) and recovery via soft_reset."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await reset(dut)
    # continuous self-check so chars are flowing for the invert (parity) case
    await axi_write(dut, CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_LOOP)
    await poll_until(dut, STATUS, ST_LINK_RUNNING)
    assert not (await axi_read(dut, STATUS) & ERR_ANY), "unexpected error at start"

    async def recover():
        await axi_write(dut, ERRINJ, 0x0)
        await axi_write(dut, CTRL,
                        CTRL_SELFTEST_EN | CTRL_SELFTEST_LOOP | CTRL_SOFT_RESET)
        await poll_until(dut, STATUS, ST_LINK_RUNNING)        # link back up
        await poll_until_clear(dut, STATUS, ERR_ANY)          # sticky errors cleared
        # soft reset re-runs the interrupted loop run (flushed): traffic resumes
        # and the new run counts no errors
        for _ in range(20000):
            await RisingEdge(dut.clk)
        pa = await axi_read(dut, PKTCOUNT)
        for _ in range(20000):
            await RisingEdge(dut.clk)
        pb = await axi_read(dut, PKTCOUNT)
        eb = await axi_read(dut, ERRCOUNT)
        assert pb > pa and eb == 0,             f"self-check after recovery: packets {pa} -> {pb}, ERRCOUNT={eb}"

    # 1) freeze the D/S line -> the line stops; the receiver flags a link error
    # (errdisc if it goes quiet, errpar if a char is truncated mid-flight) + drop
    await axi_write(dut, ERRINJ, INJ_FREEZE)
    st = await poll_until(dut, STATUS, ERR_ANY)
    assert st & ERR_ANY, f"expected a link error, STATUS={st:#x}"
    await poll_until_clear(dut, STATUS, ST_LINK_RUNNING)
    dut._log.info(f"freeze inject: STATUS={st:#010x} (err {(st>>8)&0xF:#x}), link dropped")
    await recover()

    # 2) invert the looped-back D line -> a link error + link drop
    await axi_write(dut, ERRINJ, INJ_INVERT)
    st = await poll_until(dut, STATUS, ERR_ANY)
    assert st & ERR_ANY, f"expected a link error, STATUS={st:#x}"
    await poll_until_clear(dut, STATUS, ST_LINK_RUNNING)
    dut._log.info(f"invert inject: STATUS={st:#010x} (err bits {(st>>8)&0xF:#x}), link dropped")
    await recover()

    dut._log.info("error injection + recovery verified")


async def poll_timecode(dut, expected, timeout=200000):
    """Poll TIMECODE until a *new* time-code (valid) with the expected value is
    mirrored back. The engine clears the received-valid before each send, so a
    stale value can't satisfy this."""
    val = 0
    for _ in range(timeout):
        val = await axi_read(dut, TIMECODE)
        if (val & TC_VALID) and (val & 0xFF) == expected:
            return val
        await RisingEdge(dut.clk)
    raise TimeoutError(f"time-code {expected:#04x} never looped back (last={val:#010x})")


@cocotb.test()
async def test_timecode(dut):
    """SpaceWire TimeCode loopback: the engine sends a time-code over the link
    and the received one is mirrored back through the TIMECODE register."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await reset(dut)

    # Quiet the link (data-mover mode, no self-check N-Chars) but keep it up.
    await axi_write(dut, CTRL, 0x0)
    await poll_until(dut, STATUS, ST_LINK_RUNNING)

    # Distinct values, including control-flag bits [7:6], sent back-to-back to
    # prove the clear-before-send makes the check repeatable.
    for tc in (0x95, 0x2A, 0x3F, 0xC1):
        await axi_write(dut, TIMECODE, tc)
        val = await poll_timecode(dut, tc)
        assert (val & 0xFF) == tc, f"time-code mismatch: got {val:#010x}, sent {tc:#04x}"
    dut._log.info("time-code loopback ok: 0x95, 0x2A, 0x3F, 0xC1 round-tripped")


@cocotb.test()
async def test_eep_roundtrip(dut):
    """An EEP (error end of packet) char round-trips with tuser=1, distinct from
    a normal EOP (tuser=0), through the host data-mover."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await reset(dut)
    await axi_write(dut, CTRL, 0x0)               # data-mover mode
    await poll_until(dut, STATUS, ST_LINK_RUNNING)
    for _ in range(50):
        await RisingEdge(dut.clk)

    # EEP: tuser=1, tlast=1
    got = await host_roundtrip(dut, [0x42], eep=True)
    assert (got[0] & 0xFF) == 0x42, f"data char wrong: {got[0]:#010x}"
    assert (got[0] & BEAT_TUSER) == 0, "data char should not be flagged EEP"
    assert got[-1] & BEAT_TLAST, "terminator not marked tlast"
    assert got[-1] & BEAT_TUSER, "EEP terminator should have tuser=1"

    # EOP: tuser=0, tlast=1 (the normal case, to show the bit distinguishes them)
    got = await host_roundtrip(dut, [0x42])
    assert got[-1] & BEAT_TLAST, "terminator not marked tlast"
    assert (got[-1] & BEAT_TUSER) == 0, "EOP terminator should have tuser=0"
    dut._log.info("EEP/EOP round-trip ok: EEP -> tuser=1, EOP -> tuser=0")


@cocotb.test()
async def test_fault_under_load(dut):
    """Inject a fault while back-to-back PRBS traffic is flowing (link under
    load), confirm it is detected, then confirm the self-check runs cleanly
    again after recovery (no residual desync)."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await reset(dut)
    await axi_write(dut, CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_LOOP)
    await poll_until(dut, STATUS, ST_LINK_RUNNING)

    # Sustained load: packets advancing, no errors.
    p0 = await axi_read(dut, PKTCOUNT)
    for _ in range(4000):
        await RisingEdge(dut.clk)
    p1 = await axi_read(dut, PKTCOUNT)
    assert p1 > p0, f"packets not advancing under load ({p0} -> {p1})"
    assert (await axi_read(dut, ERRCOUNT)) == 0, "errors before fault"

    # Corrupt the D line mid-stream -> link error + drop while loaded.
    await axi_write(dut, ERRINJ, INJ_INVERT)
    st = await poll_until(dut, STATUS, ERR_ANY)
    await poll_until_clear(dut, STATUS, ST_LINK_RUNNING)
    dut._log.info(f"fault under load: STATUS={st:#010x}, link dropped mid-stream")

    # Recover AND restart the self-check (start pulse forces a clean TX/RX resync
    # so the PRBS streams realign) -> fresh run from a clean state.
    await axi_write(dut, ERRINJ, 0x0)
    await axi_write(dut, CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_LOOP
                    | CTRL_SELFTEST_STRT | CTRL_SOFT_RESET)
    await poll_until(dut, STATUS, ST_LINK_RUNNING)
    await poll_until_clear(dut, STATUS, ERR_ANY)

    # Steady-state after recovery: packets advance and no new errors accumulate.
    for _ in range(2000):
        await RisingEdge(dut.clk)
    pa = await axi_read(dut, PKTCOUNT)
    ea = await axi_read(dut, ERRCOUNT)
    for _ in range(6000):
        await RisingEdge(dut.clk)
    pb = await axi_read(dut, PKTCOUNT)
    eb = await axi_read(dut, ERRCOUNT)
    assert pb > pa, f"packets not advancing after recovery ({pa} -> {pb})"
    assert eb == ea, f"new errors after recovery: {ea} -> {eb}"
    dut._log.info(f"recovered under load: packets {pa}->{pb}, ERRCOUNT steady at {eb}")
