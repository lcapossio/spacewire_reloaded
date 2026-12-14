# Arty A7-100T SpaceWire Loopback Example

Hardware-validation design for **SpaceWire Reloaded** on the Digilent
Arty A7-100T (`xc7a100tcsg324-1`). A single `spw_axi_top` SpaceWire link is run
in loopback and verified over JTAG with [fpgacapZero](https://github.com/lcapossio/fpgacapZero)
("fcapz"). The design is provided in **both Verilog and VHDL** and is
self-stimulating, so it lights its status LEDs and passes its self-check with no
host attached.

## What it does

`spw_axi_top` exposes an AXI4-Lite control/status interface and an AXI-Stream
N-Char data path. The example wraps it with a small engine (`spw_loopback_axi`)
that:

- is the **AXI-Lite master** that brings the link up (writes `CONTROL`/`TXDIVCNT`),
  reads back the SpaceWire `CORE_ID` and `VERSION`, and polls `STATUS`;
- owns the N-Char **AXI-Stream** TX/RX and runs either a fabric **self-check**
  (sends `SELFTEST_PKTS` back-to-back packets, each `SELFTEST_LEN` PRBS bytes +
  EOP, with the PRBS sequence continuing across packets so any dropped or
  duplicated char is caught, and checks the looped-back stream at link rate) or a
  host **data-mover** (push/pop N-Chars from the host). Each self-check run
  first flushes the receive side (discarding characters until the line has been
  quiet for 16 character times), so a run restarted after stopping mid-stream
  never checks the stale tail of the previous run. A START pulse or a soft reset
  aborts the current run on the spot (the checker stops at once, and a TX beat
  already offered to the core is held until accepted, per AXI-Stream); an
  unfinished run interrupted by soft reset is re-run after bring-up;
- presents an **AXI4 slave** register file to the fpgacapZero EJTAG-AXI bridge so
  the host drives and observes everything over JTAG.

The SpaceWire transmit pins are looped back to the receive pins:

- `LOOPBACK_INTERNAL = 1` (default): `spw_do -> spw_di`, `spw_so -> spw_si`
  inside the FPGA.
- `LOOPBACK_INTERNAL = 0`: routed to single-ended (LVCMOS33, **not** LVDS) Pmod
  **JA**; fit two straight jumpers `JA1->JA7` (Dout->Din) and `JA4->JA10`
  (Sout->Sin). Data and Strobe sit in separate columns to limit crosstalk, and
  the inputs have pulldowns so a removed/absent jumper reads a clean disconnect.
  Hardware-verified over real jumpers at 10 Mbit/s and 25 Mbit/s (millions of
  back-to-back PRBS packets, zero errors); at 100 Mbit/s the single-ended jumper
  hits `errpar` (signal integrity) while the identical 100 Mbit/s *internal*
  build is clean -- single-ended tops out below 100 Mbit/s, so full-rate
  SpaceWire needs a differential (LVDS) link. Use `--divcnt` to pick a rate
  (fast build: `--divcnt 3` = 25 Mbit/s, `1` = 50 Mbit/s, `0` = 100 Mbit/s).

fpgacapZero debug cores give three host verification surfaces: the EJTAG-AXI
bridge (USER4) for register/data access, two ELAs (USER1) capturing the
SpaceWire D/S lines and the received N-Char byte, and two EIOs (USER1) mirroring
link/self-check status.

The Verilog and VHDL examples derive the core timing from the 100 MHz system
clock and use a 100 MHz transmit clock in the fast build. The Verilog
simulation regression drives the board top at 100 MHz with a 10 Mbit/s
external peer and checks that the link stays in Run after 170 ns and 700 ns
D/S gaps.

## Status LEDs

| LED | Meaning |
| --- | --- |
| `led[0]` | AXI-Lite bring-up sequence completed |
| `led[1]` | SpaceWire link running |
| `led[2]` | self-check done |
| `led[3]` | self-check passed |

All four lit = link up and loopback self-check passed. `btn[0]` resets the design.

## Files

| File | Purpose |
| --- | --- |
| `rtl/spw_arty_a7100t_top.v` / `.vhd` | Top-level (loopback, fcapz cores, LEDs) |
| `rtl/spw_loopback_axi.v` / `.vhd` | Loopback engine (AXI4 slave + AXI-Lite master + AXIS) |
| `arty_a7100t.xdc` | Pin and clock constraints |
| `build.py` | Vivado build launcher (`--hdl verilog|vhdl`) |
| `build_arty.tcl` / `build_arty_vhdl.tcl` | Vivado batch scripts |
| `arty_a7100t.cfg` | OpenOCD config for the onboard USB-JTAG |
| `host_loopback_test.py` | fcapz host verification (`--stress` soak, `--inject`/`--loadfault` faults, `--timecode`, `--eep`) |
| `ela_capture_demo.py` | fcapz ELA waveform capture of the live SpaceWire D/S lines |
| `tb/` | cocotb functional sim (engine + core, internal loopback) |
| `fpgacapZero/` | fpgacapZero debug-core RTL (git submodule) |

## Host register map (AXI4, 32-bit)

| Offset | Name | Access | Description |
| --- | --- | --- | --- |
| `0x00` | `EXAMPLE_ID` | RO | ASCII `SPWL` |
| `0x04` | `EXAMPLE_VER` | RO | `0x000101xx`: example version 1.1 in `[31:8]`; the low byte is an ASCII HDL fingerprint: `V` (0x56) = Verilog build, `H` (0x48) = VHDL build |
| `0x08` | `SCRATCH` | RW | host R/W sanity word |
| `0x0C` | `CTRL` | RW | `[0]` selftest_en (reset 1), `[1]` selftest_start, `[2]` soft_reset (re-runs bring-up; it takes effect at the next idle point between STATUS polls, so it never abandons an AXI-Lite transfer in flight), `[3]` selftest_loop (continuous free-running self-check) |
| `0x10` | `STATUS` | RO | `[0]` link_running `[1]` busy `[2]` done `[3]` pass `[4]` tx_ready `[5]` rx_valid `[6]` bringup_done `[7]` axil_err (sticky, see below) `[11:8]` spw errors |
| `0x14` | `SPW_COREID` | RO | SpaceWire `CORE_ID` read back over AXI-Lite (`SPWR`) |
| `0x18` | `SPW_STATUS` | RO | last raw SpaceWire `STATUS` word |
| `0x1C` | `TXDATA` | WO | data-mover push: `[7:0]` data `[8]` tlast `[9]` tuser(EEP) |
| `0x20` | `RXDATA` | RO | data-mover pop: `[7:0]` data `[8]` tlast `[9]` tuser `[31]` valid |
| `0x24`/`0x28`/`0x2C` | `TXCOUNT`/`RXCOUNT`/`ERRCOUNT` | RO | self-check N-Char counts and PRBS/framing mismatches |
| `0x30` | `PKTCOUNT` | RO | self-check packets received (EOP count) |
| `0x34` | `ERRINJ` | RW | transmit-side fault injection (applied to the outgoing D/S before the pins, so it affects internal **and** external loopback): `[0]` freeze (hold D/S static, a disconnect) `[1]` invert outgoing `D` (corrupts the Data line, a parity/link error). Clear to `0` then pulse `CTRL` soft_reset to recover |
| `0x38` | `TIMECODE` | RW | SpaceWire TimeCode loopback. Write `[7:0]` = time-code (`[7:6]` control + `[5:0]` time): the engine clears the received-valid then sends it over the link. Read `[5:0]` = last received time, `[7:6]` = control, `[31]` = valid (mirrors the core TIMECODE_RX, refreshed every status poll) |
| `0x3C` | `SPW_VERSION` | RO | SpaceWire `VERSION` read back over AXI-Lite (`0x00010002` = 1.0.2: `[31:16]` major, `[15:8]` minor, `[7:0]` patch) |

`STATUS[7]` (axil_err) is set when the SpaceWire core answers one of the
engine's AXI-Lite transfers with an error response (`RRESP` or `BRESP` not
`OKAY`). The engine never captures the data of a failed read, so `SPW_COREID`,
`SPW_STATUS`, `TIMECODE` and `SPW_VERSION` keep their last good value. A
failure before bring-up completes holds `bringup_done` at 0, so the self-check
never starts; one after that only sets the flag. A `CTRL` soft reset clears the
flag and re-runs bring-up. The bundled core always answers `OKAY`, and the
host checks report a failure if the flag is ever set.

