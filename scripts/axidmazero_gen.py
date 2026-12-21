#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Leonardo Capossio - bard0 design
# Author: Leonardo Capossio - bard0 design - hello@bard0.com
"""axidmaZero (third_party/axidmaZero) sources and generated headers.

The Verilog examples use the axidmaZero Lite DMA as the host data path. Its
RTL includes headers (axidmazero_lite.vh, ...) that the submodule's own
gen_abi.py writes from its ABI description; this script writes them to
build/axidmazero_gen/ (nothing in the submodule changes) and is what every
flow calls before compiling: the cocotb runners, lint, and the Vivado,
Quartus and Libero example builds.

    python scripts/axidmazero_gen.py            # write the headers, print the dir
    python scripts/axidmazero_gen.py --list     # also print the Lite RTL files
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUBMODULE = ROOT / "third_party" / "axidmaZero"
GEN_DIR = ROOT / "build" / "axidmazero_gen"

# axidmaz_lite_core and the modules it instantiates (repo-relative).
LITE_RTL = tuple(
    f"third_party/axidmaZero/rtl/{name}.v"
    for name in ("axidmaz_lite_chan", "axidmaz_lite_mem", "axidmaz_lite_rx",
                 "axidmaz_lite_tx", "axidmaz_lite_core")
)

# The example's DMA glue around the Lite core (repo-relative). These and
# LITE_RTL make up the Verilog DMA builds, on top of spw_loopback_axi.v.
DMA_GLUE_RTL = tuple(
    f"examples/arty_a7100t/rtl/{name}.v"
    for name in ("spw_dma_ram", "spw_dma_ram_axi", "spw_dma_bus", "spw_loopback_dma")
)


def lite_sources() -> list[Path]:
    """Absolute paths of the Lite RTL files."""
    return [ROOT / p for p in LITE_RTL]


def dma_sources() -> list[Path]:
    """Absolute paths of the DMA glue and the Lite RTL, in compile order."""
    return [ROOT / p for p in (*DMA_GLUE_RTL, *LITE_RTL)]


def generate_headers() -> Path:
    """Write the axidmaZero headers into build/axidmazero_gen; return the dir.

    The Lite RTL also includes axidmaz_check.vh from its own rtl/ directory,
    so a compile needs both this directory and SUBMODULE/rtl on the include
    path (see include_dirs()).
    """
    if sys.version_info < (3, 11):
        raise SystemExit(
            "ERROR: the axidmaZero headers need Python 3.11+ (its gen_abi.py reads "
            f"TOML with tomllib); this is Python {sys.version.split()[0]}")
    gen = SUBMODULE / "scripts" / "gen_abi.py"
    if not gen.is_file():
        raise SystemExit(
            "ERROR: third_party/axidmaZero is missing; run "
            "git submodule update --init third_party/axidmaZero")
    GEN_DIR.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [sys.executable, str(gen), "--headers-only", "--out", str(GEN_DIR)],
        cwd=SUBMODULE, capture_output=True, text=True)
    if result.returncode != 0:
        sys.stderr.write(result.stdout + result.stderr)
        raise SystemExit(f"ERROR: axidmaZero header generation failed ({result.returncode})")
    if not (GEN_DIR / "axidmazero_lite.vh").is_file():
        raise SystemExit(f"ERROR: {GEN_DIR / 'axidmazero_lite.vh'} was not generated")
    return GEN_DIR


def include_dirs() -> list[Path]:
    """Include directories the Lite RTL needs (generate_headers() first)."""
    return [GEN_DIR, SUBMODULE / "rtl"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--list", action="store_true", help="also print the DMA RTL files")
    args = ap.parse_args()
    print(generate_headers())
    if args.list:
        for path in dma_sources():
            print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
