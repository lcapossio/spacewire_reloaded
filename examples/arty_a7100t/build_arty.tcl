# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2026 Leonardo Capossio - bard0 design
# Author: Leonardo Capossio - bard0 design - hello@bard0.com
#
# Vivado non-project build of the Arty A7-100T SpaceWire loopback example
# (all-Verilog). Run via build.py, or directly:
#   vivado -mode batch -source examples/arty_a7100t/build_arty.tcl

set part        xc7a100tcsg324-1
set example_dir [file normalize [file dirname [info script]]]
set root        [file normalize $example_dir/../..]
set fcapz       $root/third_party/fpgacapZero
set spw         $root/rtl/verilog
# axidmaZero Lite DMA (submodule) and its generated headers (build.py runs
# scripts/axidmazero_gen.py first).
set dmaz        $root/third_party/axidmaZero/rtl
set dmaz_gen    $root/build/axidmazero_gen
if {![file exists $dmaz_gen/axidmazero_lite.vh]} {
    error "missing $dmaz_gen/axidmazero_lite.vh: run python scripts/axidmazero_gen.py (build.py does)"
}

# Vivado 2025.2 can leave the per-user Tcl store support package outside the
# startup auto_path (tclapp::load_apps "Could not open ..." errors). Add the
# nested support paths when they already exist; no-op on clean installations.
if {[info exists ::env(APPDATA)]} {
    regsub -all {\\} $::env(APPDATA) {/} appdata_dir
    set xilinx_tcl_store [file join $appdata_dir Xilinx Vivado [version -short] XilinxTclStore]
    foreach support_dir [list \
        [file join $xilinx_tcl_store support] \
        [file join $xilinx_tcl_store support appinit] \
        [file join $xilinx_tcl_store support args] \
        [file join $xilinx_tcl_store tclapp] \
        [file join $xilinx_tcl_store tclapp xilinx] \
        [file join $xilinx_tcl_store tclapp xilinx xsim] \
    ] {
        if {[file isdirectory $support_dir] && [lsearch -exact $::auto_path $support_dir] < 0} {
            lappend ::auto_path $support_dir
        }
    }
}

read_verilog [list \
    $fcapz/rtl/reset_sync.v \
    $fcapz/rtl/dpram.v \
    $fcapz/rtl/trig_compare.v \
    $fcapz/rtl/fcapz_ela.v \
    $fcapz/rtl/fcapz_core_manager.v \
    $fcapz/rtl/fcapz_debug_multi_core.v \
    $fcapz/rtl/fcapz_hub_reset.v \
    $fcapz/rtl/fcapz_debug_multi.v \
    $fcapz/rtl/fcapz_debug_multi_xilinx7.v \
    $fcapz/rtl/fcapz_ela_xilinx7.v \
    $fcapz/rtl/jtag_reg_iface.v \
    $fcapz/rtl/jtag_pipe_iface.v \
    $fcapz/rtl/jtag_burst_read.v \
    $fcapz/rtl/jtag_tap/jtag_tap_xilinx7.v \
    $fcapz/rtl/fcapz_async_fifo.v \
    $fcapz/rtl/fcapz_ejtagaxi.v \
    $fcapz/rtl/fcapz_ejtagaxi_xilinx7.v \
    $fcapz/rtl/fcapz_eio.v \
    $fcapz/rtl/fcapz_eio_xilinx7.v \
    $spw/syncdff.v \
    $spw/spwram.v \
    $spw/spwlink.v \
    $spw/spwxmit.v \
    $spw/spwxmit_fast.v \
    $spw/spwrecv.v \
    $spw/spwrecvfront_generic.v \
    $spw/spwrecvfront_fast.v \
    $spw/spwstream.v \
    $spw/spw_axis_tx.v \
    $spw/spw_axis_rx.v \
    $spw/spw_axi_lite_regs.v \
    $spw/spw_axi_top.v \
    $example_dir/rtl/spw_loopback_axi.v \
    $example_dir/rtl/spw_dma_ram.v \
    $example_dir/rtl/spw_dma_ram_axi.v \
    $example_dir/rtl/spw_dma_bus.v \
    $example_dir/rtl/spw_loopback_dma.v \
    $dmaz/axidmaz_lite_chan.v \
    $dmaz/axidmaz_lite_mem.v \
    $dmaz/axidmaz_lite_rx.v \
    $dmaz/axidmaz_lite_tx.v \
    $dmaz/axidmaz_lite_core.v \
    $example_dir/rtl/spw_arty_a7100t_top.v ]
set incdirs [list $fcapz/rtl $dmaz_gen $dmaz]

set fast 0
if {[info exists ::env(SPW_FAST)] && $::env(SPW_FAST) eq "1"} { set fast 1 }

# External Pmod loopback (LOOPBACK_INTERNAL=0): the D/S signals leave the FPGA on
# Pmod JA and must be jumpered (JA1->JA7, JA4->JA10). Distinct bitstream name so
# it does not clobber the internal-loopback build.
set extgen [list]
set extsfx ""
if {[info exists ::env(SPW_EXTLOOP)] && $::env(SPW_EXTLOOP) eq "1"} {
    set extgen [list -generic LOOPBACK_INTERNAL=0]
    set extsfx "_ext"
}

# Optional link-rate override (LINK_TXDIVCNT): link rate = txclk/(divcnt+1).
set divsfx ""
set div_override ""
if {[info exists ::env(SPW_TXDIVCNT)]} {
    set div_override $::env(SPW_TXDIVCNT)
    set divsfx "_div$div_override"
}

if {$fast} {
    # Fast build: MMCM rxclk/txclk in their own domains -> exercises the
    # gray-coded rxclk->clk and clk<->txclk crossings and the core CDC
    # constraints (constraints/spw_cdc_rx.xdc and spw_cdc_tx.xdc).
    set fastdiv 0
    if {$div_override ne ""} { set fastdiv $div_override }
    read_xdc $example_dir/arty_a7100t_fast.xdc
    synth_design -top spw_arty_a7100t_top -part $part -include_dirs $incdirs \
        -generic RXIMPL=1 -generic TXIMPL=1 -generic RXCHUNK=2 -generic USE_MMCM=1 \
        -generic LINK_TXDIVCNT=$fastdiv {*}$extgen

    # Post-synthesis: the MMCM generated clocks and core CDC cells now exist.
    read_xdc $example_dir/arty_a7100t_fast_cdc.xdc
    read_xdc $root/constraints/spw_cdc_rx.xdc
    read_xdc $root/constraints/spw_cdc_tx.xdc
    set bit  $example_dir/spw_arty_a7100t_top_fast${extsfx}${divsfx}.bit
    set trpt $example_dir/timing_verilog_fast${extsfx}${divsfx}.rpt
    set urpt $example_dir/utilization_verilog_fast${extsfx}${divsfx}.rpt
} else {
    set gengen [list]
    if {$div_override ne ""} { set gengen [list -generic LINK_TXDIVCNT=$div_override] }
    read_xdc $example_dir/arty_a7100t.xdc
    synth_design -top spw_arty_a7100t_top -part $part -include_dirs $incdirs {*}$extgen {*}$gengen
    set bit  $example_dir/spw_arty_a7100t_top${extsfx}${divsfx}.bit
    set trpt $example_dir/timing_verilog${extsfx}${divsfx}.rpt
    set urpt $example_dir/utilization_verilog${extsfx}${divsfx}.rpt
}

opt_design
place_design
route_design
report_timing_summary -file $trpt
report_utilization    -file $urpt
write_bitstream -force $bit

puts "\n=== Verilog build complete: $bit ==="