## Build

The fpgacapZero RTL is a git submodule. On a fresh checkout:

```sh
git submodule update --init examples/arty_a7100t/fpgacapZero
```

Then build a bitstream (Vivado must be on `PATH`, or pass `--vivado`):

```sh
python examples/arty_a7100t/build.py --hdl verilog            # spw_arty_a7100t_top.bit
python examples/arty_a7100t/build.py --hdl vhdl               # spw_arty_a7100t_top_vhdl.bit
python examples/arty_a7100t/build.py --hdl verilog --fast     # spw_arty_a7100t_top_fast.bit
python examples/arty_a7100t/build.py --hdl vhdl --fast        # spw_arty_a7100t_top_vhdl_fast.bit
python examples/arty_a7100t/build.py --hdl verilog --external # spw_arty_a7100t_top_ext.bit (jumper JA1->JA7, JA4->JA10)
```

### Generic vs fast build

The default build runs the generic RX/TX front ends in a single 100 MHz clock
domain at ~10 Mbit/s (`LINK_TXDIVCNT=9`); the generic RX front end is not meant
for high line rates. The `--fast` build (`RXIMPL=TXIMPL=1`, `USE_MMCM=1`) uses an
MMCM to run `rxclk` (150 MHz) and `txclk` (100 MHz) in their own domains, so the
gray-coded `rxclk -> clk` head-pointer crossing and the `clk <-> txclk` transmit
crossings are real clock-domain crossings on hardware, and it sets
`LINK_TXDIVCNT=0` for a **100 Mbit/s** SpaceWire link (`txclk/(LINK_TXDIVCNT+1)`,
oversampled 3x by the 150 MHz DDR fast RX). The fast build applies
[`constraints/spw_cdc_rx.xdc`](../../constraints/spw_cdc_rx.xdc) and
[`constraints/spw_cdc_tx.xdc`](../../constraints/spw_cdc_tx.xdc) post-synthesis,
so it is also what exercises those constraint files. `rxclk` and `txclk` are MMCM
outputs of the board clock and stay in its clock group
([`arty_a7100t_fast_cdc.xdc`](arty_a7100t_fast_cdc.xdc)); only the JTAG TCK is
an asynchronous group. Separate groups would override the core's CDC bounds.
Both builds meet timing on `xc7a100tcsg324-1` and pass the same fcapz host
loopback test on the board.

