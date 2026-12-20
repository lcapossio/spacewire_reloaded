# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Leonardo Capossio - bard0 design
# Author: Leonardo Capossio - bard0 design - hello@bard0.com
"""Pytest entry point for the Arty loopback example functional sim (Icarus)."""

import os
import sys
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# By file location, not as a package: an installed package named "scripts"
# must not shadow the repo's.
sys.path.insert(0, str(ROOT / "scripts"))
import axidmazero_gen  # noqa: E402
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


def _host_script():
    import importlib.util
    path = Path(__file__).resolve().parent.parent / "host_loopback_test.py"
    spec = importlib.util.spec_from_file_location("host_loopback_test", path)
    host = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(host)
    return host


class _FakeDmaBus:
    """Bus of a DMA build whose RX channel reports a given result."""

    def __init__(self, host, n, data, status):
        self.h, self.n, self.data, self.status = host, n, bytes(data), status

    def axi_write(self, addr, value):
        pass

    def axi_read(self, addr):
        h = self.h
        if addr == h.DMA_TX + h.CH_STATUS:
            return h.S_RUNNING | h.DST_DONE_VALID
        if addr == h.DMA_RX + h.CH_STATUS:
            return h.S_RUNNING | h.DST_DONE_VALID | self.status
        if addr == h.DMA_RX + h.CH_RESULT:
            return self.n
        off = addr - h.DMA_RX_BUF
        raw = self.data + bytes(8)
        return int.from_bytes(raw[off:off + 4], "little") if off >= 0 else 0


def test_spw_arty_host_dma_result_checks_verilog():
    """host_roundtrip (host_loopback_test.py) on the DMA builds rejects a
    malformed RX result: truncated or aborted, a length that is not the
    payload plus its marker (a stale packet), or an end marker that does
    not match STATUS.BAD."""
    host = _host_script()
    payload = [0x11, 0x22, 0x33]
    good = host.host_roundtrip(_FakeDmaBus(host, 4, payload + [0], 0), payload, dma=True)
    assert [b & 0xFF for b in good] == payload + [0]
    assert good[-1] & host.BEAT_TLAST and not good[-1] & host.BEAT_TUSER
    eep = host.host_roundtrip(_FakeDmaBus(host, 4, payload + [1], host.DST_BAD),
                              payload, eep=True, dma=True)
    assert eep[-1] & host.BEAT_TUSER
    bad_results = {
        "truncated": (4, payload + [0], host.DST_TRUNCATED),
        "aborted": (4, payload + [0], host.DST_ABORTED),
        "stale longer packet": (6, [9, 9, 9, 9, 9, 0], 0),
        "short packet": (2, [0x11, 0], 0),
        "EEP marker without BAD": (4, payload + [1], 0),
        "EOP marker with BAD": (4, payload + [0], host.DST_BAD),
        "marker not 0 or 1": (4, payload + [7], 0),
    }
    for what, (n, data, status) in bad_results.items():
        with pytest.raises(host.CheckError):
            host.host_roundtrip(_FakeDmaBus(host, n, data, status), payload, dma=True)
            pytest.fail(f"accepted a {what} result")


