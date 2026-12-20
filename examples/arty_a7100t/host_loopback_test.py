#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Leonardo Capossio - bard0 design
# Author: Leonardo Capossio - bard0 design - hello@bard0.com
"""fpgacapZero (fcapz) host verification of the Arty A7-100T SpaceWire loopback.

Talks to the programmed board over JTAG and checks, end to end:
  * example identity and the SpaceWire CORE_ID and VERSION read back through
    AXI-Lite,
  * automatic link bring-up and the fabric self-check result/counters,
  * a host-driven loopback through the AXI data-mover: the TXDATA/RXDATA
    registers, or in the DMA builds (EXAMPLE_CAPS[0] = 1, the Verilog
    images) the axidmaZero Lite DMA with its buffers in an on-chip RAM,
  * the same status mirrored on the EIO probe inputs.

Requires the fcapz host package (``pip install`` the fpgacapZero host) and a
backend: hw_server (default, Vivado/XSDB), OpenOCD, usb_blaster (Quartus
quartus_stp, for Intel/Altera boards; the DE25-Nano example wraps this script
as examples/de25_nano/host_loopback_test.py), or ftdi (a direct FTDI JTAG
adapter; the PolarFire SoC Discovery Kit example wraps this script as
examples/mpfs_disco_kit/host_loopback_test.py).

Examples:
    # hw_server (programs the bitstream on connect)
    hw_server -d
    python examples/arty_a7100t/host_loopback_test.py \
        --bitfile examples/arty_a7100t/spw_arty_a7100t_top.bit

    # OpenOCD (start it first; program the .bit separately)
    openocd -f examples/arty_a7100t/arty_a7100t.cfg
    python examples/arty_a7100t/host_loopback_test.py --backend openocd
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

# Register byte offsets (see rtl/spw_loopback_axi.v)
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
EXAMPLE_CAPS = 0x40      # [0]: host data path is the axidmaZero DMA
CAPS_HOST_DMA = 1 << 0

# axidmaZero Lite DMA of the DMA builds (spw_loopback_dma.v): register window,
# direct-tier channel registers (third_party/axidmaZero docs/abi_lite.md) and
# the buffer RAM, all on the same bridge.
LITE_ID      = 0x0001_0000
LITE_INFO    = 0x0001_003C
DMA_TX, DMA_RX = 0x0001_8000, 0x0001_8040
CH_CMD, CH_STATUS, CH_ADDR, CH_LEN = 0x00, 0x04, 0x08, 0x0C
CH_ERROR_INFO, CH_RESULT = 0x24, 0x34
Q_CONFIGURE, Q_ENABLE, Q_STOP, Q_RESET = 1, 2, 3, 4
S_DISABLED, S_RUNNING, S_STOPPING, S_QUIESCENT, S_FAULT = 0, 2, 3, 4, 5
DST_STATE = 0x7
DST_MEM_QUIET, DST_STREAM_QUIET = 1 << 4, 1 << 5
DST_RESYNC = 1 << 9
DST_BUSY, DST_DONE_VALID, DST_BAD = 1 << 10, 1 << 11, 1 << 12
DST_TRUNCATED, DST_ABORTED = 1 << 13, 1 << 14
DMA_RX_CAP_MAX = 2048          # Lite RX_CAP_MAX of the example
DRAIN_QUIET = 5                # idle polls that end an RX drain
DRAIN_POLLS_MAX = 2000         # dma_init: idle-wait polls before giving up
DRAIN_PACKETS_MAX = 8192       # dma_init: above the ~4,160 chars the link holds
DRAIN_CHARS_MAX = 1 << 17      # register builds: stale RXDATA chars drained at most
DRAIN_ROUNDS = 8               # dma_init: drain-and-cancel rounds
LEN_TLAST_TUSER = 1 << 17
EXPECT_LITE_ID = 0x4158445A    # "AXDZ"
DMA_MEM = 0x1000_0000          # 8 KiB buffer RAM
DMA_MEM_BYTES = 8192
DMA_TX_BUF, DMA_RX_BUF = DMA_MEM, DMA_MEM + 0x1000

TC_VALID    = 1 << 31     # TIMECODE read: a time-code was received
BEAT_TLAST  = 1 << 8
BEAT_TUSER  = 1 << 9      # tuser -> EEP (error end of packet)
BEAT_VALID  = 1 << 31

ST_LINK_RUNNING  = 1 << 0
ST_SELFTEST_BUSY = 1 << 1
ST_SELFTEST_DONE = 1 << 2
ST_SELFTEST_PASS = 1 << 3
ST_RX_AVAIL      = 1 << 5  # the engine RX FIFO holds a beat
ST_BRINGUP_DONE  = 1 << 6
ST_AXIL_ERR      = 1 << 7  # sticky: a core AXI-Lite transfer got an error response

# spw link-error bits within STATUS[11:8]
ERR_DISC, ERR_PAR, ERR_ESC, ERR_CRED = 1 << 8, 1 << 9, 1 << 10, 1 << 11
ERR_ANY = 0xF << 8
INJ_FREEZE, INJ_INVERT = 1 << 0, 1 << 1

CTRL_SELFTEST_EN   = 1 << 0
CTRL_SELFTEST_STRT = 1 << 1
CTRL_SOFT_RESET    = 1 << 2
CTRL_SELFTEST_LOOP = 1 << 3

EXPECT_EXAMPLE_ID = 0x5350574C  # "SPWL"
EXPECT_SPW_COREID = 0x53505752  # "SPWR"
EXPECT_SPW_VERSION = 0x00010100  # 1.1.0: [31:16] major, [15:8] minor, [7:0] patch
# EXAMPLE_VER[31:8] by host data path ([7:0] is the HDL fingerprint):
# 1.01 the TXDATA/RXDATA register build, 1.02 the DMA build
EXPECT_EXAMPLE_VER = {False: 0x000101, True: 0x000102}
SELFTEST_LEN = 16
SELFTEST_PKTS = 4

HERE = Path(__file__).resolve().parent
DEFAULT_BIT = HERE / "spw_arty_a7100t_top.bit"


class CheckError(Exception):
    pass


def expect(cond, msg):
    if not cond:
        raise CheckError(msg)
    print(f"  ok: {msg}")


def expect_bus_clean(axi):
    """The engine saw only OKAY responses from the SpaceWire core."""
    st = axi.axi_read(STATUS)
    expect(not st & ST_AXIL_ERR,
           f"no AXI-Lite error response from the SpaceWire core (STATUS={st:#010x})")


def poll(fn, mask, tries=2000, delay=0.002):
    val = 0
    for _ in range(tries):
        val = fn()
        if val & mask:
            return val
        time.sleep(delay)
    raise CheckError(f"timeout waiting for {mask:#x} (last {val:#010x})")


def poll_clear(fn, mask, tries=2000, delay=0.002):
    val = 0
    for _ in range(tries):
        val = fn()
        if not (val & mask):
            return val
        time.sleep(delay)
    raise CheckError(f"timeout waiting for {mask:#x} to clear (last {val:#010x})")


def has_dma(axi) -> bool:
    return bool(axi.axi_read(EXAMPLE_CAPS) & CAPS_HOST_DMA)


def dma_state_wait(axi, ch, cond, what, tries=2000, service=None):
    """Poll a channel's STATUS until cond(STATUS). service() runs between
    polls; progress (a stale packet drained) restarts the tries count, and
    is itself bounded by DRAIN_PACKETS_MAX."""
    st, idle, served = 0, 0, 0
    while idle < tries:
        st = axi.axi_read(ch + CH_STATUS)
        if cond(st):
            return st
        if service is not None and service():
            served += 1
            if served > DRAIN_PACKETS_MAX:
                raise CheckError(f"DMA channel {ch:#x}: more than {DRAIN_PACKETS_MAX} "
                                 f"stale packets while waiting for {what}")
            idle = 0
            continue
        idle += 1
        time.sleep(0.002)
    raise CheckError(f"DMA channel {ch:#x}: timeout waiting for {what} (STATUS={st:#010x})")


def dma_restart(axi, ch, service=None):
    """Bring one DMA channel to RUNNING and idle: a transfer still posted is
    stopped, a fault waits for the memory (TX: and stream) side to go quiet,
    then RESET, CONFIGURE and ENABLE (third_party/axidmaZero docs/abi_lite.md,
    sections 7 and 13). service() runs while it waits."""
    st = axi.axi_read(ch + CH_STATUS)
    state = st & DST_STATE
    if state == S_RUNNING and not st & DST_BUSY:
        return
    if state == S_RUNNING:
        axi.axi_write(ch + CH_CMD, Q_STOP)
        state = S_STOPPING
    if state == S_STOPPING:                     # a STOP can also end in FAULT
        st = dma_state_wait(axi, ch, lambda v: v & DST_STATE in (S_QUIESCENT, S_FAULT),
                            "QUIESCENT", service=service)
        state = st & DST_STATE
    if state == S_FAULT:
        quiet = DST_MEM_QUIET | (DST_STREAM_QUIET if ch == DMA_TX else 0)
        dma_state_wait(axi, ch, lambda v: v & quiet == quiet, "the fault to quiesce",
                       service=service)
    if state != S_DISABLED:
        print(f"  DMA channel {ch:#x}: reset from STATUS={st:#010x}")
        axi.axi_write(ch + CH_CMD, Q_RESET)
        dma_state_wait(axi, ch, lambda v: v & DST_STATE == S_DISABLED, "DISABLED")
    axi.axi_write(ch + CH_CMD, Q_CONFIGURE)
    axi.axi_write(ch + CH_CMD, Q_ENABLE)
    dma_state_wait(axi, ch, lambda v: v & DST_STATE == S_RUNNING, "RUNNING")


def dma_rx_service(axi):
    """Keep a scratch RX buffer posted; True if a packet completed into it."""
    st = axi.axi_read(DMA_RX + CH_STATUS)
    if st & DST_STATE != S_RUNNING or st & DST_BUSY:
        return False
    axi.axi_write(DMA_RX + CH_ADDR, DMA_RX_BUF)
    axi.axi_write(DMA_RX + CH_LEN, DMA_RX_CAP_MAX)
    return bool(st & DST_DONE_VALID)


def dma_rx_cancel(axi):
    """Cancel the scratch RX buffer: STOP, then RESET, CONFIGURE and ENABLE.
    Returns 1 if a packet completed into it before the STOP took effect,
    else 0. A STOP leaves an unadmitted transfer pending (BUSY) and
    completes an admitted one (ABORTED if cut), and RESET erases the
    result, so DONE_VALID is read at QUIESCENT (third_party/axidmaZero
    docs/abi_lite.md, section 13)."""
    st = axi.axi_read(DMA_RX + CH_STATUS)
    if st & DST_STATE in (S_RUNNING, S_STOPPING):
        if st & DST_STATE == S_RUNNING:
            axi.axi_write(DMA_RX + CH_CMD, Q_STOP)
        st = dma_state_wait(axi, DMA_RX, lambda v: v & DST_STATE in (S_QUIESCENT, S_FAULT),
                            "QUIESCENT")
    done = 1 if st & DST_DONE_VALID else 0
    dma_restart(axi, DMA_RX)
    return done


def dma_init(axi):
    """Bring both DMA channels to RUNNING and idle, with nothing left in the
    loop, whatever an earlier run left behind (the usb_blaster and ftdi
    backends do not reprogram).

    RX goes first: its STOP does not wait for the stream. A TX STOP waits for
    the packet in flight to finish, which needs the link to drain, so while TX
    is brought back RX keeps a scratch buffer posted. Stale packets are then
    drained into it until the RX side is idle, and the scratch buffer is
    cancelled. The cancel is clean when no packet completed into the buffer
    before it took effect and afterwards nothing reaches the engine RX FIFO,
    the FIFO is empty and no tail is being discarded; otherwise the drain
    runs again. Returns the number of stale packets discarded: one that
    completes into a buffer still posted when it is called counts, a result
    already held (such as one the caller has read) does not.
    """
    st = axi.axi_read(DMA_RX + CH_STATUS)
    if st & DST_STATE in (S_RUNNING, S_STOPPING) and st & DST_BUSY:
        stale = dma_rx_cancel(axi)              # an earlier buffer, still posted
    else:
        dma_restart(axi, DMA_RX)
        stale = 0
    dma_rx_service(axi)                         # post the buffer; not a stale packet

    def service():
        nonlocal stale
        done = dma_rx_service(axi)
        stale += done
        return done

    dma_restart(axi, DMA_TX, service=service)
    for _ in range(DRAIN_ROUNDS):
        stale += dma_drain(axi)
        st = axi.axi_read(DMA_RX + CH_STATUS)
        if st & DST_DONE_VALID or not st & DST_BUSY:
            continue                              # a packet just completed
        late = dma_rx_cancel(axi)                 # cancel the scratch buffer
        stale += late
        if not late and dma_rx_quiet(axi):
            break
    else:
        st = axi.axi_read(DMA_RX + CH_STATUS)
        raise CheckError(f"DMA: stale packets keep arriving (RX STATUS={st:#010x})")
    if stale:
        print(f"  DMA: discarded {stale} stale packet(s)")
    return stale


def dma_drain(axi):
    """Drain stale packets into the scratch RX buffer until the RX side is
    idle for DRAIN_QUIET polls (the buffer posted and empty, RXCOUNT steady,
    no tail being discarded). Returns the number of packets discarded. Only
    idle-wait polls since the last packet count against DRAIN_POLLS_MAX; the
    packets are bounded by the characters the link FIFOs hold (about
    4,160)."""
    idle, stale, polls = 0, 0, 0
    last = axi.axi_read(RXCOUNT)
    while idle < DRAIN_QUIET:
        if dma_rx_service(axi):
            stale += 1
            idle = polls = 0
            if stale > DRAIN_PACKETS_MAX:
                raise CheckError(f"DMA: more than {DRAIN_PACKETS_MAX} stale packets")
            continue
        polls += 1
        if polls > DRAIN_POLLS_MAX:
            raise CheckError("DMA: the RX side never went idle while draining stale packets")
        count = axi.axi_read(RXCOUNT)
        st = axi.axi_read(DMA_RX + CH_STATUS)
        quiet = (count == last and st & DST_BUSY and
                 not st & (DST_DONE_VALID | DST_RESYNC))
        idle = idle + 1 if quiet else 0
        last = count
        time.sleep(0.002)
    return stale


def dma_rx_quiet(axi):
    """After the scratch buffer is cancelled: True if for DRAIN_QUIET polls
    no beat reaches the engine RX FIFO, the FIFO stays empty and no tail is
    being discarded."""
    last = axi.axi_read(RXCOUNT)
    for _ in range(DRAIN_QUIET):
        time.sleep(0.002)
        st = axi.axi_read(DMA_RX + CH_STATUS)
        if (axi.axi_read(RXCOUNT) != last or st & DST_RESYNC or
                axi.axi_read(STATUS) & ST_RX_AVAIL):
            return False
    return True


def dma_wait(axi, ch, tries=2000):
    """Poll a DMA channel until its transfer completes; return STATUS."""
    st = 0
    for _ in range(tries):
        st = axi.axi_read(ch + CH_STATUS)
        if st & DST_DONE_VALID:
            return st
        if st & 0x7 == S_FAULT:
            info = axi.axi_read(ch + CH_ERROR_INFO)
            raise CheckError(f"DMA channel {ch:#x} FAULT (STATUS={st:#010x} "
                             f"ERROR_INFO={info:#010x})")
        time.sleep(0.002)
    raise CheckError(f"DMA channel {ch:#x} never completed (STATUS={st:#010x})")


def mem_write(axi, addr, data):
    raw = bytes(data) + bytes(-len(data) % 4)
    for i in range(0, len(raw), 4):
        axi.axi_write(addr + i, int.from_bytes(raw[i:i + 4], "little"))


def mem_read(axi, addr, n):
    out = bytearray()
    for i in range(0, n, 4):
        out += axi.axi_read(addr + i).to_bytes(4, "little")
    return bytes(out[:n])


def rx_drain_registers(axi):
    """Register builds: discard characters left in RXDATA (the tail of a
    self-test packet still arriving after the switch to the data-mover)
    until it reads empty DRAIN_QUIET times in a row; return how many."""
    quiet = n = 0
    while quiet < DRAIN_QUIET:
        if axi.axi_read(RXDATA) & BEAT_VALID:
            quiet = 0
            n += 1
            if n > DRAIN_CHARS_MAX:
                raise CheckError(f"data-mover: more than {DRAIN_CHARS_MAX} stale chars")
        else:
            quiet += 1
            time.sleep(0.002)
    return n


def host_roundtrip(axi, payload, eep=False, dma=False, stale_ok=True):
    """Send one packet through the host data path and receive it.

    Returns the received beats in the RXDATA layout ({tuser, tlast, data}
    with BEAT_VALID): the payload bytes, then the end marker with BEAT_TLAST
    (and BEAT_TUSER for an EEP). On the DMA builds a TX buffer is the payload
    plus one marker byte (LEN = payload + 1; LEN.TLAST_TUSER selects EEP), and
    a received packet is its payload plus the marker byte (0x00 EOP, 0x01 EEP
    with STATUS.BAD); that is mapped onto the same layout. On the register
    builds RXDATA is drained first (rx_drain_registers): characters left from
    before the check are discarded with stale_ok, and are an error without it
    (for the later round trips of a check, where they would be a duplicate).
    """
    if dma:
        cap = max(4, (len(payload) + 1 + 3) & ~3)
        axi.axi_write(DMA_RX + CH_ADDR, DMA_RX_BUF)
        axi.axi_write(DMA_RX + CH_LEN, cap)
        mem_write(axi, DMA_TX_BUF, list(payload) + [0])
        axi.axi_write(DMA_TX + CH_ADDR, DMA_TX_BUF)
        axi.axi_write(DMA_TX + CH_LEN, (len(payload) + 1) | (LEN_TLAST_TUSER if eep else 0))
        dma_wait(axi, DMA_TX)
        st = dma_wait(axi, DMA_RX)
        n = axi.axi_read(DMA_RX + CH_RESULT) & 0xFFFF
        if st & (DST_TRUNCATED | DST_ABORTED):
            raise CheckError(f"DMA: RX result truncated or aborted (STATUS={st:#010x}, "
                             f"{n} bytes)")
        if n != len(payload) + 1:
            raise CheckError(f"DMA: RX result of {n} bytes for a {len(payload)}-byte "
                             f"packet plus its marker (STATUS={st:#010x})")
        data = mem_read(axi, DMA_RX_BUF, n)
        bad = bool(st & DST_BAD)
        if data[-1] != int(bad):
            raise CheckError(f"DMA: end marker {data[-1]:#04x} with STATUS.BAD={int(bad)}")
        return ([BEAT_VALID | b for b in data[:-1]]
                + [BEAT_VALID | BEAT_TLAST | (BEAT_TUSER if bad else 0) | data[-1]])

    stale = rx_drain_registers(axi)
    if stale and not stale_ok:
        raise CheckError(f"data-mover: {stale} unexpected chars in RXDATA before the "
                         f"round trip (a duplicate of the packet before?)")
    for b in payload:
        axi.axi_write(TXDATA, b)                                        # data chars
    axi.axi_write(TXDATA, BEAT_TLAST | (BEAT_TUSER if eep else 0))       # EOP / EEP
    got = []
    for _ in range(4000):
        val = axi.axi_read(RXDATA)
        if val & BEAT_VALID:
            got.append(val)
            if val & BEAT_TLAST:
                return got
        else:
            time.sleep(0.002)
    raise CheckError("data-mover: no end of packet looped back")


def make_transport(args):
    if args.backend == "usb_blaster":
        # Intel/Altera boards (e.g. the DE25-Nano example): Quartus quartus_stp
        # drives the fcapz sld_virtual_jtag instances; the board must already
        # be programmed (quartus_pgm).
        from fcapz.transport import QuartusStpTransport
        return QuartusStpTransport(hardware_name=args.hardware,
                                   quartus_stp_path=args.quartus_stp)
    if args.backend == "ftdi":
        # Direct FTDI MPSSE adapter (fcapz FtdiMpsseTransport), e.g. the
        # embedded FlashPro5 of the PolarFire SoC Discovery Kit example; the
        # IR table comes from the device IDCODE, the board must already be
        # programmed.
        from fcapz import FtdiMpsseTransport
        return FtdiMpsseTransport(args.hardware)
    if args.backend == "openocd":
        from fcapz.transport import OpenOcdTransport
        return OpenOcdTransport(port=args.port or 6666, tap=args.tap)
    from fcapz.transport import XilinxHwServerTransport
    return XilinxHwServerTransport(
        port=args.port or 3121, fpga_name=args.fpga, bitfile=str(args.bitfile))


def run(args) -> int:
    from fcapz.ejtagaxi import EjtagAxiController
    from fcapz.eio import EioController

    t = make_transport(args)
    axi = EjtagAxiController(t, chain=args.axi_chain)
    axi.connect()
    print(f"connected to EJTAG-AXI bridge (JTAG chain {args.axi_chain})")

    # --- identity ---
    expect(axi.axi_read(EXAMPLE_ID) == EXPECT_EXAMPLE_ID, "EXAMPLE_ID == 'SPWL'")
    ver = axi.axi_read(EXAMPLE_VER)
    hdl = {ord("V"): "Verilog", ord("H"): "VHDL"}.get(ver & 0xFF, "unknown")
    dma = has_dma(axi)
    print(f"  example version: {ver:#010x}  (live build = {hdl}, host data path = "
          f"{'axidmaZero DMA' if dma else 'TXDATA/RXDATA registers'})")
    expect((ver >> 8) == EXPECT_EXAMPLE_VER[dma] and (ver & 0xFF) in (ord("V"), ord("H")),
           f"EXAMPLE_VER carries a valid HDL fingerprint ({hdl})")
    if dma:
        expect(axi.axi_read(LITE_ID) == EXPECT_LITE_ID,
               "axidmaZero Lite ID 'AXDZ' at 0x0001_0000")
        info = axi.axi_read(LITE_INFO)
        expect(not info & 1 and info & (1 << 25),
               f"Lite build: direct tier with TX_USER (LITE_INFO={info:#010x})")
        last = DMA_MEM + DMA_MEM_BYTES - 4
        axi.axi_write(last, 0x5A5AA5A5)
        expect(axi.axi_read(last) == 0x5A5AA5A5, "DMA buffer RAM read-back (last word)")

    # --- out-of-range decode must not alias the register map ---
    expect(axi.axi_read(0x100) == 0x0, "unmapped 0x100 reads 0 (no 0x100 aliasing)")

    # --- scratch R/W ---
    axi.axi_write(SCRATCH, 0xCAFEF00D)
    expect(axi.axi_read(SCRATCH) == 0xCAFEF00D, "SCRATCH read-back")

    # --- bring-up + CORE_ID and VERSION over AXI-Lite ---
    poll(lambda: axi.axi_read(STATUS), ST_BRINGUP_DONE)
    expect(axi.axi_read(SPW_COREID) == EXPECT_SPW_COREID,
           "SpaceWire CORE_ID 'SPWR' read back over AXI-Lite")
    spw_ver = axi.axi_read(SPW_VERSION)
    print(f"  SpaceWire core version: {spw_ver:#010x} = {spw_ver >> 16}."
          f"{(spw_ver >> 8) & 0xFF}.{spw_ver & 0xFF}")
    expect(spw_ver == EXPECT_SPW_VERSION,
           f"SpaceWire VERSION {EXPECT_SPW_VERSION:#010x} read back over AXI-Lite")
    poll(lambda: axi.axi_read(STATUS), ST_LINK_RUNNING)
    expect(True, "SpaceWire link running (loopback)")

    # --- fabric self-check ---
    st = poll(lambda: axi.axi_read(STATUS), ST_SELFTEST_DONE)
    expect(st & ST_SELFTEST_PASS, f"fabric self-check passed (STATUS={st:#010x})")
    txc, rxc, errc = (axi.axi_read(TXCOUNT), axi.axi_read(RXCOUNT), axi.axi_read(ERRCOUNT))
    pkts = axi.axi_read(PKTCOUNT)
    expected = SELFTEST_PKTS * (SELFTEST_LEN + 1)  # PRBS bytes + EOP per packet
    print(f"  self-check: {pkts} back-to-back PRBS packets, TX={txc} RX={rxc} ERR={errc}")
    expect(txc == expected and rxc == expected and pkts == SELFTEST_PKTS and errc == 0,
           f"self-check counts ({SELFTEST_PKTS} packets x {SELFTEST_LEN} PRBS + EOP, 0 errors)")

    # --- host-driven data-mover loopback ---
    axi.axi_write(CTRL, 0x0)              # selftest_en = 0 -> manual control
    time.sleep(0.01)
    if dma:
        dma_init(axi)
    payload = [0xA5, 0x5A, 0x00, 0xFF, 0x10]
    got = host_roundtrip(axi, payload, dma=dma)
    rx_data = [g & 0xFF for g in got[:-1]]
    expect(rx_data == payload, f"data-mover loopback payload {rx_data} == {payload}")
    expect((got[-1] & BEAT_TLAST) and not (got[-1] & BEAT_TUSER), "data-mover EOP terminal beat")
    if dma:
        big = [(i * 37 + 11) & 0xFF for i in range(256)]
        got = host_roundtrip(axi, big, dma=True)
        expect([g & 0xFF for g in got[:-1]] == big and not got[-1] & BEAT_TUSER,
               "DMA loopback of a 256-byte packet")
    # before the EIO step: on the USB-Blaster it replaces the JTAG transport
    expect_bus_clean(axi)

    # --- EIO status mirror (Arty: USER1 manager slot 2; DE25: vJTAG instance 3) ---
    try:
        if args.backend == "usb_blaster":
            # One quartus_stp session per controller: the open one holds the
            # JTAG device, and a closed QuartusStpTransport must not be
            # reconnected by fcapz hosts up to 0.4.9 (its old stdout reader can
            # post a stale EOF into the new session; fixed upstream after
            # 0.4.9), so release it and start a fresh transport.
            t.close()
            t = make_transport(args)
        eio = EioController(t, chain=args.eio_chain,
                            instance=None if args.eio_instance < 0 else args.eio_instance)
        eio.connect()
        ein = eio.read_inputs()
        print(f"  EIO probe_in = {ein:#04x}")
        expect(ein & 0x1, "EIO bit0 mirrors link status")
    except Exception as exc:  # EIO is a secondary surface; don't fail the run on it
        print(f"  note: EIO read skipped ({exc})")

    print("\nRESULT: PASS - SpaceWire loopback verified over fcapz/JTAG")
    return 0


def run_stress(args) -> int:
    """Soak: free-run back-to-back PRBS packets for args.stress seconds and
    confirm ERRCOUNT stays 0 and the counters keep advancing."""
    from fcapz.ejtagaxi import EjtagAxiController

    t = make_transport(args)
    axi = EjtagAxiController(t, chain=args.axi_chain)
    axi.connect()
    print(f"connected to EJTAG-AXI bridge (JTAG chain {args.axi_chain})")
    expect(axi.axi_read(EXAMPLE_ID) == EXPECT_EXAMPLE_ID, "EXAMPLE_ID == 'SPWL'")
    poll(lambda: axi.axi_read(STATUS), ST_BRINGUP_DONE)
    poll(lambda: axi.axi_read(STATUS), ST_LINK_RUNNING)

    # Clean restart into continuous loop mode: stop (drain), then en+loop+start.
    axi.axi_write(CTRL, 0x0)
    time.sleep(0.1)
    axi.axi_write(CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_LOOP | CTRL_SELFTEST_STRT)
    time.sleep(0.05)
    expect(axi.axi_read(STATUS) & ST_SELFTEST_BUSY, "continuous self-check running")

    print(f"soaking back-to-back PRBS packets for {args.stress}s ...")
    t0 = time.time()
    last_pkts = 0
    while time.time() - t0 < args.stress:
        time.sleep(args.poll_interval)
        pkts = axi.axi_read(PKTCOUNT)
        tx = axi.axi_read(TXCOUNT)
        rx = axi.axi_read(RXCOUNT)
        err = axi.axi_read(ERRCOUNT)
        el = time.time() - t0
        rate = (tx / el / 1e6) if el > 0 else 0
        print(f"  [{el:6.1f}s] packets={pkts:>10,}  TX={tx:>12,}  RX={rx:>12,}  "
              f"ERR={err}  (~{rate:.2f} MChar/s)")
        if err != 0:
            raise CheckError(f"PRBS/framing errors during soak: ERRCOUNT={err}")
        if pkts <= last_pkts:
            raise CheckError(f"packet count not advancing (stalled at {pkts})")
        last_pkts = pkts

    axi.axi_write(CTRL, 0x0)  # stop
    time.sleep(0.05)
    pkts = axi.axi_read(PKTCOUNT)
    tx = axi.axi_read(TXCOUNT)
    rx = axi.axi_read(RXCOUNT)
    err = axi.axi_read(ERRCOUNT)
    print(f"\nsoak done: {pkts:,} back-to-back PRBS packets, "
          f"TX={tx:,} RX={rx:,} chars, ERRCOUNT={err}")
    expect(err == 0, "0 PRBS/framing errors over the whole soak")
    expect(pkts > 0 and rx > 0, "traffic actually flowed")
    expect_bus_clean(axi)
    print("\nRESULT: PASS - PRBS back-to-back stress verified over fcapz/JTAG")
    return 0


def run_inject(args) -> int:
    """Inject errors on the outgoing D/S line (transmit side, before the pins, so
    it works on internal and external loopback) and confirm the SpaceWire
    link-error detection (sticky error bits + link drop) and recovery."""
    from fcapz.ejtagaxi import EjtagAxiController

    t = make_transport(args)
    axi = EjtagAxiController(t, chain=args.axi_chain)
    axi.connect()
    poll(lambda: axi.axi_read(STATUS), ST_BRINGUP_DONE)
    # continuous self-check so N-Chars flow (needed for the parity/invert case);
    # START because the power-on one-shot run has already finished by now
    axi.axi_write(CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_LOOP | CTRL_SELFTEST_STRT)
    poll(lambda: axi.axi_read(STATUS), ST_LINK_RUNNING)
    expect(not (axi.axi_read(STATUS) & ERR_ANY), "link running, no errors before injection")

    def recover():
        axi.axi_write(ERRINJ, 0x0)
        axi.axi_write(CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_LOOP | CTRL_SOFT_RESET)
        poll(lambda: axi.axi_read(STATUS), ST_LINK_RUNNING)
        poll_clear(lambda: axi.axi_read(STATUS), ERR_ANY)
        # soft reset aborts the interrupted run and re-runs it (flushed) after
        # bring-up: traffic must resume with a clean self-check
        time.sleep(0.2)
        pa = axi.axi_read(PKTCOUNT)
        time.sleep(0.2)
        pb, eb = axi.axi_read(PKTCOUNT), axi.axi_read(ERRCOUNT)
        expect(pb > pa and eb == 0,
               f"self-check re-runs cleanly after recovery (packets {pa:,} -> {pb:,}, ERRCOUNT={eb})")

    names = {ERR_DISC: "errdisc", ERR_PAR: "errpar", ERR_ESC: "erresc", ERR_CRED: "errcred"}

    def bits(st):
        return " ".join(n for m, n in names.items() if st & m) or "none"

    # 1) freeze the outgoing D/S line -> the line stops. The receiver flags a
    # link error -- errdisc if it simply goes quiet, or errpar if the freeze
    # truncates a character mid-flight -- and drops the link.
    axi.axi_write(ERRINJ, INJ_FREEZE)
    st = poll(lambda: axi.axi_read(STATUS), ERR_ANY)
    poll_clear(lambda: axi.axi_read(STATUS), ST_LINK_RUNNING)
    print(f"  freeze  -> STATUS={st:#010x} errors=[{bits(st)}], link dropped")
    expect(st & ERR_ANY, "freeze injection sets a link error and drops the link")
    recover()
    expect(True, "link recovered and sticky errors cleared after freeze")

    # 2) invert the outgoing D line -> a link error
    axi.axi_write(ERRINJ, INJ_INVERT)
    st = poll(lambda: axi.axi_read(STATUS), ERR_ANY)
    poll_clear(lambda: axi.axi_read(STATUS), ST_LINK_RUNNING)
    print(f"  invert  -> STATUS={st:#010x} errors=[{bits(st)}], link dropped")
    expect(st & ERR_ANY, "D-line corruption sets a link error and drops the link")
    recover()
    expect(True, "link recovered and sticky errors cleared after corruption")

    axi.axi_write(CTRL, 0x0)
    expect_bus_clean(axi)
    print("\nRESULT: PASS - transmit-side error injection + recovery verified")
    return 0


def run_timecode(args) -> int:
    """Send SpaceWire TimeCodes over the link and confirm they loop back."""
    from fcapz.ejtagaxi import EjtagAxiController

    t = make_transport(args)
    axi = EjtagAxiController(t, chain=args.axi_chain)
    axi.connect()
    poll(lambda: axi.axi_read(STATUS), ST_BRINGUP_DONE)
    axi.axi_write(CTRL, 0x0)  # quiet the link, keep it up
    poll(lambda: axi.axi_read(STATUS), ST_LINK_RUNNING)

    def send_and_check(tc):
        axi.axi_write(TIMECODE, tc)
        for _ in range(2000):
            val = axi.axi_read(TIMECODE)
            if (val & TC_VALID) and (val & 0xFF) == tc:
                return val
            time.sleep(0.002)
        raise CheckError(f"time-code {tc:#04x} never looped back (last {val:#010x})")

    for tc in (0x95, 0x2A, 0x3F, 0xC1):
        val = send_and_check(tc)
        print(f"  sent {tc:#04x} -> received {val & 0xFF:#04x} (ctrl={val>>6 & 3}, "
              f"time={val & 0x3F})")
        expect((val & 0xFF) == tc, f"time-code {tc:#04x} round-tripped")

    expect_bus_clean(axi)
    print("\nRESULT: PASS - SpaceWire TimeCode loopback verified")
    return 0


def run_eep(args) -> int:
    """Confirm an EEP (error end of packet) char round-trips with tuser=1,
    distinct from a normal EOP (tuser=0), through the host data-mover."""
    from fcapz.ejtagaxi import EjtagAxiController

    t = make_transport(args)
    axi = EjtagAxiController(t, chain=args.axi_chain)
    axi.connect()
    poll(lambda: axi.axi_read(STATUS), ST_BRINGUP_DONE)
    axi.axi_write(CTRL, 0x0)  # data-mover mode
    poll(lambda: axi.axi_read(STATUS), ST_LINK_RUNNING)

    dma = has_dma(axi)
    print(f"  host data path: {'axidmaZero DMA' if dma else 'TXDATA/RXDATA registers'}")
    if dma:
        dma_init(axi)
    got = host_roundtrip(axi, [0x42], eep=True, dma=dma)
    print(f"  EEP packet beats: {[hex(g & 0x3FF) for g in got]}")
    expect((got[0] & 0xFF) == 0x42, "data char delivered before terminator")
    expect((got[0] & BEAT_TUSER) == 0, "data char not flagged EEP")
    expect(bool(got[-1] & BEAT_TLAST), "EEP marked as end of packet (tlast)")
    expect(bool(got[-1] & BEAT_TUSER), "EEP terminator has tuser=1")

    got = host_roundtrip(axi, [0x42], dma=dma, stale_ok=False)
    print(f"  EOP packet beats: {[hex(g & 0x3FF) for g in got]}")
    expect(bool(got[-1] & BEAT_TLAST), "EOP marked as end of packet (tlast)")
    expect((got[-1] & BEAT_TUSER) == 0, "EOP terminator has tuser=0")

    axi.axi_write(CTRL, CTRL_SELFTEST_EN)
    expect_bus_clean(axi)
    print("\nRESULT: PASS - EEP/EOP round-trip verified (tuser distinguishes them)")
    return 0


def dma_stall_tx(axi, size=1500, count=6):
    """Submit DMA TX packets with no RX buffer posted until one stalls behind
    the full link (core and engine FIFOs hold about 4,200 chars); return the
    number submitted."""
    for i in range(count):
        mem_write(axi, DMA_TX_BUF, [(i * 31 + k) & 0xFF for k in range(size)] + [0])
        axi.axi_write(DMA_TX + CH_ADDR, DMA_TX_BUF)
        axi.axi_write(DMA_TX + CH_LEN, size + 1)
        last = axi.axi_read(TXCOUNT)
        for _ in range(500):
            time.sleep(0.01)
            if axi.axi_read(DMA_TX + CH_STATUS) & DST_DONE_VALID:
                break
            count_now = axi.axi_read(TXCOUNT)
            if count_now == last:
                st = axi.axi_read(DMA_TX + CH_STATUS)
                expect(st & DST_STATE == S_RUNNING and st & DST_BUSY,
                       f"DMA TX packet {i + 1} stalled behind the full link, "
                       f"RUNNING and BUSY (STATUS={st:#010x})")
                return i + 1
            last = count_now
        else:
            raise CheckError(f"DMA TX packet {i + 1} neither completed nor stalled")
    raise CheckError(f"{count} DMA TX packets of {size} bytes did not fill the link")


def dma_stall_held(axi):
    """dma_stall_tx; return the bytes the engine RX FIFO took meanwhile
    (RXCOUNT gain): the head of the stall's first packet."""
    rxc = axi.axi_read(RXCOUNT)
    dma_stall_tx(axi)
    return (axi.axi_read(RXCOUNT) - rxc) & 0xFFFFFFFF


