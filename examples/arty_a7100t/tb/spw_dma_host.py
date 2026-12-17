# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Leonardo Capossio - bard0 design
# Author: Leonardo Capossio - bard0 design - hello@bard0.com
"""Host model of the DMA example (spw_loopback_dma.v) for the cocotb sims.

AXI4 bursts on the engine's host port, and the axidmaZero Lite direct-tier
sequence the hardware host script (host_loopback_test.py) also uses:
CONFIGURE + ENABLE both channels once, then per packet write the buffer,
ADDR, then LEN (which submits), and poll STATUS.DONE_VALID.

SpaceWire end markers travel as bytes of their own: a TX buffer holds the
payload plus one marker byte (LEN = payload + 1; the byte is dropped and
LEN.TLAST_TUSER picks EEP over EOP), and a received packet lands as its
payload plus the marker byte (0x00 EOP, 0x01 EEP, STATUS.BAD set for EEP).
"""

from cocotb.triggers import ReadOnly, RisingEdge

from spw_loopback_cocotb import axi_read, axi_write

EXAMPLE_CAPS   = 0x40
CAPS_HOST_DMA  = 1 << 0

LITE           = 0x0001_0000
LITE_ID        = LITE + 0x000
LITE_VERSION   = LITE + 0x004
LITE_INFO      = LITE + 0x03C
DMA_TX         = LITE + 0x8000
DMA_RX         = LITE + 0x8040

CH_CMD         = 0x000
CH_STATUS      = 0x004
CH_ADDR        = 0x008
CH_LEN         = 0x00C
CH_DONE        = 0x010
CH_IRQ_STATUS  = 0x014
CH_ERROR_INFO  = 0x024
CH_RESULT      = 0x034

Q_CONFIGURE, Q_ENABLE, Q_STOP, Q_RESET = 1, 2, 3, 4
S_DISABLED, S_CONFIGURED, S_RUNNING, S_STOPPING, S_QUIESCENT, S_FAULT = range(6)
ST_STATE       = 0x7
ST_RESYNC      = 1 << 9
ST_BUSY        = 1 << 10
ST_DONE_VALID  = 1 << 11
ST_BAD         = 1 << 12
ST_TRUNCATED   = 1 << 13
ST_ABORTED     = 1 << 14
LEN_TLAST_TUSER = 1 << 17

MEM            = 0x1000_0000
MEM_BYTES      = 8192
TX_BUF         = MEM
RX_BUF         = MEM + 0x1000

RESP_OKAY, RESP_DECERR = 0, 3


async def axi_write_burst(dut, addr, words, strb=0xF):
    """One INCR burst of 4-byte beats; returns BRESP."""
    dut.s_axi_awaddr.value = addr
    dut.s_axi_awlen.value = len(words) - 1
    dut.s_axi_awvalid.value = 1
    dut.s_axi_bready.value = 1
    aw = False
    i = 0
    dut.s_axi_wdata.value = words[0]
    dut.s_axi_wstrb.value = strb
    dut.s_axi_wlast.value = int(len(words) == 1)
    dut.s_axi_wvalid.value = 1
    while not aw or i < len(words):
        await ReadOnly()
        aw_hs = (not aw) and dut.s_axi_awready.value == 1
        w_hs = i < len(words) and dut.s_axi_wready.value == 1
        await RisingEdge(dut.clk)
        if aw_hs:
            dut.s_axi_awvalid.value = 0
            aw = True
        if w_hs:
            i += 1
            if i < len(words):
                dut.s_axi_wdata.value = words[i]
                dut.s_axi_wlast.value = int(i == len(words) - 1)
            else:
                dut.s_axi_wvalid.value = 0
                dut.s_axi_wlast.value = 0
    while True:
        await ReadOnly()
        b = dut.s_axi_bvalid.value == 1
        resp = int(dut.s_axi_bresp.value) if b else 0
        await RisingEdge(dut.clk)
        if b:
            dut.s_axi_bready.value = 0
            dut.s_axi_awlen.value = 0
            return resp


async def axi_read_burst(dut, addr, n, raw=False):
    """One INCR burst of n 4-byte beats; returns (data list, RRESP list).

    raw=True returns each beat as its binary string (MSB first) instead of an
    int, so a word with never-written (X) bytes can still be read: the RAM is
    not initialised, and an RX transfer writes only its packet's bytes.
    """
    dut.s_axi_araddr.value = addr
    dut.s_axi_arlen.value = n - 1
    dut.s_axi_arvalid.value = 1
    dut.s_axi_rready.value = 1
    ar = False
    data, resp = [], []
    while True:
        await ReadOnly()
        ar_hs = (not ar) and dut.s_axi_arready.value == 1
        r_hs = dut.s_axi_rvalid.value == 1
        last = r_hs and dut.s_axi_rlast.value == 1
        if r_hs:
            data.append(str(dut.s_axi_rdata.value) if raw else int(dut.s_axi_rdata.value))
            resp.append(int(dut.s_axi_rresp.value))
        await RisingEdge(dut.clk)
        if ar_hs:
            dut.s_axi_arvalid.value = 0
            ar = True
        if last:
            dut.s_axi_rready.value = 0
            dut.s_axi_arlen.value = 0
            break
    assert len(data) == n, f"burst of {n} returned {len(data)} beats (RLAST misplaced)"
    return data, resp


