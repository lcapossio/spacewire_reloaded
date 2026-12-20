/*
 * SPDX-License-Identifier: LGPL-2.1-or-later
 * Copyright (C) 2026 Leonardo Capossio - bard0 design
 * Author: Leonardo Capossio - bard0 design - hello@bard0.com
 *
 * AXI4 slave on port B of spw_dma_ram for the axidmaZero Lite memory
 * master: 32-bit data, INCR bursts of 4-byte beats, no IDs. One read burst
 * and one write burst may be in flight together (Lite's TX reads while its
 * RX writes); they share the RAM port clock by clock. While both are open
 * the port alternates between a read slot and a write slot, decided by a
 * register, so WREADY is a function of registers only (no path from WVALID
 * or RREADY), and a write burst waiting for its W data never blocks reads.
 *
 * The memory sits at BASE and spans 2^AW words. A beat outside it is not
 * written / reads 0 and answers DECERR, so a stray DMA address faults the
 * DMA channel instead of aliasing into the buffer.
 *
 * A read beat takes two clocks (address, then data into the R register), so
 * one read burst moves a word every other clock, ample for a SpaceWire link
 * (at most 10 MChar/s on the fast example). Writes take a beat per clock.
 * Synchronous active-high reset.
 */

`timescale 1ns/1ps

module spw_dma_ram_axi #(
    parameter integer AW   = 11,
    parameter [31:0]  BASE = 32'h1000_0000
) (
    input  wire          clk,
    input  wire          rst,

    input  wire [31:0]   s_axi_awaddr,
    input  wire [7:0]    s_axi_awlen,
    input  wire          s_axi_awvalid,
    output reg           s_axi_awready,
    input  wire [31:0]   s_axi_wdata,
    input  wire [3:0]    s_axi_wstrb,
    input  wire          s_axi_wlast,
    input  wire          s_axi_wvalid,
    output wire          s_axi_wready,
    output reg  [1:0]    s_axi_bresp,
    output reg           s_axi_bvalid,
    input  wire          s_axi_bready,

    input  wire [31:0]   s_axi_araddr,
    input  wire [7:0]    s_axi_arlen,
    input  wire          s_axi_arvalid,
    output reg           s_axi_arready,
    output reg  [31:0]   s_axi_rdata,
    output reg  [1:0]    s_axi_rresp,
    output reg           s_axi_rlast,
    output reg           s_axi_rvalid,
    input  wire          s_axi_rready,

    output wire          ram_en,
    output wire [3:0]    ram_we,
    output wire [AW-1:0] ram_addr,
    output wire [31:0]   ram_wdata,
    input  wire [31:0]   ram_rdata
);

    localparam [1:0] RESP_OKAY   = 2'b00;
    localparam [1:0] RESP_DECERR = 2'b11;

    // Word index within the memory, and whether a byte address is inside it.
    function in_mem;
        input [31:0] a;
        begin
            in_mem = ((a - BASE) >> 2) < (32'd1 << AW) && a >= BASE;
        end
    endfunction

    // ---------------- write burst ----------------
    reg         wr_act;     // AW taken, data beats pending
    reg  [31:0] wr_addr;
    reg  [1:0]  wr_resp;    // worst response over the burst

    // ---------------- read burst ----------------
    reg         rd_act;     // AR taken, beats pending
    reg  [31:0] rd_addr;
    reg  [7:0]  rd_left;    // beats still to issue, minus one
    reg         rd_wait;    // a RAM read issued last clock
    reg         rd_wait_ok; // that read was inside the memory
    reg         rd_wait_last;

    // A read beat may be issued when the R register will be free next clock.
    wire rd_want = rd_act && !rd_wait && (!s_axi_rvalid || s_axi_rready);
    // The write side owns the port in every clock that is not a read slot.
    reg  rd_slot;           // this clock is the read burst's (both open)
    wire wr_rdy  = wr_act && !s_axi_bvalid && !rd_slot;
    wire wr_go   = wr_rdy && s_axi_wvalid;
    wire rd_go   = rd_want && !wr_rdy;

    assign s_axi_wready = wr_rdy;

    wire wr_ok = in_mem(wr_addr);
    wire rd_ok = in_mem(rd_addr);

    assign ram_en    = rd_go || (wr_go && wr_ok);
    assign ram_we    = (wr_go && wr_ok) ? s_axi_wstrb : 4'd0;
    assign ram_addr  = rd_go ? rd_addr[AW+1:2] : wr_addr[AW+1:2];
    assign ram_wdata = s_axi_wdata;

    always @(posedge clk) begin
        if (rst) begin
            s_axi_awready <= 1'b1;
            s_axi_bvalid  <= 1'b0;
            s_axi_bresp   <= RESP_OKAY;
            wr_act        <= 1'b0;
            wr_addr       <= 32'd0;
            wr_resp       <= RESP_OKAY;
            s_axi_arready <= 1'b1;
            s_axi_rvalid  <= 1'b0;
            s_axi_rlast   <= 1'b0;
            s_axi_rdata   <= 32'd0;
            s_axi_rresp   <= RESP_OKAY;
            rd_act        <= 1'b0;
            rd_addr       <= 32'd0;
            rd_left       <= 8'd0;
            rd_wait       <= 1'b0;
            rd_wait_ok    <= 1'b0;
            rd_wait_last  <= 1'b0;
            rd_slot       <= 1'b0;
        end else begin
            rd_slot <= rd_act && wr_act && !rd_slot;

            // ---- write ----
            if (s_axi_awvalid && s_axi_awready) begin
                s_axi_awready <= 1'b0;
                wr_act        <= 1'b1;
                wr_addr       <= s_axi_awaddr;
                wr_resp       <= RESP_OKAY;
            end
            if (wr_go) begin
                wr_addr <= wr_addr + 32'd4;
                if (!wr_ok)
                    wr_resp <= RESP_DECERR;
                if (s_axi_wlast) begin
                    wr_act       <= 1'b0;
                    s_axi_bvalid <= 1'b1;
                    s_axi_bresp  <= wr_ok ? wr_resp : RESP_DECERR;
                end
            end
            if (s_axi_bvalid && s_axi_bready) begin
                s_axi_bvalid  <= 1'b0;
                s_axi_awready <= 1'b1;
            end

            // ---- read ----
            if (s_axi_arvalid && s_axi_arready) begin
                s_axi_arready <= 1'b0;
                rd_act        <= 1'b1;
                rd_addr       <= s_axi_araddr;
                rd_left       <= s_axi_arlen;
            end
            if (s_axi_rvalid && s_axi_rready) begin
                s_axi_rvalid <= 1'b0;
                s_axi_rlast  <= 1'b0;
                if (s_axi_rlast)
                    s_axi_arready <= 1'b1;
            end
            rd_wait <= rd_go;
            if (rd_go) begin
                rd_wait_ok   <= rd_ok;
                rd_wait_last <= (rd_left == 8'd0);
                rd_addr      <= rd_addr + 32'd4;
                rd_left      <= rd_left - 8'd1;
                if (rd_left == 8'd0)
                    rd_act <= 1'b0;
            end
            if (rd_wait) begin
                s_axi_rvalid <= 1'b1;
                s_axi_rlast  <= rd_wait_last;
                s_axi_rdata  <= rd_wait_ok ? ram_rdata : 32'd0;
                s_axi_rresp  <= rd_wait_ok ? RESP_OKAY : RESP_DECERR;
            end
        end
    end

endmodule
