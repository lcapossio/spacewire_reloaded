# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Leonardo Capossio - bard0 design
# Author: Leonardo Capossio - bard0 design - hello@bard0.com

"""Bug 72 (Talha Demir's finding F2) on Talha's raw spwstream bench.

Upstream test_12_linkdis_cancels_discard asserts SpaceWire Light's documented
behaviour: a linkdis pulse after a link error cancels the TX discard, so the
tail of the aborted packet goes out as a packet of its own after relink.
Reloaded keeps discarding, so upstream test_12 fails by design and this test
asserts the opposite with the same stimulus.
"""

import cocotb
from cocotb.triggers import ClockCycles, FallingEdge, Timer

from test_spwstream import US, ErrMon, bring_link_up, packet, relink, setup


@cocotb.test()
async def test_linkdis_pulse_keeps_tx_discard(dut):
    partner, app = await setup(dut)
    err = ErrMon(dut)
    await bring_link_up(dut, partner)
    partner.max_outstanding = 8            # throttle the DUT: 8 chars per FCT
    pk = packet(40, 13)
    await app.write(pk + ["EOP"])
    await partner.wait_rx_chars(8, 100 * US)
    partner.send(("pause", 3000.0))        # disconnect while the DUT is mid-packet
    await err.wait("errdisc", 50 * US)
    n_at_err = len(partner.rx_chars)

    # Software reacts to the error by disabling and re-enabling the link.
    await FallingEdge(dut.clk)
    dut.linkdis.value = 1
    await ClockCycles(dut.clk, 4)
    await FallingEdge(dut.clk)
    dut.linkdis.value = 0
    await relink(dut, partner)
    await Timer(60 * US, unit="ns")
    tail = partner.rx_chars[n_at_err:]
    assert not tail, (
        f"DUT sent {len(tail)} chars of the aborted packet after the linkdis pulse "
        f"and relink: {tail[:4]} ... {tail[-2:]}")

    # The discard ended at the aborted packet's EOP: the next packet goes out whole.
    pk2 = packet(12, 12)
    await app.write(pk2 + ["EEP"])
    await partner.wait_rx_chars(n_at_err + 13, 200 * US)
    assert partner.rx_chars[n_at_err:] == [("D", b) for b in pk2] + [("EEP",)]
    partner.stop()