class _FakeLiteDma:
    """Bus of a DMA build for host_loopback_test.dma_init: a model of the TX
    and RX channels. backlog stale packets wait in the link, each completing
    a posted RX buffer after busy_reads STATUS reads; late ones arrive just
    as the first scratch buffer is cancelled; one more can arrive on RX
    STATUS read number arrive_at; an RX STOP completes the posted buffer if
    a packet is arriving (else leaves it pending) and can end in FAULT; a
    TX transfer in flight (tx_busy) stops only once the backlog is drained;
    held_result starts RX with a completed result the caller has read;
    stopping starts RX in STOPPING for busy_reads STATUS reads, then a packet
    arriving completes the posted buffer before the next read shows
    QUIESCENT.
    completed counts the packets that went into a buffer the host posted."""

    def __init__(self, host, backlog=0, late=0, stop_faults=False, busy=False,
                 busy_reads=0, tx_busy=False, arrive_at=None, held_result=False,
                 stopping=False):
        self.h = host
        self.state, self.busy, self.done = host.S_RUNNING, busy, held_result
        self.backlog, self.late, self.stop_faults = backlog, late, stop_faults
        self.busy_reads, self.wait = busy_reads, busy_reads
        self.tx_state = host.S_RUNNING
        self.tx_busy = tx_busy
        self.arrive_at, self.reads = arrive_at, 0
        self.rxcount = self.resets = self.completed = 0
        if stopping:
            self.state = host.S_STOPPING

    def _complete(self):
        self.busy, self.done = False, True
        self.backlog -= 1
        self.rxcount += 1
        self.completed += 1

    def axi_write(self, addr, value):
        h = self.h
        if addr == h.DMA_TX + h.CH_CMD:
            if value == h.Q_STOP:
                self.tx_state = h.S_STOPPING
            elif value == h.Q_RESET:
                self.tx_state, self.tx_busy = h.S_DISABLED, False
            elif value == h.Q_ENABLE:
                self.tx_state = h.S_RUNNING
        elif addr == h.DMA_RX + h.CH_CMD:
            if value == h.Q_STOP:
                if self.busy and self.backlog:
                    self._complete()
                self.state = h.S_FAULT if self.stop_faults else h.S_QUIESCENT
            elif value == h.Q_RESET:
                self.state, self.busy, self.done = h.S_DISABLED, False, False
                self.resets += 1
                self.backlog, self.late = self.backlog + self.late, 0
            elif value == h.Q_ENABLE:
                self.state = h.S_RUNNING
        elif addr == h.DMA_RX + h.CH_LEN:
            self.busy, self.done, self.wait = True, False, self.busy_reads

    def axi_read(self, addr):
        h = self.h
        if addr == h.DMA_TX + h.CH_STATUS:
            if self.tx_state == h.S_STOPPING and not self.backlog:
                self.tx_state, self.tx_busy = h.S_QUIESCENT, False
            return (self.tx_state | h.DST_MEM_QUIET | h.DST_STREAM_QUIET |
                    (h.DST_BUSY if self.tx_busy else 0))
        if addr == h.DMA_RX + h.CH_STATUS:
            self.reads += 1
            if self.reads == self.arrive_at:
                self.backlog += 1
            if self.state == h.S_STOPPING:
                if self.wait:                    # still STOPPING
                    self.wait -= 1
                    return (h.S_STOPPING | (h.DST_BUSY if self.busy else 0) |
                            (h.DST_DONE_VALID if self.done else 0))
                if self.busy and self.backlog:
                    self._complete()
                    return h.S_STOPPING | h.DST_DONE_VALID
                self.state = h.S_QUIESCENT
            if self.state == h.S_RUNNING and self.busy and self.backlog:
                if self.wait:
                    self.wait -= 1
                else:
                    self._complete()
            return (self.state | h.DST_MEM_QUIET | h.DST_STREAM_QUIET |
                    (h.DST_BUSY if self.busy else 0) |
                    (h.DST_DONE_VALID if self.done else 0))
        if addr == h.RXCOUNT:
            return self.rxcount
        if addr == h.STATUS:
            return h.ST_RX_AVAIL if self.backlog else 0
        return 0


class _FakeRegLoop:
    """Bus of a register build for host_loopback_test.host_roundtrip: TXDATA
    beats loop back to RXDATA after the stale beats (the tail of a self-test
    packet still arriving after the switch to the data-mover); RXDATA reads
    numbered in gaps find nothing (the tail still on its way)."""

    def __init__(self, host, stale, gaps=()):
        self.h, self.rx, self.gaps, self.reads = host, list(stale), set(gaps), 0

    def axi_write(self, addr, value):
        if addr == self.h.TXDATA:
            self.rx.append(value)

    def axi_read(self, addr):
        if addr != self.h.RXDATA:
            return 0
        self.reads += 1
        if self.reads in self.gaps or not self.rx:
            return 0
        return self.h.BEAT_VALID | self.rx.pop(0)


def test_spw_arty_host_register_roundtrip_stale_verilog():
    """host_loopback_test.host_roundtrip on a register build: characters
    left over from the self-test (a packet tail, possibly still arriving)
    are drained, not returned as the looped-back packet."""
    host = _host_script()
    host.time = types.SimpleNamespace(sleep=lambda s: None, time=time.time,
                                      monotonic=time.monotonic)
    tail = [0xAB, 0xED, 0xCE, host.BEAT_TLAST]
    for gaps in ((), (2,), (2, 3, 4)):
        bus = _FakeRegLoop(host, tail, gaps)
        got = host.host_roundtrip(bus, [0x42], eep=True)
        assert [g & 0x3FF for g in got] == [0x42, host.BEAT_TLAST | host.BEAT_TUSER], (
            f"gaps {gaps}: {[hex(g & 0x3FF) for g in got]}")
    # Later round trips of a check must find RXDATA empty: anything there (a
    # duplicate of the packet before) is an error, not stale traffic.
    bus = _FakeRegLoop(host, [0x42, host.BEAT_TLAST | host.BEAT_TUSER])
    with pytest.raises(host.CheckError):
        host.host_roundtrip(bus, [0x42], stale_ok=False)
        pytest.fail("a duplicate packet drained as stale traffic")
    assert len(host.host_roundtrip(_FakeRegLoop(host, []), [0x42], stale_ok=False)) == 2