## Simulate (no board)

A cocotb functional sim drives the engine's AXI4 slave exactly like fcapz does
and checks, for both languages: the self-check and host data-mover loopbacks,
continuous (loop) mode, stopping and restarting loop mode mid-stream, START
while a loop run is active, soft reset mid-run, error injection + recovery
(with a clean self-check after each recovery), TimeCode loopback, EEP
round-trip, and fault-under-load recovery (10 tests). A monitor runs alongside
every test and fails it if the engine ever retracts or changes a TX AXI-Stream
beat before the core accepts it.

A second set (`tb/spw_loopback_stall_cocotb.py`, 2 tests, run with the core
as-is and again through `tb/axil_stall_shim`, which delays every AXI-Lite
handshake by 3 to 4 cycles) checks the engine as an AXI-Lite master. A monitor
on its bus fails the test if a request is withdrawn or changed before it is
accepted, or a new one is raised while the previous one still waits for its
response. The tests run bring-up, the self-check and time-codes through the
slow slave, then request a soft reset at every clock offset across bring-up and
across the STATUS poll loop (97 soft resets). Each restart must begin from an
idle bus and read `CORE_ID` and `VERSION` exactly once.

A third set (`tb/spw_loopback_resp_cocotb.py`, 1 test run in 5 builds) has
the shim answer one engine transfer with `SLVERR`, with read data replaced by
`0xDEADBEEF`. The failed transfer is the `CORE_ID` read, the `VERSION` read
or the `CONTROL` write of the first bring-up, or a `STATUS` poll or
`TIMECODE_RX` read after bring-up. Each time `STATUS[7]` must rise and the bad data must never reach
the engine's copies of the core registers. A failure during bring-up must
hold `bringup_done` at 0 so the self-check never starts, and a later one must
leave bring-up and the self-check alone. A soft reset must then clear the
flag and bring the link up cleanly:

```sh
python -m pytest examples/arty_a7100t/tb/test_spw_loopback_runner.py            # Verilog (Icarus)
SPW_RUN_VHDL_COCOTB=1 python -m pytest examples/arty_a7100t/tb/test_spw_loopback_runner.py -k vhdl  # VHDL (GHDL)
```

## Verify on hardware (fcapz)

Install the fcapz host from the submodule, so it matches the debug-core RTL in
the bitstream (`python -m pip install ./examples/arty_a7100t/fpgacapZero`), then
program the board and run the host check (hw_server backend programs on connect):

```sh
hw_server -d
python examples/arty_a7100t/host_loopback_test.py \
    --bitfile examples/arty_a7100t/spw_arty_a7100t_top.bit
```

The other boards reuse this script (and `ela_capture_demo.py`) through thin
wrappers that only change the defaults: `--backend` selects the fcapz transport
(`hw_server`, `openocd`, `usb_blaster` or `ftdi`, the last for an FTDI MPSSE
adapter such as the PolarFire FlashPro5), `--hardware` selects the adapter, and
`--axi-chain` / `--eio-chain` / `--ela-chain` pick the JTAG user chain of each
core (Arty defaults: EJTAG-AXI on chain 4).

### Soak / stress test

`--stress N` puts the self-check into continuous (loop) mode and free-runs
back-to-back PRBS packets at link rate for `N` seconds, polling the counters and
failing if `ERRCOUNT` is ever non-zero or traffic stalls:

```sh
python examples/arty_a7100t/host_loopback_test.py \
    --bitfile examples/arty_a7100t/spw_arty_a7100t_top.bit --stress 180
```

### Error injection and recovery

`--inject` drives the `ERRINJ` register to corrupt the outgoing D/S on the
transmit side (before the pins), so it works on internal **and** external
loopback, and confirms the SpaceWire link-error detection and recovery. It
freezes the outgoing D/S (a disconnect, which sets the sticky `errdisc` and drops
the link), then inverts the outgoing `D` (a Data-line corruption, which raises a
link error), and after each fault clears `ERRINJ` and pulses soft_reset to bring
the link back up with the sticky error bits cleared, then checks that the
interrupted self-check re-runs with traffic flowing and `ERRCOUNT` 0. On external loopback the
injected fault genuinely leaves the FPGA on the wire:

```sh
python examples/arty_a7100t/host_loopback_test.py \
    --bitfile examples/arty_a7100t/spw_arty_a7100t_top.bit --inject
```

The same sequence is covered in sim by `test_error_injection` in
[`tb/spw_loopback_cocotb.py`](tb/spw_loopback_cocotb.py) for both languages.

### TimeCode, EEP and fault-under-load

Three more `host_loopback_test.py` modes exercise the rest of the SpaceWire
feature set on hardware (each also has a matching cocotb test):