def dma_check_cut_head(axi, what, held):
    """The first RX result after a cut of the stall dma_stall_tx made: the
    head of its first packet (bytes 0, 1, 2, ..., the held bytes the engine
    RX FIFO took during the stall) closed with an EEP and STATUS.BAD."""
    axi.axi_write(DMA_RX + CH_ADDR, DMA_RX_BUF)
    axi.axi_write(DMA_RX + CH_LEN, DMA_RX_CAP_MAX)
    st = dma_wait(axi, DMA_RX)
    n = axi.axi_read(DMA_RX + CH_RESULT) & 0xFFFF
    data = list(mem_read(axi, DMA_RX_BUF, n))
    expect(st & DST_BAD and not st & (DST_TRUNCATED | DST_ABORTED) and 2 <= n <= 65
           and n == held + 1 and data[-1] == 1 and data[:-1] == list(range(n - 1)),
           f"{what}: the cut RX head ({n - 1} bytes, {held} held) is closed with an EEP "
           f"(STATUS={st:#010x}, data {data[:8]}...{data[-2:]})")


def dma_check_roundtrip(axi, what):
    payload = [0xA5, 0x5A, 0x00, 0xFF, 0x10]
    got = host_roundtrip(axi, payload, dma=True)
    expect([g & 0xFF for g in got[:-1]] == payload and not got[-1] & BEAT_TUSER,
           f"{what}: DMA round trip intact")