async def mem_write(dut, addr, payload):
    """Write bytes to the DMA buffer RAM (padded with zeros to whole words)."""
    raw = bytes(payload) + bytes(-len(payload) % 4)
    words = [int.from_bytes(raw[i:i + 4], "little") for i in range(0, len(raw), 4)]
    for i in range(0, len(words), 64):
        resp = await axi_write_burst(dut, addr + 4 * i, words[i:i + 64])
        assert resp == RESP_OKAY, f"RAM write at {addr + 4 * i:#x} got BRESP {resp}"


async def mem_read(dut, addr, n):
    """Read n bytes from the DMA buffer RAM; each of them must be defined
    (bytes past n in the last word may be X in simulation)."""
    nwords = (n + 3) // 4
    out = []
    for i in range(0, nwords, 64):
        data, resp = await axi_read_burst(dut, addr + 4 * i, min(64, nwords - i), raw=True)
        assert all(r == RESP_OKAY for r in resp), f"RAM read at {addr + 4 * i:#x}: {resp}"
        for w in data:
            for k in range(4):                       # little-endian byte lanes
                bits = w[24 - 8 * k:32 - 8 * k]
                out.append(int(bits, 2) if set(bits) <= {"0", "1"} else None)
    out = out[:n]
    assert None not in out, f"undefined byte at {addr + out.index(None):#x}"
    return bytes(out)


async def chan_cmd(dut, ch, cmd):
    await axi_write(dut, ch + CH_CMD, cmd)


async def chan_state(dut, ch):
    return (await axi_read(dut, ch + CH_STATUS)) & ST_STATE


async def wait_state(dut, ch, state, timeout=2000):
    for _ in range(timeout):
        st = await axi_read(dut, ch + CH_STATUS)
        if st & ST_STATE == state:
            return st
    raise TimeoutError(f"channel {ch:#x} never reached state {state} (STATUS={st:#010x})")


async def dma_start(dut):
    """CONFIGURE + ENABLE both channels (no-op if they already run)."""
    for ch in (DMA_TX, DMA_RX):
        if await chan_state(dut, ch) == S_RUNNING:
            continue
        await chan_cmd(dut, ch, Q_CONFIGURE)
        await chan_cmd(dut, ch, Q_ENABLE)
        await wait_state(dut, ch, S_RUNNING)


async def dma_tx(dut, payload, eep=False, addr=TX_BUF):
    """Submit one SpaceWire packet: payload + marker byte, EEP via TLAST_TUSER."""
    await mem_write(dut, addr, list(payload) + [0])
    await axi_write(dut, DMA_TX + CH_ADDR, addr)
    await axi_write(dut, DMA_TX + CH_LEN, (len(payload) + 1) | (LEN_TLAST_TUSER if eep else 0))


async def dma_rx_post(dut, cap, addr=RX_BUF):
    """Post an RX buffer of cap bytes (rounded up to a multiple of 4)."""
    cap = max(4, (cap + 3) & ~3)
    await axi_write(dut, DMA_RX + CH_ADDR, addr)
    await axi_write(dut, DMA_RX + CH_LEN, cap)


async def dma_wait(dut, ch, timeout=20000):
    """Poll until DONE_VALID; return STATUS."""
    for _ in range(timeout):
        st = await axi_read(dut, ch + CH_STATUS)
        if st & ST_DONE_VALID:
            return st
        if st & ST_STATE == S_FAULT:
            info = await axi_read(dut, ch + CH_ERROR_INFO)
            raise AssertionError(f"DMA channel {ch:#x} FAULT: STATUS={st:#010x} "
                                 f"ERROR_INFO={info:#010x}")
        await RisingEdge(dut.clk)
    raise TimeoutError(f"DMA channel {ch:#x} never completed (STATUS={st:#010x})")


async def dma_rx_result(dut, addr=RX_BUF):
    """Wait for the RX transfer; return (bytes written, STATUS)."""
    st = await dma_wait(dut, DMA_RX)
    n = (await axi_read(dut, DMA_RX + CH_RESULT)) & 0xFFFF
    return await mem_read(dut, addr, n), st


async def dma_roundtrip(dut, payload, eep=False):
    """Send one packet through the loopback and receive it: returns
    (received bytes incl. the marker byte, RX STATUS, TX STATUS)."""
    await dma_start(dut)
    await dma_rx_post(dut, len(payload) + 1)
    await dma_tx(dut, payload, eep)
    tx_st = await dma_wait(dut, DMA_TX)
    data, rx_st = await dma_rx_result(dut)
    return data, rx_st, tx_st


async def has_dma(dut):
    return bool((await axi_read(dut, EXAMPLE_CAPS)) & CAPS_HOST_DMA)