```sh
# SpaceWire TimeCodes: the engine sends 0x95/0x2A/0x3F/0xC1 and checks each
# loops back through the TIMECODE register (control + time fields).
python examples/arty_a7100t/host_loopback_test.py --timecode

# EEP: an error-end-of-packet char round-trips with tuser=1, distinct from a
# normal EOP (tuser=0), through the host data-mover.
python examples/arty_a7100t/host_loopback_test.py --eep

# Fault under load: corrupt the line while back-to-back PRBS packets are
# flowing, confirm the link error is detected, then confirm clean operation
# resumes after recovery (the bring-up core-reset flush realigns the self-check).
python examples/arty_a7100t/host_loopback_test.py --loadfault
```

### ELA waveform capture

ELA0 (USER1, instance 0) samples the SpaceWire `do/so/di/si` pins plus status in
the system clock domain. This brings the link up, runs the self-check, captures a
window, renders the four Data/Strobe signals as an ASCII waveform, checks they
toggle and that the internal loopback holds (`do==di`, `so==si`), and writes a VCD:

```sh
python examples/arty_a7100t/ela_capture_demo.py \
    --bitfile examples/arty_a7100t/spw_arty_a7100t_top.bit
```

Use the generic build for a clear waveform (at 100 MHz sampling each 10 Mbit/s bit
is ~10 samples wide). Example output shows the SpaceWire Data-Strobe encoding
(`do` and `so` never change on the same bit):

```text
   spw_do: |####__________##########______________________________##########################|
   spw_so: |##################################__________####################__________######|
```

Or drive the cores directly with the `fcapz` CLI, e.g. read the example ID and
the SpaceWire CORE_ID and VERSION:

```sh
fcapz --backend hw_server --port 3121 --tap xc7a100t \
    --program examples/arty_a7100t/spw_arty_a7100t_top.bit \
    axi-read 0x00            # -> 0x5350574C "SPWL"
fcapz --backend hw_server --port 3121 --tap xc7a100t axi-read 0x14   # -> 0x53505752 "SPWR"
fcapz --backend hw_server --port 3121 --tap xc7a100t axi-read 0x3C   # -> 0x00010002 (1.0.2)
```

### Hardware results

Arty A7-100T, internal loopback, fpgacapZero `44d1059` (cores and host from the
submodule) over hw_server (Vivado
2025.2): generic builds 2026-10-12, fast builds 2026-10-22 (rebuilt with the
split receive/transmit CDC constraint files). Every run reprograms the bitstream first, except the
"stress after loadfault" row, which soaks the still-running design straight
after `--loadfault` (stop/restart of the self-check mid-stream).

