/*
 * SPDX-License-Identifier: LGPL-2.1-or-later
 * Copyright (C) 2026 Leonardo Capossio - bard0 design
 * Author: Leonardo Capossio - bard0 design - hello@bard0.com
 *
 * SpaceWire loopback example engine with an axidmaZero Lite DMA as its host
 * data path. Same ports as spw_loopback_axi, so a board top swaps one for
 * the other; inside:
 *
 *   host AXI4 --> spw_dma_bus --+--> spw_loopback_axi (HOST_DMA = 1)
 *                               +--> axidmaz_lite_core registers
 *                               +--> spw_dma_ram port A
 *   axidmaz_lite_core memory master --> spw_dma_ram_axi --> spw_dma_ram port B
 *   axidmaz_lite_core streams <--> engine dma_tx / dma_rx <--> spw_axi_top
 *
 * Host address map (see spw_dma_bus.v):
 *   0x0000_0000  example engine registers (spw_loopback_axi.v)
 *   0x0001_0000  axidmaZero Lite registers (third_party/axidmaZero,
 *                docs/abi_lite.md): management at +0x000, TX channel at
 *                +0x8000, RX channel at +0x8040
 *   0x1000_0000  DMA buffer RAM, 4 * 2^MEM_AW bytes, the same address on
 *                the DMA side
 *
 * The Lite core is built for the direct tier (one transfer per channel
 * through ADDR / LEN registers), 8-bit streams and TX_USER = 1, so a TX
 * transfer with LEN.TLAST_TUSER ends its packet with an EEP. SpaceWire's
 * end marker travels as a byte of its own (spw_axis_tx / spw_axis_rx): a TX
 * buffer holds the payload plus one marker byte (LEN = payload + 1), and a
 * received packet is written as its payload plus the marker byte (0x00 EOP,
 * 0x01 EEP, with STATUS.BAD set for an EEP).
 *
 * The DMA streams move only while the engine is in data-mover mode
 * (CTRL[0] selftest_en = 0). Switch modes only with both DMA channels idle:
 * a packet cut by a mode switch is not ended for it.
 *
 * axidmaz_lite_core needs the generated header axidmazero_lite.vh on the
 * include path (third_party/axidmaZero/scripts/gen_abi.py --headers-only).
 */

