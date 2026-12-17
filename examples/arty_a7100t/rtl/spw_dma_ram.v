/*
 * SPDX-License-Identifier: LGPL-2.1-or-later
 * Copyright (C) 2026 Leonardo Capossio - bard0 design
 * Author: Leonardo Capossio - bard0 design - hello@bard0.com
 *
 * DMA buffer RAM for the example designs: a 32-bit true dual-port RAM with
 * byte enables on both ports, one clock. Port A serves the host (through
 * spw_dma_bus), port B the axidmaZero memory master (through
 * spw_dma_ram_axi).
 *
 * Vendor-neutral: each byte lane is a plain inferred 8-bit true dual-port
 * RAM (spw_tdpram_lane) that Vivado, Quartus and Synplify map to block RAM.
 * A read on a port returns the word at its address one clock later. A
 * write leaves that port's read data unchanged (no-change mode: neither
 * user reads data on a write cycle, and Agilex M20K true dual-port blocks
 * do not support the write-first mode, so Quartus would build the RAM from
 * logic). A read on one port of a byte the other port writes in the same
 * clock is undefined (the example never does that: the host only touches a
 * buffer while the DMA does not own it), which the Quartus `ramstyle`
 * attribute states; other tools ignore it.
 */

`timescale 1ns/1ps

module spw_dma_ram #(
    parameter integer AW = 11   // word address bits (2^AW 32-bit words)
) (
    input  wire          clk,
    input  wire          a_en,
    input  wire [3:0]    a_we,
    input  wire [AW-1:0] a_addr,
    input  wire [31:0]   a_wdata,
    output wire [31:0]   a_rdata,
    input  wire          b_en,
    input  wire [3:0]    b_we,
    input  wire [AW-1:0] b_addr,
    input  wire [31:0]   b_wdata,
    output wire [31:0]   b_rdata
);

    genvar i;
    generate
        for (i = 0; i < 4; i = i + 1) begin : g_lane
            spw_tdpram_lane #(.AW(AW)) u_lane (
                .clk(clk),
                .a_en(a_en), .a_we(a_we[i]), .a_addr(a_addr),
                .a_wdata(a_wdata[8*i +: 8]), .a_rdata(a_rdata[8*i +: 8]),
                .b_en(b_en), .b_we(b_we[i]), .b_addr(b_addr),
                .b_wdata(b_wdata[8*i +: 8]), .b_rdata(b_rdata[8*i +: 8])
            );
        end
    endgenerate

endmodule

// One 8-bit byte lane: inferred true dual-port RAM, no-change per port.
module spw_tdpram_lane #(
    parameter integer AW = 11
) (
    input  wire          clk,
    input  wire          a_en,
    input  wire          a_we,
    input  wire [AW-1:0] a_addr,
    input  wire [7:0]    a_wdata,
    output reg  [7:0]    a_rdata,
    input  wire          b_en,
    input  wire          b_we,
    input  wire [AW-1:0] b_addr,
    input  wire [7:0]    b_wdata,
    output reg  [7:0]    b_rdata
);

    (* ramstyle = "no_rw_check" *)
    reg [7:0] mem [0:(1 << AW)-1];

    always @(posedge clk) begin
        if (a_en) begin
            if (a_we) begin
                mem[a_addr] <= a_wdata;
            end else begin
                a_rdata     <= mem[a_addr];
            end
        end
    end

    always @(posedge clk) begin
        if (b_en) begin
            if (b_we) begin
                mem[b_addr] <= b_wdata;
            end else begin
                b_rdata     <= mem[b_addr];
            end
        end
    end

endmodule
