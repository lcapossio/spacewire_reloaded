/*
 * SPDX-License-Identifier: LGPL-2.1-or-later
 * Copyright (C) 2026 Leonardo Capossio - bard0 design
 * Author: Leonardo Capossio - bard0 design - hello@bard0.com
 *
 * Simulation-only AXI4-Lite handshake staller, placed between the loopback
 * engine (master) and spw_axi_top (slave). Each channel withholds its
 * handshake for a fixed number of cycles after VALID rises: AR, AW and B wait
 * STALL cycles, W and R wait STALL+1, so the channels fall out of step. A
 * stalled channel keeps READY (and, toward the master, R/B VALID) low, which
 * is legal slave behaviour, so a compliant master must keep its request
 * stable until the handshake. STALL = 0 is a plain pass-through.
 *
 * Error injection (one-shot): with ERR_RD_ADDR >= 0, the (ERR_SKIP+1)-th read
 * of that core address since reset is answered SLVERR with RDATA poisoned to
 * 0xDEADBEEF; with ERR_WR_ADDR >= 0, the (ERR_SKIP+1)-th write to that address
 * gets BRESP SLVERR (the write still reaches the core). Every other response
 * passes through, so a soft reset after the fault sees a healthy core.
 */

`timescale 1ns/1ps

module axil_stall_shim #(
    parameter integer STALL       = 0,
    parameter integer ERR_RD_ADDR = -1,   // core read address to fail once (-1: none)
    parameter integer ERR_WR_ADDR = -1,   // core write address to fail once (-1: none)
    parameter integer ERR_SKIP    = 0     // matching transfers to pass before the fault
) (
    input  wire        clk,
    input  wire        rst,

    // master side (engine)
    input  wire [7:0]  m_awaddr,
    input  wire        m_awvalid,
    output wire        m_awready,
    input  wire [31:0] m_wdata,
    input  wire [3:0]  m_wstrb,
    input  wire        m_wvalid,
    output wire        m_wready,
    output wire [1:0]  m_bresp,
    output wire        m_bvalid,
    input  wire        m_bready,
    input  wire [7:0]  m_araddr,
    input  wire        m_arvalid,
    output wire        m_arready,
    output wire [31:0] m_rdata,
    output wire [1:0]  m_rresp,
    output wire        m_rvalid,
    input  wire        m_rready,

    // slave side (spw_axi_top)
    output wire [7:0]  s_awaddr,
    output wire        s_awvalid,
    input  wire        s_awready,
    output wire [31:0] s_wdata,
    output wire [3:0]  s_wstrb,
    output wire        s_wvalid,
    input  wire        s_wready,
    input  wire [1:0]  s_bresp,
    input  wire        s_bvalid,
    output wire        s_bready,
    output wire [7:0]  s_araddr,
    output wire        s_arvalid,
    input  wire        s_arready,
    input  wire [31:0] s_rdata,
    input  wire [1:0]  s_rresp,
    input  wire        s_rvalid,
    output wire        s_rready
);

    localparam integer N_AW = STALL;
    localparam integer N_W  = (STALL == 0) ? 0 : STALL + 1;
    localparam integer N_B  = STALL;
    localparam integer N_AR = STALL;
    localparam integer N_R  = (STALL == 0) ? 0 : STALL + 1;

    reg [7:0] aw_cnt, w_cnt, b_cnt, ar_cnt, r_cnt;
    wire aw_open = (aw_cnt >= N_AW);
    wire w_open  = (w_cnt  >= N_W);
    wire b_open  = (b_cnt  >= N_B);
    wire ar_open = (ar_cnt >= N_AR);
    wire r_open  = (r_cnt  >= N_R);

    // Error injection: address of the transfer in flight, and how many
    // matching transfers have completed (saturates once the fault is spent).
    reg [7:0]  ar_q, aw_q;
    reg [15:0] rd_seen, wr_seen;
    wire rd_hit = (ERR_RD_ADDR >= 0) && (ar_q == ERR_RD_ADDR) && (rd_seen == ERR_SKIP);
    wire wr_hit = (ERR_WR_ADDR >= 0) && (aw_q == ERR_WR_ADDR) && (wr_seen == ERR_SKIP);

    assign s_awaddr  = m_awaddr;
    assign s_awvalid = m_awvalid && aw_open;
    assign m_awready = s_awready && aw_open;
    assign s_wdata   = m_wdata;
    assign s_wstrb   = m_wstrb;
    assign s_wvalid  = m_wvalid && w_open;
    assign m_wready  = s_wready && w_open;
    assign m_bresp   = wr_hit ? 2'b10 : s_bresp;
    assign m_bvalid  = s_bvalid && b_open;
    assign s_bready  = m_bready && b_open;
    assign s_araddr  = m_araddr;
    assign s_arvalid = m_arvalid && ar_open;
    assign m_arready = s_arready && ar_open;
    assign m_rdata   = rd_hit ? 32'hDEADBEEF : s_rdata;
    assign m_rresp   = rd_hit ? 2'b10 : s_rresp;
    assign m_rvalid  = s_rvalid && r_open;
    assign s_rready  = m_rready && r_open;

    // A channel's counter runs while its VALID waits and clears on the handshake.
    always @(posedge clk) begin
        if (rst) begin
            aw_cnt <= 8'd0; w_cnt <= 8'd0; b_cnt <= 8'd0;
            ar_cnt <= 8'd0; r_cnt <= 8'd0;
            ar_q <= 8'd0; aw_q <= 8'd0; rd_seen <= 16'd0; wr_seen <= 16'd0;
        end else begin
            if (m_arvalid && m_arready) ar_q <= m_araddr;
            if (m_awvalid && m_awready) aw_q <= m_awaddr;
            if (m_rvalid && m_rready && (ERR_RD_ADDR >= 0) && (ar_q == ERR_RD_ADDR) &&
                (rd_seen <= ERR_SKIP))
                rd_seen <= rd_seen + 16'd1;
            if (m_bvalid && m_bready && (ERR_WR_ADDR >= 0) && (aw_q == ERR_WR_ADDR) &&
                (wr_seen <= ERR_SKIP))
                wr_seen <= wr_seen + 16'd1;
            if (m_awvalid && m_awready)  aw_cnt <= 8'd0;
            else if (m_awvalid && !aw_open) aw_cnt <= aw_cnt + 8'd1;
            if (m_wvalid && m_wready)    w_cnt <= 8'd0;
            else if (m_wvalid && !w_open)   w_cnt <= w_cnt + 8'd1;
            if (m_bvalid && m_bready)    b_cnt <= 8'd0;
            else if (s_bvalid && !b_open)   b_cnt <= b_cnt + 8'd1;
            if (m_arvalid && m_arready)  ar_cnt <= 8'd0;
            else if (m_arvalid && !ar_open) ar_cnt <= ar_cnt + 8'd1;
            if (m_rvalid && m_rready)    r_cnt <= 8'd0;
            else if (s_rvalid && !r_open)   r_cnt <= r_cnt + 8'd1;
        end
    end

endmodule