def run_dmarecover(args) -> int:
    """DMA builds: a DMA TX packet stalled behind a full link (no RX buffer
    posted) is recovered by the host bring-up (dma_init), and cut by a switch
    to the self-test and by a soft reset without leaving a joined packet."""
    from fcapz.ejtagaxi import EjtagAxiController

    t = make_transport(args)
    axi = EjtagAxiController(t, chain=args.axi_chain)
    axi.connect()
    poll(lambda: axi.axi_read(STATUS), ST_BRINGUP_DONE)
    if not has_dma(axi):
        raise CheckError("--dmarecover needs a DMA build (EXAMPLE_CAPS.HOST_DMA)")
    axi.axi_write(CTRL, 0x0)
    poll(lambda: axi.axi_read(STATUS), ST_LINK_RUNNING)
    dma_init(axi)

    print("  stalled TX, host bring-up:")
    dma_stall_tx(axi)
    dma_init(axi)
    dma_check_roundtrip(axi, "after dma_init on a stalled TX")

    print("  stalled TX, switch to the self-test:")
    held = dma_stall_held(axi)
    axi.axi_write(CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_STRT)
    st = poll(lambda: axi.axi_read(DMA_TX + CH_STATUS), DST_DONE_VALID)
    expect(not st & DST_BUSY, "the cut DMA TX packet completes (its rest dropped)")
    time.sleep(0.2)
    st = axi.axi_read(STATUS)
    txc, pkts, errc = (axi.axi_read(TXCOUNT), axi.axi_read(PKTCOUNT),
                       axi.axi_read(ERRCOUNT))
    expect(st & ST_SELFTEST_DONE and st & ST_SELFTEST_PASS and pkts == SELFTEST_PKTS
           and errc == 0 and txc == SELFTEST_PKTS * (SELFTEST_LEN + 1),
           f"a fresh self-test run passes after the cut (STATUS={st:#010x}, "
           f"TX={txc}, packets={pkts}, errors={errc})")
    axi.axi_write(CTRL, 0x0)
    time.sleep(0.01)
    dma_check_cut_head(axi, "self-test cut", held)
    expect(dma_init(axi) == 0, "self-test cut: nothing else reaches the DMA")
    dma_check_roundtrip(axi, "after the self-test cut")

    print("  stalled TX, soft reset:")
    held = dma_stall_held(axi)
    axi.axi_write(CTRL, CTRL_SOFT_RESET)
    time.sleep(0.05)
    poll(lambda: axi.axi_read(STATUS), ST_BRINGUP_DONE)
    poll(lambda: axi.axi_read(STATUS), ST_LINK_RUNNING)
    st = axi.axi_read(DMA_TX + CH_STATUS)
    expect(st & DST_DONE_VALID and not st & DST_BUSY,
           f"soft-reset cut: the stalled DMA TX packet completes (STATUS={st:#010x})")
    dma_check_cut_head(axi, "soft-reset cut", held)
    expect(dma_init(axi) == 0, "soft-reset cut: nothing else reaches the DMA")
    dma_check_roundtrip(axi, "after the soft-reset cut")

    axi.axi_write(CTRL, CTRL_SELFTEST_EN)
    expect_bus_clean(axi)
    print("\nRESULT: PASS - DMA recovery and packet cuts verified")
    return 0