Re-verified on 2026-11-02 after the `syncdff` `d`/`q` port rename (same
resources and timing as with `44d1059`), on 2026-11-03 with fpgacapZero v0.5.1
(`3e91813`), on 2026-11-04 with fpgacapZero main (`552958c`), on 2026-11-05
with fpgacapZero main (`3f26e61`), and on 2026-11-08 with fpgacapZero main
(`211d70a`, cores and host from the submodule). Each time
`host_loopback_test.py` (basic, `--inject`, `--timecode`, `--eep`,
`--loadfault`, `--stress 60` with 0 PRBS/framing errors) and
`ela_capture_demo.py` were run on each build: 28/28 PASS. The packet counts
below are from the earlier runs. On 2026-12-13 the builds with core version
1.0.1 (PR #8) passed the same seven checks each (28/28). On 2026-12-14 the
builds listed under
[FPGA resource usage and timing](#fpga-resource-usage-and-timing), with core
version 1.0.2, passed them again (28/28). In their basic check, the engine read the
core `VERSION` (core offset `0x04`) over AXI-Lite during bring-up, and the host
read it from engine offset `0x3C`: `0x00010002` (1.0.2) on all four. In their `--stress 60` runs, generic Verilog and VHDL looped back
3,501,134 and 3,497,971 packets (about 59.5M chars), and fast Verilog and VHDL
34,970,769 and 34,946,996 packets (about 594M chars), all with ERR=0.

| Check | generic Verilog (10 Mbit/s) | generic VHDL (10 Mbit/s) | fast Verilog (100 Mbit/s) | fast VHDL (100 Mbit/s) |
| --- | --- | --- | --- | --- |
| basic (IDs, self-check, data mover, EIO) | PASS, TX=RX=68, ERR=0 | PASS, TX=RX=68, ERR=0 | PASS, TX=RX=68, ERR=0 | PASS, TX=RX=68, ERR=0 |
| `--inject` (self-check re-runs with ERR=0 after each recovery), `--timecode`, `--eep`, `--loadfault` | PASS | PASS | PASS | PASS |
| stress after loadfault, 20 s | 1,170,499 packets, ERR=0 | 1,169,037 packets, ERR=0 | 11,671,811 packets, ERR=0 | 11,681,293 packets, ERR=0 |
| `--stress 60` | 3,501,487 packets, 59.5M chars, ERR=0 (~0.99 MChar/s) | 3,499,282 packets, 59.5M chars, ERR=0 | 34,960,310 packets, 594M chars, ERR=0 (~9.9 MChar/s) | 34,962,124 packets, 594M chars, ERR=0 (~9.9 MChar/s) |
| `ela_capture_demo.py` | PASS (D/S toggling, loopback holds) | PASS (2026-11-02) | PASS (2026-11-02) | PASS (2026-11-02) |

## FPGA resource usage and timing

Whole design (SpaceWire core + loopback engine + fpgacapZero debug cores: 2 ELA,
2 EIO, EJTAG-AXI bridge) on `xc7a100tcsg324-1` (Artix-7), Vivado 2025.2, default
implementation strategy, fpgacapZero main (`211d70a`). All four builds use
core version 1.0.2 and were built on 2026-12-14. Post-route, all
timing constraints met. In the
November 2026 builds, moving from fpgacapZero `44d1059` to `211d70a` added
280-610 LUTs and about 300 registers with unchanged SpaceWire core and engine
RTL; the growth came from the upstream debug-core additions (core manager,
burst readout and reset hardening).

| Build | HDL | Clocks | LUTs | Registers | BRAM | BUFG | MMCM | Setup WNS | Link rate |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| generic | Verilog | clk 100 MHz | 4439 (7.0%) | 5147 (4.1%) | 4 | 3 | 0 | +2.062 ns | ~10 Mbit/s |
| fast | Verilog | clk 100, rxclk 150, txclk 100 MHz | 4510 (7.1%) | 5319 (4.2%) | 4 | 6 | 1 | +1.586 ns | 100 Mbit/s |
| generic | VHDL | clk 100 MHz | 4525 (7.1%) | 5162 (4.1%) | 4 | 3 | 0 | +1.825 ns | ~10 Mbit/s |
| fast | VHDL | clk 100, rxclk 150, txclk 100 MHz | 4617 (7.3%) | 5335 (4.2%) | 4 | 6 | 1 | +1.010 ns | 100 Mbit/s |

The fast build adds the MMCM (1) and extra clock buffers for the separate
`rxclk`/`txclk` domains and the oversampling fast RX/TX front ends. Its setup
WNS includes the `clk`/`rxclk`/`txclk` crossings, bounded to 5 ns by
`constraints/spw_cdc_rx.xdc` and `spw_cdc_tx.xdc` (all builds: 0 critical warnings). IOB usage is
11 in all builds. SpaceWire run bit rate is `txclk/(LINK_TXDIVCNT+1)`
(generic `LINK_TXDIVCNT=9` -> ~10 Mbit/s; fast `LINK_TXDIVCNT=0` -> 100 Mbit/s).

## Author and License

Author: Leonardo Capossio - [bard0 design](https://www.bard0.com) - hello@bard0.com.
License: LGPL-2.1-or-later (example), fpgacapZero submodule is Apache-2.0.