class _FakeStallBus:
    """Bus of a DMA build for host_loopback_test.dma_stall_tx: TX packets go
    out until TXCOUNT stops; RX STATUS state is tx_state (FAULT or RUNNING)
    with BUSY set."""

    def __init__(self, host, tx_state, moved=1):
        self.h, self.tx_state, self.moved = host, tx_state, moved
        self.txcount = 0

    def axi_write(self, addr, value):
        pass

    def axi_read(self, addr):
        h = self.h
        if addr == h.DMA_TX + h.CH_STATUS:
            return self.tx_state | h.DST_BUSY
        if addr == h.TXCOUNT:
            if self.moved:
                self.moved -= 1
                self.txcount += 100
            return self.txcount
        return 0


def test_spw_arty_host_dma_stall_verilog():
    """host_loopback_test.dma_stall_tx takes a TX transfer as stalled behind
    the full link only while the channel is RUNNING with BUSY set: a FAULT
    with BUSY set is not backpressure."""
    host = _host_script()
    host.time = types.SimpleNamespace(sleep=lambda s: None, time=time.time,
                                      monotonic=time.monotonic)
    host.mem_write = lambda axi, addr, data: None
    assert host.dma_stall_tx(_FakeStallBus(host, host.S_RUNNING)) == 1
    with pytest.raises(host.CheckError):
        host.dma_stall_tx(_FakeStallBus(host, host.S_FAULT))
        pytest.fail("a FAULT with BUSY set taken as a stall")


def test_spw_arty_host_dma_init_drain_verilog():
    """host_loopback_test.dma_init against a model of the channels: a backlog
    of more stale packets than poll iterations is drained (also when each
    takes a poll to complete, and when a TX STOP waits for all of them);
    packets arriving as the scratch buffer is cancelled start another drain
    round; a STOP that ends in FAULT is recovered (no wait for QUIESCENT); a
    result the caller already holds is not counted; one packet arriving at
    any point (each RX STATUS read in turn) is drained and counted. The
    count returned is exactly the packets drained."""
    host = _host_script()
    host.time = types.SimpleNamespace(sleep=lambda s: None, time=time.time,
                                      monotonic=time.monotonic)
    cases = {"backlog of 3000 packets": dict(backlog=3000),
             "3000 packets, one BUSY read each": dict(backlog=3000, busy_reads=1),
             "TX STOP behind 3000 packets": dict(backlog=3000, tx_busy=True),
             "TX STOP behind 3000 packets, one BUSY read each":
                 dict(backlog=3000, tx_busy=True, busy_reads=1),
             "packets arriving at the cancel": dict(backlog=2, late=3),
             "STOP ending in FAULT": dict(busy=True, stop_faults=True),
             "a result already held": dict(held_result=True),
             "an earlier buffer still posted, one packet":
                 dict(busy=True, backlog=1, busy_reads=1),
             "an earlier buffer still posted, two packets":
                 dict(busy=True, backlog=2, busy_reads=1),
             "RX STOPPING at entry, a packet completes it":
                 dict(stopping=True, busy=True, backlog=1, busy_reads=1),
             "RX STOPPING at entry, a packet completes it a read later":
                 dict(stopping=True, busy=True, backlog=1, busy_reads=2),
             "RX STOPPING at entry, nothing arriving":
                 dict(stopping=True, busy=True, busy_reads=1),
             "RX STOPPING at entry with a result held":
                 dict(stopping=True, held_result=True, busy_reads=1)}
    for busy_reads in (0, 1):
        reads = _FakeLiteDma(host, backlog=1, busy_reads=busy_reads)
        host.dma_init(reads)
        for n in range(1, reads.reads + 1):
            cases[f"one packet at RX STATUS read {n} (BUSY reads {busy_reads})"] = dict(
                backlog=1, busy_reads=busy_reads, arrive_at=n)
    for what, kw in cases.items():
        bus = _FakeLiteDma(host, **kw)
        stale = host.dma_init(bus)
        assert not bus.backlog, f"{what}: {bus.backlog} stale packets left"
        assert stale == bus.completed, f"{what}: {stale} counted, {bus.completed} drained"
        assert bus.state == host.S_RUNNING and not bus.busy, f"{what}: RX not idle"
        assert bus.tx_state == host.S_RUNNING and not bus.tx_busy, f"{what}: TX not idle"


def test_spw_arty_dma_ram_axi_verilog():
    """The DMA buffer RAM's AXI4 slave on its own (spw_dma_ram_axi_tb)."""
    test_dir = Path(__file__).resolve().parent
    rtl = test_dir.parent / "rtl"
    run_icarus(
        top="spw_dma_ram_axi_tb",
        test_module="spw_dma_ram_axi_cocotb",
        verilog_sources=[rtl / "spw_dma_ram.v", rtl / "spw_dma_ram_axi.v",
                         test_dir / "spw_dma_ram_axi_tb.v"],
        test_dir=test_dir,
        build_dir=ROOT / "build" / "cocotb" / "spw_arty_dma_ram_axi_verilog",
    )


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
