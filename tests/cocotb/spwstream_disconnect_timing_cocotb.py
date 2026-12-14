# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Leonardo Capossio - bard0 design
# Author: Leonardo Capossio - bard0 design - hello@bard0.com

import cocotb
from cocotb.triggers import Event, RisingEdge, Timer, with_timeout

from test_spwstream import ErrMon, bring_link_up, now, setup


# Offsets across the 50 ns system-clock period in the 20 MHz suite.
RX_PHASES_NS = (0, 12, 24, 36, 48)
SHORT_GAPS_NS = (700, 725)


@cocotb.parametrize(gap_ns=SHORT_GAPS_NS, phase_ns=RX_PHASES_NS)
async def test_short_disconnect_gap_keeps_link_running(dut, gap_ns, phase_ns):
    partner, _ = await setup(dut)
    errors = ErrMon(dut)
    await bring_link_up(dut, partner)

    before_gap, after_gap = Event(), Event()
    partner.send(
        ("pause", phase_ns), ("null",), ("event", before_gap),
        ("pause", gap_ns - partner.bit_ns), ("event", after_gap), ("null",),
    )
    await with_timeout(before_gap.wait(), 20, "us")
    last_edge = partner.last_tx_transition_ns
    await with_timeout(after_gap.wait(), 20, "us")
    # Let the first bit of the resumed NULL reach the line.
    await Timer(1, unit="ns")
    assert partner.last_tx_transition_ns - last_edge == gap_ns

    await Timer(500, unit="ns")
    assert errors.count("errdisc") == 0, f"receiver disconnected during a {gap_ns} ns D/S gap"
    assert int(dut.running.value) == 1
    assert all(errors.count(name) == 0 for name in ("errpar", "erresc", "errcred"))
    partner.stop()


@cocotb.parametrize(phase_ns=RX_PHASES_NS)
async def test_disconnect_by_1000_ns_of_silence(dut, phase_ns):
    partner, _ = await setup(dut)
    await bring_link_up(dut, partner)

    silence = Event()
    partner.send(("pause", phase_ns), ("null",), ("event", silence), ("pause", 3000))
    await with_timeout(silence.wait(), 20, "us")
    last_edge = partner.last_tx_transition_ns
    await with_timeout(RisingEdge(dut.errdisc), 1200, "ns")

    elapsed = now() - last_edge
    dut._log.info("D/S silence to errdisc: %.0f ns", elapsed)
    assert 727 <= elapsed <= 1000, f"disconnect at {elapsed} ns outside the 727–1000 ns window"
    partner.stop()
