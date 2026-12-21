/*
 * SPDX-License-Identifier: LGPL-2.1-or-later
 * Copyright (C) 2026 Leonardo Capossio - bard0 design
 * Author: Leonardo Capossio - bard0 design - hello@bard0.com
 *
 * Host interconnect of the DMA example: one AXI4 slave (the fpgacapZero
 * EJTAG-AXI bridge, or the simulation host) to three targets.
 *
 *   0x0000_0000 - 0x0000_FFFF  example engine (spw_loopback_axi), AXI4
 *                              passed through unchanged (the engine
 *                              answers 0 above its 256-byte map, so
 *                              0x100 does not alias)
 *   0x0001_0000 - 0x0001_FFFF  axidmaZero Lite registers, AXI4-Lite, one
 *                              transfer per beat of a burst
 *   MEM_BASE + 4 * 2^AW        DMA buffer RAM (port A of spw_dma_ram)
 *   anything else              DECERR (reads return 0, writes are dropped)
 *
 * One transaction (a read or a write burst) at a time, as the bridge
 * issues them; a pending read goes before a pending write. Once an engine
 * write's last W beat is taken, the next W beat (AXI lets a host offer it
 * before its AW) is not passed to the engine: it waits for its own write. Bursts are INCR
 * with 4-byte beats; a RAM burst that runs past the memory answers DECERR
 * for the beats outside it. Synchronous active-high reset.
 */

