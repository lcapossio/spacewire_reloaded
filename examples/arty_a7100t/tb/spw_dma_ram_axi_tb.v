/*
 * SPDX-License-Identifier: LGPL-2.1-or-later
 * Copyright (C) 2026 Leonardo Capossio - bard0 design
 * Author: Leonardo Capossio - bard0 design - hello@bard0.com
 *
 * Simulation top for spw_dma_ram_axi_cocotb.py: the DMA buffer RAM's AXI4
 * slave (spw_dma_ram_axi) on port B of the RAM it serves (spw_dma_ram),
 * port A unused.
 */

`timescale 1ns/1ps

module spw_dma_ram_axi_tb #(
    parameter integer AW   = 6,
    parameter [31:0]  BASE = 32'h1000_0000
) (
    input  wire          clk,
    input  wire          rst,
    input  wire [31:0]   s_axi_awaddr,
    input  wire [7:0]    s_axi_awlen,
    input  wire          s_axi_awvalid,
    output wire          s_axi_awready,
    input  wire [31:0]   s_axi_wdata,
    input  wire [3:0]    s_axi_wstrb,
    input  wire          s_axi_wlast,
    input  wire          s_axi_wvalid,
    output wire          s_axi_wready,
    output wire [1:0]    s_axi_bresp,
    output wire          s_axi_bvalid,
    input  wire          s_axi_bready,
    input  wire [31:0]   s_axi_araddr,
    input  wire [7:0]    s_axi_arlen,
    input  wire          s_axi_arvalid,
    output wire          s_axi_arready,
    output wire [31:0]   s_axi_rdata,
    output wire [1:0]    s_axi_rresp,
    output wire          s_axi_rlast,
    output wire          s_axi_rvalid,
    input  wire          s_axi_rready
);

    wire          ram_en;
    wire [3:0]    ram_we;
    wire [AW-1:0] ram_addr;
    wire [31:0]   ram_wdata, ram_rdata;

    spw_dma_ram_axi #(.AW(AW), .BASE(BASE)) u_axi (
        .clk(clk), .rst(rst),
        .s_axi_awaddr(s_axi_awaddr), .s_axi_awlen(s_axi_awlen),
        .s_axi_awvalid(s_axi_awvalid), .s_axi_awready(s_axi_awready),
        .s_axi_wdata(s_axi_wdata), .s_axi_wstrb(s_axi_wstrb), .s_axi_wlast(s_axi_wlast),
        .s_axi_wvalid(s_axi_wvalid), .s_axi_wready(s_axi_wready),
        .s_axi_bresp(s_axi_bresp), .s_axi_bvalid(s_axi_bvalid), .s_axi_bready(s_axi_bready),
        .s_axi_araddr(s_axi_araddr), .s_axi_arlen(s_axi_arlen),
        .s_axi_arvalid(s_axi_arvalid), .s_axi_arready(s_axi_arready),
        .s_axi_rdata(s_axi_rdata), .s_axi_rresp(s_axi_rresp), .s_axi_rlast(s_axi_rlast),
        .s_axi_rvalid(s_axi_rvalid), .s_axi_rready(s_axi_rready),
        .ram_en(ram_en), .ram_we(ram_we), .ram_addr(ram_addr),
        .ram_wdata(ram_wdata), .ram_rdata(ram_rdata)
    );

    spw_dma_ram #(.AW(AW)) u_ram (
        .clk(clk),
        .a_en(1'b0), .a_we(4'd0), .a_addr({AW{1'b0}}), .a_wdata(32'd0), .a_rdata(),
        .b_en(ram_en), .b_we(ram_we), .b_addr(ram_addr), .b_wdata(ram_wdata),
        .b_rdata(ram_rdata)
    );

endmodule