`timescale 1ns/1ps

module spw_loopback_dma #(
    parameter [31:0] EXAMPLE_ID    = 32'h5350574C, // "SPWL"
    parameter [31:0] EXAMPLE_VER   = 32'h00010256, // 1.02, low byte 'V' = Verilog
    parameter [7:0]  LINK_TXDIVCNT = 8'd9,
    parameter [7:0]  SELFTEST_LEN  = 8'd16,
    parameter [7:0]  SELFTEST_PKTS = 8'd4,
    parameter [31:0] CLK_HZ        = 32'd100_000_000, // a multiple of 1 MHz
    parameter integer MEM_AW       = 11,               // 2^11 words = 8 KiB
    parameter integer DMA_MAX_LEN  = 2048              // TX bytes / RX capacity
) (
    input  wire        clk,
    input  wire        rst,

    // ---- AXI4 slave (from fpgacapZero EJTAG-AXI bridge) ----
    input  wire [31:0] s_axi_awaddr,
    input  wire [7:0]  s_axi_awlen,
    input  wire [2:0]  s_axi_awsize,
    input  wire [1:0]  s_axi_awburst,
    input  wire        s_axi_awvalid,
    output wire        s_axi_awready,
    input  wire [31:0] s_axi_wdata,
    input  wire [3:0]  s_axi_wstrb,
    input  wire        s_axi_wlast,
    input  wire        s_axi_wvalid,
    output wire        s_axi_wready,
    output wire [1:0]  s_axi_bresp,
    output wire        s_axi_bvalid,
    input  wire        s_axi_bready,
    input  wire [31:0] s_axi_araddr,
    input  wire [7:0]  s_axi_arlen,
    input  wire [2:0]  s_axi_arsize,
    input  wire [1:0]  s_axi_arburst,
    input  wire        s_axi_arvalid,
    output wire        s_axi_arready,
    output wire [31:0] s_axi_rdata,
    output wire [1:0]  s_axi_rresp,
    output wire        s_axi_rlast,
    output wire        s_axi_rvalid,
    input  wire        s_axi_rready,

    // ---- AXI4-Lite master (to spw_axi_top) ----
    output wire [7:0]  m_axil_awaddr,
    output wire        m_axil_awvalid,
    input  wire        m_axil_awready,
    output wire [31:0] m_axil_wdata,
    output wire [3:0]  m_axil_wstrb,
    output wire        m_axil_wvalid,
    input  wire        m_axil_wready,
    input  wire [1:0]  m_axil_bresp,
    input  wire        m_axil_bvalid,
    output wire        m_axil_bready,
    output wire [7:0]  m_axil_araddr,
    output wire        m_axil_arvalid,
    input  wire        m_axil_arready,
    input  wire [31:0] m_axil_rdata,
    input  wire [1:0]  m_axil_rresp,
    input  wire        m_axil_rvalid,
    output wire        m_axil_rready,

    // ---- AXI-Stream master: SpaceWire N-Char TX (to spw_axi_top s_axis) ----
    output wire [7:0]  m_axis_tdata,
    output wire        m_axis_tvalid,
    input  wire        m_axis_tready,
    output wire        m_axis_tlast,
    output wire [0:0]  m_axis_tuser,

    // ---- AXI-Stream slave: SpaceWire N-Char RX (from spw_axi_top m_axis) ----
    input  wire [7:0]  s_axis_tdata,
    input  wire        s_axis_tvalid,
    output wire        s_axis_tready,
    input  wire        s_axis_tlast,
    input  wire [0:0]  s_axis_tuser,

    // ---- Status sideband (EIO / LED / ELA) ----
    output wire        link_running,
    output wire        selftest_pass,
    output wire        selftest_done,
    output wire        bringup_done,

    // ---- Internal-loopback error injection ----
    output wire        inj_freeze,
    output wire        inj_invert
);

    localparam [31:0] MEM_BASE = 32'h1000_0000;

    // ---------------- host interconnect ----------------
    wire [31:0] e_awaddr, e_wdata, e_araddr, e_rdata;
    wire [7:0]  e_awlen, e_arlen;
    wire [2:0]  e_awsize, e_arsize;
    wire [1:0]  e_awburst, e_arburst, e_bresp, e_rresp;
    wire [3:0]  e_wstrb;
    wire        e_awvalid, e_awready, e_wlast, e_wvalid, e_wready;
    wire        e_bvalid, e_bready, e_arvalid, e_arready;
    wire        e_rlast, e_rvalid, e_rready;

    wire [15:0] c_awaddr, c_araddr;
    wire [31:0] c_wdata, c_rdata;
    wire [3:0]  c_wstrb;
    wire [1:0]  c_bresp, c_rresp;
    wire        c_awvalid, c_awready, c_wvalid, c_wready, c_bvalid, c_bready;
    wire        c_arvalid, c_arready, c_rvalid, c_rready;

    wire              ra_en, rb_en;
    wire [3:0]        ra_we, rb_we;
    wire [MEM_AW-1:0] ra_addr, rb_addr;
    wire [31:0]       ra_wdata, ra_rdata, rb_wdata, rb_rdata;

    spw_dma_bus #(.AW(MEM_AW), .MEM_BASE(MEM_BASE)) u_bus (
        .clk(clk), .rst(rst),
        .s_axi_awaddr(s_axi_awaddr), .s_axi_awlen(s_axi_awlen),
        .s_axi_awsize(s_axi_awsize), .s_axi_awburst(s_axi_awburst),
        .s_axi_awvalid(s_axi_awvalid), .s_axi_awready(s_axi_awready),
        .s_axi_wdata(s_axi_wdata), .s_axi_wstrb(s_axi_wstrb), .s_axi_wlast(s_axi_wlast),
        .s_axi_wvalid(s_axi_wvalid), .s_axi_wready(s_axi_wready),
        .s_axi_bresp(s_axi_bresp), .s_axi_bvalid(s_axi_bvalid), .s_axi_bready(s_axi_bready),
        .s_axi_araddr(s_axi_araddr), .s_axi_arlen(s_axi_arlen),
        .s_axi_arsize(s_axi_arsize), .s_axi_arburst(s_axi_arburst),
        .s_axi_arvalid(s_axi_arvalid), .s_axi_arready(s_axi_arready),
        .s_axi_rdata(s_axi_rdata), .s_axi_rresp(s_axi_rresp), .s_axi_rlast(s_axi_rlast),
        .s_axi_rvalid(s_axi_rvalid), .s_axi_rready(s_axi_rready),
        .m_eng_awaddr(e_awaddr), .m_eng_awlen(e_awlen), .m_eng_awsize(e_awsize),
        .m_eng_awburst(e_awburst), .m_eng_awvalid(e_awvalid), .m_eng_awready(e_awready),
        .m_eng_wdata(e_wdata), .m_eng_wstrb(e_wstrb), .m_eng_wlast(e_wlast),
        .m_eng_wvalid(e_wvalid), .m_eng_wready(e_wready),
        .m_eng_bresp(e_bresp), .m_eng_bvalid(e_bvalid), .m_eng_bready(e_bready),
        .m_eng_araddr(e_araddr), .m_eng_arlen(e_arlen), .m_eng_arsize(e_arsize),
        .m_eng_arburst(e_arburst), .m_eng_arvalid(e_arvalid), .m_eng_arready(e_arready),
        .m_eng_rdata(e_rdata), .m_eng_rresp(e_rresp), .m_eng_rlast(e_rlast),
        .m_eng_rvalid(e_rvalid), .m_eng_rready(e_rready),
        .m_csr_awaddr(c_awaddr), .m_csr_awvalid(c_awvalid), .m_csr_awready(c_awready),
        .m_csr_wdata(c_wdata), .m_csr_wstrb(c_wstrb), .m_csr_wvalid(c_wvalid),
        .m_csr_wready(c_wready), .m_csr_bresp(c_bresp), .m_csr_bvalid(c_bvalid),
        .m_csr_bready(c_bready), .m_csr_araddr(c_araddr), .m_csr_arvalid(c_arvalid),
        .m_csr_arready(c_arready), .m_csr_rdata(c_rdata), .m_csr_rresp(c_rresp),
        .m_csr_rvalid(c_rvalid), .m_csr_rready(c_rready),
        .ram_en(ra_en), .ram_we(ra_we), .ram_addr(ra_addr),
        .ram_wdata(ra_wdata), .ram_rdata(ra_rdata)
    );

    // ---------------- example engine ----------------
    wire [7:0] dtx_tdata, drx_tdata;
    wire       dtx_tvalid, dtx_tready, dtx_tlast, dtx_tuser;
    wire       drx_tvalid, drx_tready, drx_tlast, drx_tuser;

    spw_loopback_axi #(
        .EXAMPLE_ID(EXAMPLE_ID),
        .EXAMPLE_VER(EXAMPLE_VER),
        .LINK_TXDIVCNT(LINK_TXDIVCNT),
        .SELFTEST_LEN(SELFTEST_LEN),
        .SELFTEST_PKTS(SELFTEST_PKTS),
        .HOST_DMA(1)
    ) u_engine (
        .clk(clk), .rst(rst),
        .s_axi_awaddr(e_awaddr), .s_axi_awlen(e_awlen), .s_axi_awsize(e_awsize),
        .s_axi_awburst(e_awburst), .s_axi_awvalid(e_awvalid), .s_axi_awready(e_awready),
        .s_axi_wdata(e_wdata), .s_axi_wstrb(e_wstrb), .s_axi_wlast(e_wlast),
        .s_axi_wvalid(e_wvalid), .s_axi_wready(e_wready),
        .s_axi_bresp(e_bresp), .s_axi_bvalid(e_bvalid), .s_axi_bready(e_bready),
        .s_axi_araddr(e_araddr), .s_axi_arlen(e_arlen), .s_axi_arsize(e_arsize),
        .s_axi_arburst(e_arburst), .s_axi_arvalid(e_arvalid), .s_axi_arready(e_arready),
        .s_axi_rdata(e_rdata), .s_axi_rresp(e_rresp), .s_axi_rlast(e_rlast),
        .s_axi_rvalid(e_rvalid), .s_axi_rready(e_rready),
        .m_axil_awaddr(m_axil_awaddr), .m_axil_awvalid(m_axil_awvalid),
        .m_axil_awready(m_axil_awready), .m_axil_wdata(m_axil_wdata),
        .m_axil_wstrb(m_axil_wstrb), .m_axil_wvalid(m_axil_wvalid),
        .m_axil_wready(m_axil_wready), .m_axil_bresp(m_axil_bresp),
        .m_axil_bvalid(m_axil_bvalid), .m_axil_bready(m_axil_bready),
        .m_axil_araddr(m_axil_araddr), .m_axil_arvalid(m_axil_arvalid),
        .m_axil_arready(m_axil_arready), .m_axil_rdata(m_axil_rdata),
        .m_axil_rresp(m_axil_rresp), .m_axil_rvalid(m_axil_rvalid),
        .m_axil_rready(m_axil_rready),
        .m_axis_tdata(m_axis_tdata), .m_axis_tvalid(m_axis_tvalid),
        .m_axis_tready(m_axis_tready), .m_axis_tlast(m_axis_tlast),
        .m_axis_tuser(m_axis_tuser),
        .s_axis_tdata(s_axis_tdata), .s_axis_tvalid(s_axis_tvalid),
        .s_axis_tready(s_axis_tready), .s_axis_tlast(s_axis_tlast),
        .s_axis_tuser(s_axis_tuser),
        .dma_tx_tdata(dtx_tdata), .dma_tx_tvalid(dtx_tvalid), .dma_tx_tready(dtx_tready),
        .dma_tx_tlast(dtx_tlast), .dma_tx_tuser(dtx_tuser),
        .dma_rx_tdata(drx_tdata), .dma_rx_tvalid(drx_tvalid), .dma_rx_tready(drx_tready),
        .dma_rx_tlast(drx_tlast), .dma_rx_tuser(drx_tuser),
        .link_running(link_running), .selftest_pass(selftest_pass),
        .selftest_done(selftest_done), .bringup_done(bringup_done),
        .inj_freeze(inj_freeze), .inj_invert(inj_invert)
    );

    // ---------------- axidmaZero Lite ----------------
    wire [31:0] dm_araddr, dm_rdata, dm_awaddr, dm_wdata;
    wire [7:0]  dm_arlen, dm_awlen;
    wire [3:0]  dm_wstrb;
    wire [1:0]  dm_rresp, dm_bresp;
    wire        dm_arvalid, dm_arready, dm_rlast, dm_rvalid, dm_rready;
    wire        dm_awvalid, dm_awready, dm_wlast, dm_wvalid, dm_wready;
    wire        dm_bvalid, dm_bready;

    axidmaz_lite_core #(
        .DESCRIPTOR_RING(0),
        .MAX_LEN(DMA_MAX_LEN),
        .RX_CAP_MAX(DMA_MAX_LEN),
        .MAX_BURST(16),
        .OUTSTANDING(1),
        .CLK_HZ(CLK_HZ),
        .ST_BYTES_LOG2(0),
        .TX_USER(1)
    ) u_dma (
        .clk(clk), .rst_n(!rst),
        .s_axil_awaddr(c_awaddr), .s_axil_awvalid(c_awvalid), .s_axil_awready(c_awready),
        .s_axil_wdata(c_wdata), .s_axil_wstrb(c_wstrb), .s_axil_wvalid(c_wvalid),
        .s_axil_wready(c_wready), .s_axil_bresp(c_bresp), .s_axil_bvalid(c_bvalid),
        .s_axil_bready(c_bready), .s_axil_araddr(c_araddr), .s_axil_arvalid(c_arvalid),
        .s_axil_arready(c_arready), .s_axil_rdata(c_rdata), .s_axil_rresp(c_rresp),
        .s_axil_rvalid(c_rvalid), .s_axil_rready(c_rready),
        .irq(),
        .m_axis_tvalid(dtx_tvalid), .m_axis_tready(dtx_tready),
        .m_axis_tdata(dtx_tdata), .m_axis_tlast(dtx_tlast),
        .s_axis_tvalid(drx_tvalid), .s_axis_tready(drx_tready),
        .s_axis_tdata(drx_tdata), .s_axis_tlast(drx_tlast), .s_axis_tuser(drx_tuser),
        .m_axi_araddr(dm_araddr), .m_axi_arlen(dm_arlen), .m_axi_arsize(),
        .m_axi_arburst(), .m_axi_arlock(), .m_axi_arcache(), .m_axi_arprot(),
        .m_axi_arqos(), .m_axi_arvalid(dm_arvalid), .m_axi_arready(dm_arready),
        .m_axi_rdata(dm_rdata), .m_axi_rresp(dm_rresp), .m_axi_rlast(dm_rlast),
        .m_axi_rvalid(dm_rvalid), .m_axi_rready(dm_rready),
        .m_axi_awaddr(dm_awaddr), .m_axi_awlen(dm_awlen), .m_axi_awsize(),
        .m_axi_awburst(), .m_axi_awlock(), .m_axi_awcache(), .m_axi_awprot(),
        .m_axi_awqos(), .m_axi_awvalid(dm_awvalid), .m_axi_awready(dm_awready),
        .m_axi_wdata(dm_wdata), .m_axi_wstrb(dm_wstrb), .m_axi_wlast(dm_wlast),
        .m_axi_wvalid(dm_wvalid), .m_axi_wready(dm_wready),
        .m_axi_bresp(dm_bresp), .m_axi_bvalid(dm_bvalid), .m_axi_bready(dm_bready),
        .m_axis_tkeep(), .s_axis_tkeep(1'b1),
        .m_axis_tuser(dtx_tuser)
    );

    // The Lite master always accepts R and B (RREADY = BREADY = 1).
    spw_dma_ram_axi #(.AW(MEM_AW), .BASE(MEM_BASE)) u_ram_axi (
        .clk(clk), .rst(rst),
        .s_axi_awaddr(dm_awaddr), .s_axi_awlen(dm_awlen), .s_axi_awvalid(dm_awvalid),
        .s_axi_awready(dm_awready), .s_axi_wdata(dm_wdata), .s_axi_wstrb(dm_wstrb),
        .s_axi_wlast(dm_wlast), .s_axi_wvalid(dm_wvalid), .s_axi_wready(dm_wready),
        .s_axi_bresp(dm_bresp), .s_axi_bvalid(dm_bvalid), .s_axi_bready(dm_bready),
        .s_axi_araddr(dm_araddr), .s_axi_arlen(dm_arlen), .s_axi_arvalid(dm_arvalid),
        .s_axi_arready(dm_arready), .s_axi_rdata(dm_rdata), .s_axi_rresp(dm_rresp),
        .s_axi_rlast(dm_rlast), .s_axi_rvalid(dm_rvalid), .s_axi_rready(dm_rready),
        .ram_en(rb_en), .ram_we(rb_we), .ram_addr(rb_addr),
        .ram_wdata(rb_wdata), .ram_rdata(rb_rdata)
    );

    spw_dma_ram #(.AW(MEM_AW)) u_ram (
        .clk(clk),
        .a_en(ra_en), .a_we(ra_we), .a_addr(ra_addr), .a_wdata(ra_wdata), .a_rdata(ra_rdata),
        .b_en(rb_en), .b_we(rb_we), .b_addr(rb_addr), .b_wdata(rb_wdata), .b_rdata(rb_rdata)
    );

endmodule