`timescale 1ns/1ps

module spw_dma_bus #(
    parameter integer AW       = 11,
    parameter [31:0]  MEM_BASE = 32'h1000_0000
) (
    input  wire          clk,
    input  wire          rst,

    // ---- host AXI4 slave ----
    input  wire [31:0]   s_axi_awaddr,
    input  wire [7:0]    s_axi_awlen,
    input  wire [2:0]    s_axi_awsize,
    input  wire [1:0]    s_axi_awburst,
    input  wire          s_axi_awvalid,
    output reg           s_axi_awready,
    input  wire [31:0]   s_axi_wdata,
    input  wire [3:0]    s_axi_wstrb,
    input  wire          s_axi_wlast,
    input  wire          s_axi_wvalid,
    output reg           s_axi_wready,
    output reg  [1:0]    s_axi_bresp,
    output reg           s_axi_bvalid,
    input  wire          s_axi_bready,
    input  wire [31:0]   s_axi_araddr,
    input  wire [7:0]    s_axi_arlen,
    input  wire [2:0]    s_axi_arsize,
    input  wire [1:0]    s_axi_arburst,
    input  wire          s_axi_arvalid,
    output reg           s_axi_arready,
    output reg  [31:0]   s_axi_rdata,
    output reg  [1:0]    s_axi_rresp,
    output reg           s_axi_rlast,
    output reg           s_axi_rvalid,
    input  wire          s_axi_rready,

    // ---- engine AXI4 master (pass-through) ----
    output wire [31:0]   m_eng_awaddr,
    output wire [7:0]    m_eng_awlen,
    output wire [2:0]    m_eng_awsize,
    output wire [1:0]    m_eng_awburst,
    output reg           m_eng_awvalid,
    input  wire          m_eng_awready,
    output wire [31:0]   m_eng_wdata,
    output wire [3:0]    m_eng_wstrb,
    output wire          m_eng_wlast,
    output reg           m_eng_wvalid,
    input  wire          m_eng_wready,
    input  wire [1:0]    m_eng_bresp,
    input  wire          m_eng_bvalid,
    output reg           m_eng_bready,
    output wire [31:0]   m_eng_araddr,
    output wire [7:0]    m_eng_arlen,
    output wire [2:0]    m_eng_arsize,
    output wire [1:0]    m_eng_arburst,
    output reg           m_eng_arvalid,
    input  wire          m_eng_arready,
    input  wire [31:0]   m_eng_rdata,
    input  wire [1:0]    m_eng_rresp,
    input  wire          m_eng_rlast,
    input  wire          m_eng_rvalid,
    output reg           m_eng_rready,

    // ---- axidmaZero Lite register AXI4-Lite master ----
    output reg  [15:0]   m_csr_awaddr,
    output reg           m_csr_awvalid,
    input  wire          m_csr_awready,
    output reg  [31:0]   m_csr_wdata,
    output reg  [3:0]    m_csr_wstrb,
    output reg           m_csr_wvalid,
    input  wire          m_csr_wready,
    input  wire [1:0]    m_csr_bresp,
    input  wire          m_csr_bvalid,
    output reg           m_csr_bready,
    output reg  [15:0]   m_csr_araddr,
    output reg           m_csr_arvalid,
    input  wire          m_csr_arready,
    input  wire [31:0]   m_csr_rdata,
    input  wire [1:0]    m_csr_rresp,
    input  wire          m_csr_rvalid,
    output reg           m_csr_rready,

    // ---- DMA buffer RAM, port A ----
    output reg           ram_en,
    output reg  [3:0]    ram_we,
    output reg  [AW-1:0] ram_addr,
    output reg  [31:0]   ram_wdata,
    input  wire [31:0]   ram_rdata
);

    localparam [1:0] RESP_OKAY   = 2'b00;
    localparam [1:0] RESP_DECERR = 2'b11;

    localparam [1:0] T_ENG = 2'd0, T_CSR = 2'd1, T_RAM = 2'd2, T_ERR = 2'd3;

    function [1:0] target;
        input [31:0] a;
        begin
            if (a[31:16] == 16'h0000)      target = T_ENG;
            else if (a[31:16] == 16'h0001) target = T_CSR;
            else if (a >= MEM_BASE && ((a - MEM_BASE) >> 2) < (32'd1 << AW))
                                           target = T_RAM;
            else                           target = T_ERR;
        end
    endfunction

    function in_mem;
        input [31:0] a;
        begin
            in_mem = (a >= MEM_BASE) && (((a - MEM_BASE) >> 2) < (32'd1 << AW));
        end
    endfunction

    // The engine sees the host's address and burst fields as they are.
    assign m_eng_awaddr  = s_axi_awaddr;
    assign m_eng_awlen   = s_axi_awlen;
    assign m_eng_awsize  = s_axi_awsize;
    assign m_eng_awburst = s_axi_awburst;
    assign m_eng_wdata   = s_axi_wdata;
    assign m_eng_wstrb   = s_axi_wstrb;
    assign m_eng_wlast   = s_axi_wlast;
    assign m_eng_araddr  = s_axi_araddr;
    assign m_eng_arlen   = s_axi_arlen;
    assign m_eng_arsize  = s_axi_arsize;
    assign m_eng_arburst = s_axi_arburst;

    localparam [3:0]
        S_IDLE    = 4'd0,
        S_ENG_RD  = 4'd1,   // engine read: AR, then R beats to RLAST
        S_ENG_WR  = 4'd2,   // engine write: AW, W beats, B
        S_RD_BEAT = 4'd3,   // local read: fetch one beat
        S_RD_RAM  = 4'd4,   // local read: RAM data arrives
        S_RD_CSR  = 4'd5,   // local read: CSR AR / R in progress
        S_RD_OUT  = 4'd6,   // local read: beat on R
        S_WR_BEAT = 4'd7,   // local write: wait for a W beat
        S_WR_CSR  = 4'd8,   // local write: CSR AW / W / B in progress
        S_WR_RESP = 4'd9;   // local write: B to the host

    reg [3:0]  state;
    reg [1:0]  tgt;
    reg [31:0] addr;        // address of the current local beat
    reg [7:0]  left;        // local beats left after the current one
    reg [1:0]  wresp;       // worst write response of the local burst
    reg        eng_ar_done; // engine pass-through: AR / AW already taken
    reg        eng_aw_done;
    reg        eng_w_done;  // engine pass-through: last W beat already taken

    // Engine pass-through, combinational while the state owns the engine.
    always @(*) begin
        m_eng_arvalid = 1'b0;
        m_eng_rready  = 1'b0;
        m_eng_awvalid = 1'b0;
        m_eng_wvalid  = 1'b0;
        m_eng_bready  = 1'b0;
        if (state == S_ENG_RD) begin
            m_eng_arvalid = s_axi_arvalid && !eng_ar_done;
            m_eng_rready  = s_axi_rready;
        end
        if (state == S_ENG_WR) begin
            m_eng_awvalid = s_axi_awvalid && !eng_aw_done;
            m_eng_wvalid  = s_axi_wvalid && !eng_w_done;
            m_eng_bready  = s_axi_bready;
        end
    end

    // Host-facing handshakes: the engine's while it is passed through, the
    // local state machine's otherwise.
    reg        l_arready, l_awready, l_wready;
    reg        l_rvalid, l_rlast, l_bvalid;
    reg [31:0] l_rdata;
    reg [1:0]  l_rresp, l_bresp;

    always @(*) begin
        s_axi_arready = l_arready;
        s_axi_rvalid  = l_rvalid;
        s_axi_rdata   = l_rdata;
        s_axi_rresp   = l_rresp;
        s_axi_rlast   = l_rlast;
        s_axi_awready = l_awready;
        s_axi_wready  = l_wready;
        s_axi_bvalid  = l_bvalid;
        s_axi_bresp   = l_bresp;
        if (state == S_ENG_RD) begin
            s_axi_arready = m_eng_arready && !eng_ar_done;
            s_axi_rvalid  = m_eng_rvalid;
            s_axi_rdata   = m_eng_rdata;
            s_axi_rresp   = m_eng_rresp;
            s_axi_rlast   = m_eng_rlast;
        end
        if (state == S_ENG_WR) begin
            s_axi_awready = m_eng_awready && !eng_aw_done;
            s_axi_wready  = m_eng_wready && !eng_w_done;
            s_axi_bvalid  = m_eng_bvalid;
            s_axi_bresp   = m_eng_bresp;
        end
    end

    always @(posedge clk) begin
        if (rst) begin
            state         <= S_IDLE;
            tgt           <= T_ERR;
            addr          <= 32'd0;
            left          <= 8'd0;
            wresp         <= RESP_OKAY;
            eng_ar_done   <= 1'b0;
            eng_aw_done   <= 1'b0;
            eng_w_done    <= 1'b0;
            l_arready     <= 1'b0;
            l_awready     <= 1'b0;
            l_wready      <= 1'b0;
            l_rvalid      <= 1'b0;
            l_rlast       <= 1'b0;
            l_rdata       <= 32'd0;
            l_rresp       <= RESP_OKAY;
            l_bvalid      <= 1'b0;
            l_bresp       <= RESP_OKAY;
            m_csr_awaddr  <= 16'd0;
            m_csr_awvalid <= 1'b0;
            m_csr_wdata   <= 32'd0;
            m_csr_wstrb   <= 4'd0;
            m_csr_wvalid  <= 1'b0;
            m_csr_bready  <= 1'b0;
            m_csr_araddr  <= 16'd0;
            m_csr_arvalid <= 1'b0;
            m_csr_rready  <= 1'b0;
            ram_en        <= 1'b0;
            ram_we        <= 4'd0;
            ram_addr      <= {AW{1'b0}};
            ram_wdata     <= 32'd0;
        end else begin
            l_arready <= 1'b0;
            l_awready <= 1'b0;
            l_wready  <= 1'b0;
            ram_en    <= 1'b0;
            ram_we    <= 4'd0;

            case (state)
                S_IDLE: begin
                    eng_ar_done <= 1'b0;
                    eng_aw_done <= 1'b0;
                    eng_w_done  <= 1'b0;
                    if (s_axi_arvalid) begin
                        tgt <= target(s_axi_araddr);
                        if (target(s_axi_araddr) == T_ENG) begin
                            state <= S_ENG_RD;
                        end else begin
                            // Take the AR now; it stays valid this clock.
                            l_arready <= 1'b1;
                            addr      <= s_axi_araddr;
                            left      <= s_axi_arlen;
                            state     <= S_RD_BEAT;
                        end
                    end else if (s_axi_awvalid) begin
                        tgt <= target(s_axi_awaddr);
                        if (target(s_axi_awaddr) == T_ENG) begin
                            state <= S_ENG_WR;
                        end else begin
                            l_awready <= 1'b1;
                            addr      <= s_axi_awaddr;
                            left      <= s_axi_awlen;
                            wresp     <= RESP_OKAY;
                            state     <= S_WR_BEAT;
                        end
                    end
                end

                // ---------------- engine pass-through ----------------
                S_ENG_RD: begin
                    if (s_axi_arvalid && s_axi_arready)
                        eng_ar_done <= 1'b1;
                    if (s_axi_rvalid && s_axi_rready && s_axi_rlast)
                        state <= S_IDLE;
                end
                S_ENG_WR: begin
                    if (s_axi_awvalid && s_axi_awready)
                        eng_aw_done <= 1'b1;
                    if (s_axi_wvalid && s_axi_wready && s_axi_wlast)
                        eng_w_done <= 1'b1;
                    if (s_axi_bvalid && s_axi_bready)
                        state <= S_IDLE;
                end

                // ---------------- local read ----------------
                S_RD_BEAT: begin
                    case (tgt)
                        T_RAM: begin
                            if (in_mem(addr)) begin
                                ram_en   <= 1'b1;
                                ram_addr <= addr[AW+1:2];
                                state    <= S_RD_RAM;
                            end else begin
                                l_rdata  <= 32'd0;
                                l_rresp  <= RESP_DECERR;
                                l_rvalid <= 1'b1;
                                l_rlast  <= (left == 8'd0);
                                state    <= S_RD_OUT;
                            end
                        end
                        T_CSR: begin
                            m_csr_araddr  <= addr[15:0];
                            m_csr_arvalid <= 1'b1;
                            m_csr_rready  <= 1'b1;
                            state         <= S_RD_CSR;
                        end
                        default: begin
                            l_rdata  <= 32'd0;
                            l_rresp  <= RESP_DECERR;
                            l_rvalid <= 1'b1;
                            l_rlast  <= (left == 8'd0);
                            state    <= S_RD_OUT;
                        end
                    endcase
                end
                S_RD_RAM: begin
                    // ram_en was high last clock: the word is on ram_rdata.
                    if (!ram_en) begin
                        l_rdata  <= ram_rdata;
                        l_rresp  <= RESP_OKAY;
                        l_rvalid <= 1'b1;
                        l_rlast  <= (left == 8'd0);
                        state    <= S_RD_OUT;
                    end
                end
                S_RD_CSR: begin
                    if (m_csr_arvalid && m_csr_arready)
                        m_csr_arvalid <= 1'b0;
                    if (m_csr_rvalid && m_csr_rready) begin
                        m_csr_rready <= 1'b0;
                        l_rdata      <= m_csr_rdata;
                        l_rresp      <= m_csr_rresp;
                        l_rvalid     <= 1'b1;
                        l_rlast      <= (left == 8'd0);
                        state        <= S_RD_OUT;
                    end
                end
                S_RD_OUT: begin
                    if (l_rvalid && s_axi_rready) begin
                        l_rvalid <= 1'b0;
                        l_rlast  <= 1'b0;
                        if (left == 8'd0) begin
                            state <= S_IDLE;
                        end else begin
                            left  <= left - 8'd1;
                            addr  <= addr + 32'd4;
                            state <= S_RD_BEAT;
                        end
                    end
                end

                // ---------------- local write ----------------
                S_WR_BEAT: begin
                    // l_wready is high for one clock, so a beat is taken
                    // only when the state machine can handle it.
                    if (s_axi_wvalid && l_wready) begin
                        if (tgt == T_RAM && in_mem(addr)) begin
                            ram_en    <= 1'b1;
                            ram_we    <= s_axi_wstrb;
                            ram_addr  <= addr[AW+1:2];
                            ram_wdata <= s_axi_wdata;
                        end else if (tgt == T_CSR) begin
                            m_csr_awaddr  <= addr[15:0];
                            m_csr_awvalid <= 1'b1;
                            m_csr_wdata   <= s_axi_wdata;
                            m_csr_wstrb   <= s_axi_wstrb;
                            m_csr_wvalid  <= 1'b1;
                            m_csr_bready  <= 1'b1;
                        end else begin
                            wresp <= RESP_DECERR;
                        end
                        if (tgt == T_CSR) begin
                            state <= S_WR_CSR;
                        end else if (left == 8'd0) begin
                            l_bvalid <= 1'b1;
                            l_bresp  <= (tgt == T_RAM && in_mem(addr)) ? wresp : RESP_DECERR;
                            state    <= S_WR_RESP;
                        end else begin
                            left <= left - 8'd1;
                            addr <= addr + 32'd4;
                        end
                    end else begin
                        l_wready <= 1'b1;
                    end
                end
                S_WR_CSR: begin
                    if (m_csr_awvalid && m_csr_awready) m_csr_awvalid <= 1'b0;
                    if (m_csr_wvalid && m_csr_wready)   m_csr_wvalid  <= 1'b0;
                    if (m_csr_bvalid && m_csr_bready) begin
                        m_csr_bready <= 1'b0;
                        if (m_csr_bresp != RESP_OKAY)
                            wresp <= m_csr_bresp;
                        if (left == 8'd0) begin
                            l_bvalid <= 1'b1;
                            l_bresp  <= (m_csr_bresp != RESP_OKAY) ? m_csr_bresp : wresp;
                            state    <= S_WR_RESP;
                        end else begin
                            left  <= left - 8'd1;
                            addr  <= addr + 32'd4;
                            state <= S_WR_BEAT;
                        end
                    end
                end
                S_WR_RESP: begin
                    if (l_bvalid && s_axi_bready) begin
                        l_bvalid <= 1'b0;
                        state    <= S_IDLE;
                    end
                end

                default: state <= S_IDLE;
            endcase
        end
    end

endmodule