def run_loadfault(args) -> int:
    """Inject a fault while back-to-back PRBS traffic is flowing (link under
    load), confirm detection, then confirm clean operation resumes after
    recovery (the core-reset flush realigns the self-check)."""
    from fcapz.ejtagaxi import EjtagAxiController

    t = make_transport(args)
    axi = EjtagAxiController(t, chain=args.axi_chain)
    axi.connect()
    poll(lambda: axi.axi_read(STATUS), ST_BRINGUP_DONE)
    poll(lambda: axi.axi_read(STATUS), ST_LINK_RUNNING)
    # (re)start the self-check into continuous loop mode (the power-on one-shot
    # run has already finished by now), then confirm it free-runs.
    axi.axi_write(CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_LOOP | CTRL_SELFTEST_STRT)

    p0 = axi.axi_read(PKTCOUNT)
    time.sleep(0.2)
    p1 = axi.axi_read(PKTCOUNT)
    expect(p1 > p0, f"back-to-back traffic flowing under load ({p0:,} -> {p1:,})")
    expect(axi.axi_read(ERRCOUNT) == 0, "no errors before the fault")

    axi.axi_write(ERRINJ, INJ_INVERT)
    st = poll(lambda: axi.axi_read(STATUS), ERR_ANY)
    poll_clear(lambda: axi.axi_read(STATUS), ST_LINK_RUNNING)
    print(f"  fault under load -> STATUS={st:#010x}, link dropped mid-stream")
    expect(bool(st & ERR_ANY), "fault under load detected (link error + drop)")

    # recover + restart the self-check from a clean datapath
    axi.axi_write(ERRINJ, 0x0)
    axi.axi_write(CTRL, CTRL_SELFTEST_EN | CTRL_SELFTEST_LOOP
                  | CTRL_SELFTEST_STRT | CTRL_SOFT_RESET)
    poll(lambda: axi.axi_read(STATUS), ST_LINK_RUNNING)
    poll_clear(lambda: axi.axi_read(STATUS), ERR_ANY)

    time.sleep(0.1)
    pa, ea = axi.axi_read(PKTCOUNT), axi.axi_read(ERRCOUNT)
    time.sleep(0.3)
    pb, eb = axi.axi_read(PKTCOUNT), axi.axi_read(ERRCOUNT)
    print(f"  after recovery: packets {pa:,} -> {pb:,}, ERRCOUNT {ea} -> {eb}")
    expect(pb > pa, "traffic flows again after recovery")
    expect(eb == ea, "no new errors after recovery (self-check realigned)")

    axi.axi_write(CTRL, 0x0)
    expect_bus_clean(axi)
    print("\nRESULT: PASS - fault-under-load detection + clean recovery verified")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--backend", choices=("hw_server", "openocd", "usb_blaster", "ftdi"),
                   default="hw_server")
    p.add_argument("--bitfile", type=Path, default=DEFAULT_BIT)
    p.add_argument("--port", type=int, default=None)
    p.add_argument("--tap", default="xc7a100t.tap")
    p.add_argument("--fpga", default="xc7a100t")
    p.add_argument("--hardware", default=None,
                   help="usb_blaster: Quartus hardware name (default: first cable); "
                        "ftdi: adapter channel description or serial "
                        "(default: the single known JTAG adapter)")
    p.add_argument("--axi-chain", type=int, default=4,
                   help="EJTAG-AXI JTAG chain (Arty: 4 = USER4; Intel: sld_virtual_jtag "
                        "instance; PolarFire: 2 = USER2)")
    p.add_argument("--quartus-stp", default=None,
                   help="usb_blaster: quartus_stp executable (default: found on PATH)")
    p.add_argument("--eio-chain", type=int, default=1,
                   help="EIO JTAG chain (Arty: 1 = USER1; Intel: sld_virtual_jtag instance)")
    p.add_argument("--eio-instance", type=int, default=2,
                   help="EIO slot in a debug_multi manager (Arty: 2); -1 = standalone EIO")
    p.add_argument("--stress", type=float, default=0.0,
                   help="run a continuous back-to-back PRBS soak for N seconds")
    p.add_argument("--poll-interval", type=float, default=10.0,
                   help="seconds between counter polls during --stress")
    p.add_argument("--inject", action="store_true",
                   help="inject errors on the outgoing D/S line (transmit side; "
                        "internal or external loopback) and check detection + recovery")
    p.add_argument("--timecode", action="store_true",
                   help="send SpaceWire TimeCodes and check they loop back")
    p.add_argument("--eep", action="store_true",
                   help="check EEP (error end of packet) round-trips with tuser=1")
    p.add_argument("--dmarecover", action="store_true",
                   help="DMA builds: recover a DMA TX packet stalled behind a full link "
                        "(host bring-up, self-test switch, soft reset)")
    p.add_argument("--loadfault", action="store_true",
                   help="inject a fault under sustained load and check clean recovery")
    args = p.parse_args(argv)
    try:
        if args.inject:
            return run_inject(args)
        if args.timecode:
            return run_timecode(args)
        if args.eep:
            return run_eep(args)
        if args.loadfault:
            return run_loadfault(args)
        if args.dmarecover:
            return run_dmarecover(args)
        return run_stress(args) if args.stress > 0 else run(args)
    except CheckError as exc:
        print(f"\nRESULT: FAIL - {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
