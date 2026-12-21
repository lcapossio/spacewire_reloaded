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
  host **data-mover**. In the Verilog builds the data-mover is an
  [axidmaZero](https://github.com/lcapossio/axidmaZero) Lite DMA that moves
  whole packets between the link and an 8 KiB on-chip buffer RAM (see
  [Host DMA](#host-dma-verilog-builds)); the VHDL builds push and pop single
  N-Chars through the `TXDATA`/`RXDATA` registers. Each self-check run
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
| `rtl/spw_loopback_dma.v` | Verilog engine with the host DMA: `spw_loopback_axi` (`HOST_DMA=1`) + axidmaZero Lite + buffer RAM |
| `rtl/spw_dma_bus.v` | Host AXI4 interconnect of the DMA engine (engine registers, Lite registers, RAM) |
| `rtl/spw_dma_ram_axi.v` / `rtl/spw_dma_ram.v` | AXI4 slave port for the DMA, and the 32-bit dual-port buffer RAM with byte enables |
| `arty_a7100t.xdc` | Pin and clock constraints |
| `build.py` | Vivado build launcher (`--hdl verilog|vhdl`) |
| `build_arty.tcl` / `build_arty_vhdl.tcl` | Vivado batch scripts |
| `arty_a7100t.cfg` | OpenOCD config for the onboard USB-JTAG |
| `host_loopback_test.py` | fcapz host verification (`--stress` soak, `--inject`/`--loadfault` faults, `--timecode`, `--eep`, `--dmarecover` on DMA builds) |
| `ela_capture_demo.py` | fcapz ELA waveform capture of the live SpaceWire D/S lines |
| `tb/` | cocotb functional sim (engine + core, internal loopback) |
| `../../third_party/fpgacapZero/` | fpgacapZero debug-core RTL and host package (git submodule, Apache-2.0) |
| `../../third_party/axidmaZero/` | axidmaZero DMA RTL (git submodule, Apache-2.0); `scripts/axidmazero_gen.py` generates its ABI header into `build/axidmazero_gen/` |

## Host register map (AXI4, 32-bit)

| Offset | Name | Access | Description |
| --- | --- | --- | --- |
| `0x00` | `EXAMPLE_ID` | RO | ASCII `SPWL` |
| `0x04` | `EXAMPLE_VER` | RO | `0x000102xx` in the Verilog DMA builds, `0x000101xx` in the VHDL register builds: example version in `[31:8]`; the low byte is an ASCII HDL fingerprint: `V` (0x56) = Verilog build, `H` (0x48) = VHDL build |
| `0x08` | `SCRATCH` | RW | host R/W sanity word |
| `0x0C` | `CTRL` | RW | `[0]` selftest_en (reset 1), `[1]` selftest_start, `[2]` soft_reset (re-runs bring-up; it takes effect at the next idle point between STATUS polls, so it never abandons an AXI-Lite transfer in flight), `[3]` selftest_loop (continuous free-running self-check) |
| `0x10` | `STATUS` | RO | `[0]` link_running `[1]` busy `[2]` done `[3]` pass `[4]` tx_ready `[5]` rx_valid `[6]` bringup_done `[7]` axil_err (sticky, see below) `[11:8]` spw errors |
| `0x14` | `SPW_COREID` | RO | SpaceWire `CORE_ID` read back over AXI-Lite (`SPWR`) |
| `0x18` | `SPW_STATUS` | RO | last raw SpaceWire `STATUS` word |
| `0x1C` | `TXDATA` | WO | data-mover push: `[7:0]` data `[8]` tlast `[9]` tuser(EEP). Ignored in the DMA builds |
| `0x20` | `RXDATA` | RO | data-mover pop: `[7:0]` data `[8]` tlast `[9]` tuser `[31]` valid. Reads 0 in the DMA builds |
| `0x24`/`0x28`/`0x2C` | `TXCOUNT`/`RXCOUNT`/`ERRCOUNT` | RO | self-check N-Char counts and PRBS/framing mismatches |
| `0x30` | `PKTCOUNT` | RO | self-check packets received (EOP count) |
| `0x34` | `ERRINJ` | RW | transmit-side fault injection (applied to the outgoing D/S before the pins, so it affects internal **and** external loopback): `[0]` freeze (hold D/S static, a disconnect) `[1]` invert outgoing `D` (corrupts the Data line, a parity/link error). Clear to `0` then pulse `CTRL` soft_reset to recover |
| `0x38` | `TIMECODE` | RW | SpaceWire TimeCode loopback. Write `[7:0]` = time-code (`[7:6]` control + `[5:0]` time): the engine clears the received-valid then sends it over the link. Read `[5:0]` = last received time, `[7:6]` = control, `[31]` = valid (mirrors the core TIMECODE_RX, refreshed every status poll) |
| `0x3C` | `SPW_VERSION` | RO | SpaceWire `VERSION` read back over AXI-Lite (`0x00010100` = 1.1.0: `[31:16]` major, `[15:8]` minor, `[7:0]` patch) |
| `0x40` | `EXAMPLE_CAPS` | RO | `[0]` host_dma: 1 = the host data-mover is the axidmaZero DMA (Verilog builds), 0 = `TXDATA`/`RXDATA` (VHDL builds) |

`STATUS[7]` (axil_err) is set when the SpaceWire core answers one of the
engine's AXI-Lite transfers with an error response (`RRESP` or `BRESP` not
`OKAY`). The engine never captures the data of a failed read, so `SPW_COREID`,
`SPW_STATUS`, `TIMECODE` and `SPW_VERSION` keep their last good value. A
failure before bring-up completes holds `bringup_done` at 0, so the self-check
never starts; one after that only sets the flag. A `CTRL` soft reset clears the
flag and re-runs bring-up. The bundled core always answers `OKAY`, and the
host checks report a failure if the flag is ever set.

The engine's receive FIFO (64 entries) drops `tready` to the core at 62
entries: the ready and the FIFO write are both registered, so up to two
characters are still in flight when it is raised. Before this, a host that
let the FIFO fill lost characters (covered by `test_rx_fifo_no_overrun` and
`test_dma_rx_backpressure`).

## Host DMA (Verilog builds)

The Verilog engine (`spw_loopback_dma`) replaces the `TXDATA`/`RXDATA`
registers with an [axidmaZero](https://github.com/lcapossio/axidmaZero) Lite
DMA (direct tier: one transfer per channel at a time, no descriptor ring). Its
AXI-Stream ports carry the SpaceWire N-Chars, its AXI4 master reads and writes
an 8 KiB on-chip RAM, and the host reaches the engine registers, the DMA
registers and the RAM through the same EJTAG-AXI bridge:

| Address | Target |
| --- | --- |
| `0x0000_0000`-`0x0000_FFFF` | engine registers (table above) |
| `0x0001_0000`-`0x0001_FFFF` | axidmaZero Lite registers: management at `0x0001_0000` (ID `AXDZ`), TX channel at `0x0001_8000`, RX channel at `0x0001_8040` |
| `0x1000_0000`-`0x1000_1FFF` | 8 KiB buffer RAM (32-bit, byte enables) |
| anything else | `DECERR` |

A packet is a buffer of payload bytes plus one marker byte:

- **TX**: write the payload and one more byte (any value) to the RAM, then the
  TX channel `ADDR` and `LEN` = payload + 1. The DMA drops the last byte and
  sends EOP, or EEP when `LEN[17]` (`TLAST_TUSER`) is set.
- **RX**: post a buffer (`ADDR`, then `LEN` = its capacity, a multiple of 4).
  A received packet is written as its payload then a marker byte, `0x00` for
  EOP or `0x01` for EEP; an EEP packet completes with `STATUS.BAD` and
  `RESULT_CLASS` 1. `RESULT_BYTES` (`0x34`) is the byte count, marker included.
  While no buffer is posted, the DMA holds the stream and the link's flow
  control holds the sender.

Bring each channel up with `CMD` = 1 (CONFIGURE) then 2 (ENABLE), and poll
`STATUS[11]` (`DONE_VALID`). The self-check still runs from the engine
(`CTRL[0]` = 1) and owns the link while it runs; the DMA moves new data only
while `CTRL[0]` is 0. Two things still reach the DMA during the self-check,
so keep a posted RX buffer owned until it completes: the head of a packet
left in the engine RX FIFO, closed with an EEP, and the rest of a cut TX
packet, which is taken from the stream and dropped.
`host_loopback_test.py` reads `EXAMPLE_CAPS` and drives whichever data path
the bitstream has; see `tb/spw_dma_host.py` for the full sequence (STOP,
RESET and fault recovery) and the axidmaZero `docs/abi_lite.md` for the
register reference.

Changing `CTRL[0]`, or a soft reset (`CTRL[2]`), cuts the streams at once,
without waiting for a packet boundary (an RX buffer might never be posted).
A packet the cut leaves open is closed with an EEP, so the DMA never sees two
packets joined:

- **RX:** the head already in the engine's RX FIFO is delivered to the
  DMA with an EEP (`STATUS.BAD`). When the DMA takes the streams back while
  the self-check is in the middle of receiving a packet, the rest of that
  packet is dropped through its end.
- **TX:** the rest of a DMA TX packet is taken from the stream and dropped,
  so the transfer completes. A packet left open in the core is closed with
  an EEP before the self-check or the DMA transmits again. A DMA packet
  waiting for the stream when the DMA takes it back goes out whole.
- **Soft reset:** the core reset loses what the core FIFOs held, and the
  engine drops what the core offers while its reset is in progress
  (including the beat the core's RX bridge keeps across the reset). The beat
  in the engine's TX holding register is discarded. A beat already offered
  to the core stays offered, since an AXI-Stream beat is never withdrawn:
  the released core takes it, and bring-up then resets the core once more,
  before the link restarts, so that beat is never sent.

The first clock after a `CTRL[0]` change moves nothing for the new owner.
Characters still on the wire reach whoever owns the stream next: the
self-check flushes them, and the DMA can receive a self-test packet that was
already in flight as a whole packet (16 bytes and EOP).

Two limits remain. A START while `CTRL[0]` stays set restarts the run
without closing the packet on the wire. The checker flushes it, but a
receiver sees one 22-byte packet (6 old bytes and 16 new), because the
closing EEP is armed only by an owner change or a soft reset. The second
core reset after a soft reset waits for the core to take the beat it was
offered. A core that answered the release write with an error and stayed in
reset would hold that wait, and every later soft reset, forever. The bundled
core always answers `OKAY` and applies the write, so this cannot happen in
the example.

The host script's DMA bring-up (`dma_init`) recovers whatever an earlier run
left behind. RX restarts first, because its STOP does not wait for the
stream; a buffer still posted (RX `RUNNING` or `STOPPING` with `BUSY` set) is
stopped first, and a packet that completes into it counts as stale. TX then restarts while a scratch RX buffer stays posted: a TX STOP
waits for the packet in flight, and that packet can only leave once RX
drains the link. Stale packets are drained until the RX side is idle, and the
scratch buffer is cancelled with a STOP; a packet that completed into it
before the STOP took effect is still counted. The cancel counts only if no
packet completed into the buffer, and afterwards no character reaches the
engine RX FIFO, the FIFO is empty and no packet tail is being discarded;
otherwise the drain runs again. A STOP that ends in FAULT is recovered like
any other fault. `dma_init` returns the number of stale packets it drained;
a result the caller already holds is not counted. `--dmarecover` checks this
on hardware with a DMA TX packet stalled behind a full link. It also checks
the cuts by a self-check switch and by a soft reset: the cut packet's head
arrives with an EEP, then nothing else. The head must be exactly the bytes
the engine RX FIFO took during the stall (the RXCOUNT gain). A stall
counts only while the TX channel is `RUNNING` with `BUSY` set.

On the register builds the host round trip first reads `RXDATA` until it
has been empty for five polls. A check that runs without reprogramming can
otherwise find the tail of a self-test packet cut by the switch to the
data-mover. The second round trip of `--eep` fails if it finds anything
there, since that would be a duplicate of the first.

## Build

The fpgacapZero RTL and, for the Verilog builds, the axidmaZero RTL are git
submodules. On a fresh checkout:

```sh
git submodule update --init third_party/fpgacapZero third_party/axidmaZero
```

The fpgacapZero submodule used to live at `examples/arty_a7100t/fpgacapZero`.
In a clone made before the move, run the command above after pulling. Git
leaves the old folder behind as untracked files. Run
`git -C examples/arty_a7100t/fpgacapZero status` first and keep any local
work, then delete the folder. If you set a custom fpgacapZero URL (a mirror),
set it again under the new name, `submodule.third_party/fpgacapZero.url`.

The Verilog builds generate the axidmaZero ABI header into
`build/axidmazero_gen/` before Vivado runs (Python 3.11 or newer, for
`tomllib`; no extra packages).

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
round-trip, fault-under-load recovery, and a packet longer than the RX FIFO
held by flow control until the host reads it (11 tests). A monitor runs
alongside every test and fails it if the engine ever retracts or changes a TX
AXI-Stream beat before the core accepts it. The Verilog runner runs this set
on both engines: the register build and the DMA build (`HOST_DMA=1`), where
the data-mover and EEP tests go through the DMA.

`tb/spw_loopback_dma_cocotb.py` (7 tests, DMA build) checks the host address
map (DMA ID and ABI, RAM bursts and byte strobes, `DECERR` past the RAM and
on unmapped addresses), packets of 0 to 511 bytes with EOP and EEP, an RX
stream held with no buffer posted (`NORES`) then delivered whole, a
truncated receive, STOP and RESET in the middle of a received packet,
switching between self-check and DMA mode, and a DMA fault on an address
outside the RAM, with recovery.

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
the bitstream (`python -m pip install ./third_party/fpgacapZero`), then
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

# DMA builds: a DMA TX packet stalled behind a full link (no RX buffer posted)
# is recovered by the host bring-up, and cut cleanly by a self-check switch
# and by a soft reset (see Host DMA above).
python examples/arty_a7100t/host_loopback_test.py --dmarecover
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
fcapz --backend hw_server --port 3121 --tap xc7a100t axi-read 0x3C   # -> 0x00010100 (1.1.0)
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
builds with core version 1.0.2 passed them again (28/28). In their basic check, the engine read the
core `VERSION` (core offset `0x04`) over AXI-Lite during bring-up, and the host
read it from engine offset `0x3C`: `0x00010002` (1.0.2) on all four. In their `--stress 60` runs, generic Verilog and VHDL looped back
3,501,134 and 3,497,971 packets (about 59.5M chars), and fast Verilog and VHDL
34,970,769 and 34,946,996 packets (about 594M chars), all with ERR=0.
On 2026-12-20 the builds listed under
[FPGA resource usage and timing](#fpga-resource-usage-and-timing), with core
version 1.1.0 (Verilog with the host DMA), passed the same seven checks each
(28/28) and read `0x00010100` (1.1.0) from `0x3C`. On both Verilog builds the
basic check read example version `0x00010256`, found axidmaZero (`AXDZ`,
`LITE_INFO` `0x02B00006`), read back the last word of the buffer RAM and
looped a 5-byte and a 256-byte packet through the DMA; the VHDL builds read
`0x00010148` and used the `TXDATA`/`RXDATA` data-mover. The `--stress 60` runs
looped back 3,502,190 (generic Verilog), 3,498,892 (generic VHDL), 34,982,247
(fast Verilog) and 34,971,592 (fast VHDL) packets, all with ERR=0. A host
restart with the RX channel left posted (state `RUNNING`, `BUSY` set) was also
checked on the generic Verilog build: the host's DMA bring-up stopped and
reset the channel and the next round trip (7 bytes + EEP) passed.
On 2026-12-21, after the cut fixes (Verilog builds rebuilt, VHDL builds as
on 2026-12-20, fcapz host from the submodule), all four builds passed basic,
`--inject`, `--timecode`, `--eep`, `--loadfault`, `--stress 20`, `--stress 60`
and the ELA capture again (32/32), and both Verilog builds passed
`--dmarecover`. In each, the self-test cut and the soft-reset cut delivered a
62-byte head, exactly the 62 bytes the engine RX FIFO held, closed with an
EEP, and nothing else followed. The table shows the 2026-12-21 stress counts.

| Check | generic Verilog (10 Mbit/s) | generic VHDL (10 Mbit/s) | fast Verilog (100 Mbit/s) | fast VHDL (100 Mbit/s) |
| --- | --- | --- | --- | --- |
| basic (IDs, self-check, data mover, EIO) | PASS, TX=RX=68, ERR=0 | PASS, TX=RX=68, ERR=0 | PASS, TX=RX=68, ERR=0 | PASS, TX=RX=68, ERR=0 |
| `--inject` (self-check re-runs with ERR=0 after each recovery), `--timecode`, `--eep`, `--loadfault` | PASS | PASS | PASS | PASS |
| stress after loadfault, 20 s | 1,169,898 packets, ERR=0 | 1,168,301 packets, ERR=0 | 11,693,883 packets, ERR=0 | 11,687,325 packets, ERR=0 |
| `--stress 60` | 3,493,921 packets, 59.4M chars, ERR=0 (~0.99 MChar/s) | 3,495,368 packets, 59.4M chars, ERR=0 | 34,975,046 packets, 595M chars, ERR=0 (~9.9 MChar/s) | 34,973,825 packets, 595M chars, ERR=0 (~9.9 MChar/s) |
| `ela_capture_demo.py` | PASS (D/S toggling, loopback holds) | PASS | PASS | PASS |
| `--dmarecover` (DMA builds) | PASS, cut heads 62 bytes + EEP | - | PASS, cut heads 62 bytes + EEP | - |

## FPGA resource usage and timing

Whole design (SpaceWire core + loopback engine + fpgacapZero debug cores: 2 ELA,
2 EIO, EJTAG-AXI bridge) on `xc7a100tcsg324-1` (Artix-7), Vivado 2025.2, default
implementation strategy, fpgacapZero main (`211d70a`). All four builds use
core version 1.1.0; the VHDL builds were built on 2026-12-20 and the Verilog
builds on 2026-12-21. The Verilog
builds include the host DMA (axidmaZero `a00fd92`: Lite, direct tier,
`MAX_BURST` 16, plus the 8 KiB buffer RAM and the host bus), the VHDL builds
the `TXDATA`/`RXDATA` data-mover. Post-route, all timing constraints met. The
DMA adds about 1,400 LUTs, 1,370 registers and 2.5 BRAM tiles (the buffer RAM
is four RAMB18, one per byte lane) to the Verilog builds compared with their
2026-12-14 register builds (core version 1.0.2). In the
November 2026 builds, moving from fpgacapZero `44d1059` to `211d70a` added
280-610 LUTs and about 300 registers with unchanged SpaceWire core and engine
RTL; the growth came from the upstream debug-core additions (core manager,
burst readout and reset hardening).

| Build | HDL | Clocks | LUTs | Registers | BRAM | BUFG | MMCM | Setup WNS | Link rate |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| generic | Verilog (DMA) | clk 100 MHz | 5840 (9.2%) | 6511 (5.1%) | 6.5 | 3 | 0 | +1.318 ns | ~10 Mbit/s |
| fast | Verilog (DMA) | clk 100, rxclk 150, txclk 100 MHz | 5929 (9.4%) | 6682 (5.3%) | 6.5 | 6 | 1 | +1.119 ns | 100 Mbit/s |
| generic | VHDL | clk 100 MHz | 4535 (7.2%) | 5162 (4.1%) | 4 | 3 | 0 | +2.672 ns | ~10 Mbit/s |
| fast | VHDL | clk 100, rxclk 150, txclk 100 MHz | 4623 (7.3%) | 5335 (4.2%) | 4 | 6 | 1 | +1.210 ns | 100 Mbit/s |

The fast build adds the MMCM (1) and extra clock buffers for the separate
`rxclk`/`txclk` domains and the oversampling fast RX/TX front ends. Its setup
WNS includes the `clk`/`rxclk`/`txclk` crossings, bounded to 5 ns by
`constraints/spw_cdc_rx.xdc` and `spw_cdc_tx.xdc` (all builds: 0 critical warnings). IOB usage is
11 in all builds. SpaceWire run bit rate is `txclk/(LINK_TXDIVCNT+1)`
(generic `LINK_TXDIVCNT=9` -> ~10 Mbit/s; fast `LINK_TXDIVCNT=0` -> 100 Mbit/s).

## Author and License

Author: Leonardo Capossio - [bard0 design](https://www.bard0.com) - hello@bard0.com.
License: LGPL-2.1-or-later (example), fpgacapZero submodule is Apache-2.0.
