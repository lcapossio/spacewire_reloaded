/*
 * SPDX-License-Identifier: LGPL-2.1-or-later
 * Copyright (C) 2026 Leonardo Capossio - bard0 design
 * Author: Leonardo Capossio - bard0 design - hello@bard0.com
 *
 * SpaceWire loopback example engine for the Arty A7-100T fpgacapZero design.
 *
 * One module that:
 *  - presents an AXI4 (no-ID, single + INCR burst) slave to the fpgacapZero
 *    EJTAG-AXI bridge, exposing a small example register file (host interface);
 *  - is the sole AXI4-Lite master of spw_axi_top, performing link bring-up
 *    (CONTROL/TXDIVCNT writes), reading back the SpaceWire CORE_ID, and polling
 *    STATUS so link state is visible to the host, LEDs and EIO;
 *  - owns the SpaceWire N-Char AXI-Stream TX/RX ports and drives them either
 *    from a fabric self-check pattern generator/checker (selftest mode, the
 *    reset default so the board self-tests with no host) or from the host
 *    data path (data-mover mode): register accesses (TXDATA/RXDATA) when
 *    HOST_DMA = 0, or an axidmaZero DMA's streams (the dma_tx_* / dma_rx_*
 *    ports, see spw_loopback_dma.v) when HOST_DMA = 1.
 *
 * The host register map (AXI4 slave, byte offsets, 32-bit little-endian):
 *   0x00 EXAMPLE_ID  RO  ASCII "SPWL"
 *   0x04 EXAMPLE_VER RO  example design version; [7:0] is an ASCII HDL
 *                        fingerprint ('V' Verilog, 'H' VHDL)
 *   0x08 SCRATCH     RW  free R/W word for a host sanity check
 *   0x0C CTRL        RW  [0] selftest_en (reset 1)
 *                        [1] selftest_start (write-1 pulse, restart self-check)
 *                        [2] soft_reset    (write-1 pulse, restart bring-up)
 *                        [3] selftest_loop (continuous free-running self-check)
 *   0x10 STATUS      RO  [0] link_running   [1] selftest_busy
 *                        [2] selftest_done  [3] selftest_pass
 *                        [4] tx_ready       [5] rx_valid
 *                        [6] bringup_done   [7] axil_err
 *                        [11:8] spw error flags
 *   0x14 SPW_COREID  RO  CORE_ID read back from spw_axi_top over AXI-Lite
 *   0x18 SPW_STATUS  RO  last raw spw_axi_top STATUS word polled
 *   0x1C TXDATA      WO  data-mover push: [7:0]=data [8]=tlast [9]=tuser(EEP)
 *                        (ignored when HOST_DMA = 1)
 *   0x20 RXDATA      RO  data-mover pop:  [7:0]=data [8]=tlast [9]=tuser
 *                        [31]=valid (1 if a beat was returned, else FIFO empty)
 *                        (reads 0 when HOST_DMA = 1)
 *   0x24 TXCOUNT     RO  N-Chars transmitted (self-check or data-mover)
 *   0x28 RXCOUNT     RO  N-Chars received
 *   0x2C ERRCOUNT    RO  self-check PRBS/framing mismatches
 *   0x30 PKTCOUNT    RO  self-check packets received (EOP count)
 *   0x34 ERRINJ      RW  transmit-side error injection (the top applies these to
 *                        the outgoing D/S before the pins, so it works on both
 *                        internal and external loopback):
 *                        [0] freeze (hold D/S static -> disconnect/errdisc)
 *                        [1] invert (invert outgoing D -> parity/char error)
 *   0x38 TIMECODE    RW  SpaceWire TimeCode loopback:
 *                        write [7:0]=time-code (ctrl[7:6]+time[5:0]) -> the engine
 *                          clears the received-timecode valid then sends this
 *                          time-code over the link;
 *                        read  [5:0]=last received time [7:6]=ctrl [31]=valid
 *                          (mirrors spw_axi_top TIMECODE_RX, refreshed every poll)
 *   0x3C SPW_VERSION RO  VERSION read back from spw_axi_top over AXI-Lite
 *                        ([31:16] major, [15:8] minor, [7:0] patch)
 *   0x40 EXAMPLE_CAPS RO [0] host data path is the DMA (HOST_DMA = 1); 0: the
 *                        TXDATA/RXDATA registers
 *
 * spw error bits are visible in STATUS[11:8] and SPW_STATUS[11:8] (sticky). A
 * CTRL[2] soft_reset re-runs bring-up, which first W1C-clears the sticky errors
 * and restarts the link, so after removing an injected error the link recovers.
 * The restart waits for the next idle point between STATUS polls, so it never
 * abandons an AXI-Lite transaction in flight.
 *
 * STATUS[7] (axil_err) is sticky: spw_axi_top answered one of the engine's
 * AXI-Lite transfers with an error response (RRESP or BRESP not OKAY). The
 * engine keeps its last good copy of the register a failed read targeted. A
 * failure before bring-up completes holds bringup_done at 0, so the self-check
 * never starts; one after it only sets the flag. A soft_reset clears the flag
 * and re-runs bring-up.
 *
 * The fabric self-check sends SELFTEST_PKTS back-to-back packets, each
 * SELFTEST_LEN PRBS bytes (shared 8-bit LFSR, seed 0xFF) followed by EOP, with
 * the PRBS sequence continuing across packets so any dropped or duplicated char
 * desyncs the RX checker and is counted in ERRCOUNT. With CTRL[3] (selftest_loop)
 * set the run never ends: packets stream back-to-back at link rate indefinitely
 * and TXCOUNT/RXCOUNT/ERRCOUNT/PKTCOUNT accumulate, for multi-minute soak tests.
 *
 * Every run starts with an RX flush: received characters are discarded until
 * the line has been quiet for FLUSH_IDLE clocks (16 character times at the run
 * rate), and only then does transmission start. Stopping a run (selftest_en=0)
 * mid-stream leaves characters queued in the core FIFOs and on the wire; without
 * the flush the restarted checker would see that stale tail and stay out of
 * PRBS step for the whole run. The checker stays off for the whole flush. A
 * START pulse or a soft reset aborts the current run (soft reset re-runs an
 * unfinished one after bring-up), and the next run flushes again before it
 * checks anything. A link drop during the flush returns to idle, and a fresh
 * run starts once the link is back. A link drop after the flush does not
 * abort the run: it carries on, and the checker judges whatever arrives.
 *
 * HOST_DMA = 1: a CTRL[0] change or a soft reset cuts the streams at once,
 * without waiting for a packet boundary (an RX buffer may never be posted).
 * A packet the cut leaves open is closed with an EEP, so the DMA never sees
 * two packets joined: RX, the head already in the engine RX FIFO is
 * delivered with an EEP (the RX stream drains to the DMA in both modes);
 * TX, the rest of a DMA TX packet is taken from the stream and dropped
 * through its TLAST (the transfer completes), and a packet left open in the
 * core is closed with an EEP before the next owner transmits. The first
 * clock of a new owner moves nothing for it. Back in data-mover mode, the
 * rest of a packet the self-check was receiving is dropped through its end.
 * A soft reset discards the beat in the TX holding register; a beat already
 * offered to the core stays offered, the released core takes it and
 * bring-up resets the core once more (M_STALE), so it is never sent. While
 * the core reset is in progress the chars the core offers are dropped,
 * including the beat its RX bridge keeps across the reset. Characters still
 * on the wire reach the new owner: the self-check flushes them, the DMA can
 * get a whole self-test packet that was already in flight.
 */

`timescale 1ns/1ps

module spw_loopback_axi #(
    parameter [31:0] EXAMPLE_ID  = 32'h5350574C, // "SPWL"
    parameter [31:0] EXAMPLE_VER = 32'h00010156, // low byte 'V' = Verilog
    parameter [7:0]  LINK_TXDIVCNT = 8'd9,       // ~ sysfreq/(divcnt+1) run rate
    parameter [7:0]  SELFTEST_LEN  = 8'd16,      // PRBS data bytes per packet
    parameter [7:0]  SELFTEST_PKTS = 8'd4,       // back-to-back packets per run
    parameter integer HOST_DMA     = 0           // 1: data-mover mode uses dma_tx/dma_rx
) (
    input  wire        clk,
    input  wire        rst,

    // ---- AXI4 slave (from fpgacapZero EJTAG-AXI bridge) ----
    input  wire [31:0] s_axi_awaddr,
    input  wire [7:0]  s_axi_awlen,
    input  wire [2:0]  s_axi_awsize,
    input  wire [1:0]  s_axi_awburst,
    input  wire        s_axi_awvalid,
    output reg         s_axi_awready,
    input  wire [31:0] s_axi_wdata,
    input  wire [3:0]  s_axi_wstrb,
    input  wire        s_axi_wlast,
    input  wire        s_axi_wvalid,
    output reg         s_axi_wready,
    output reg  [1:0]  s_axi_bresp,
    output reg         s_axi_bvalid,
    input  wire        s_axi_bready,
    input  wire [31:0] s_axi_araddr,
    input  wire [7:0]  s_axi_arlen,
    input  wire [2:0]  s_axi_arsize,
    input  wire [1:0]  s_axi_arburst,
    input  wire        s_axi_arvalid,
    output reg         s_axi_arready,
    output reg  [31:0] s_axi_rdata,
    output reg  [1:0]  s_axi_rresp,
    output reg         s_axi_rlast,
    output reg         s_axi_rvalid,
    input  wire        s_axi_rready,

    // ---- AXI4-Lite master (to spw_axi_top CSRs) ----
    output reg  [7:0]  m_axil_awaddr,
    output reg         m_axil_awvalid,
    input  wire        m_axil_awready,
    output reg  [31:0] m_axil_wdata,
    output wire [3:0]  m_axil_wstrb,
    output reg         m_axil_wvalid,
    input  wire        m_axil_wready,
    input  wire [1:0]  m_axil_bresp,
    input  wire        m_axil_bvalid,
    output reg         m_axil_bready,
    output reg  [7:0]  m_axil_araddr,
    output reg         m_axil_arvalid,
    input  wire        m_axil_arready,
    input  wire [31:0] m_axil_rdata,
    input  wire [1:0]  m_axil_rresp,
    input  wire        m_axil_rvalid,
    output reg         m_axil_rready,

    // ---- AXI-Stream master: SpaceWire N-Char TX (to spw_axi_top s_axis) ----
    output reg  [7:0]  m_axis_tdata,
    output reg         m_axis_tvalid,
    input  wire        m_axis_tready,
    output reg         m_axis_tlast,
    output reg  [0:0]  m_axis_tuser,

    // ---- AXI-Stream slave: SpaceWire N-Char RX (from spw_axi_top m_axis) ----
    input  wire [7:0]  s_axis_tdata,
    input  wire        s_axis_tvalid,
    output reg         s_axis_tready,
    input  wire        s_axis_tlast,
    input  wire [0:0]  s_axis_tuser,

    // ---- Host data path streams (used when HOST_DMA = 1, else ignored) ----
    // dma_tx: N-Chars to send (from the DMA's TX stream); the TLAST beat is
    // the end marker, its data byte dropped, TUSER selecting EEP.
    input  wire [7:0]  dma_tx_tdata,
    input  wire        dma_tx_tvalid,
    output wire        dma_tx_tready,
    input  wire        dma_tx_tlast,
    input  wire        dma_tx_tuser,
    // dma_rx: received N-Chars (to the DMA's RX stream); the end marker is a
    // final beat of its own (0x00 EOP, 0x01 EEP with TUSER).
    output wire [7:0]  dma_rx_tdata,
    output wire        dma_rx_tvalid,
    input  wire        dma_rx_tready,
    output wire        dma_rx_tlast,
    output wire        dma_rx_tuser,

    // ---- Status sideband (EIO / LED / ELA) ----
    output wire        link_running,
    output wire        selftest_pass,
    output wire        selftest_done,
    output wire        bringup_done,

    // ---- Internal-loopback error injection (to the top's loopback mux) ----
    output wire        inj_freeze,   // hold outgoing D/S static -> disconnect
    output wire        inj_invert    // invert outgoing D -> parity/char error
);

    // spw_axi_lite_regs register byte offsets (see rtl/.../spw_axi_lite_regs).
    localparam [7:0] SPW_REG_CORE_ID     = 8'h00;
    localparam [7:0] SPW_REG_VERSION     = 8'h04;
    localparam [7:0] SPW_REG_CONTROL     = 8'h08;
    localparam [7:0] SPW_REG_STATUS      = 8'h0C;
    localparam [7:0] SPW_REG_TXDIVCNT    = 8'h10;
    localparam [7:0] SPW_REG_TIMECODE_TX = 8'h14;  // [31] tick, [7:0] time-code
    localparam [7:0] SPW_REG_TIMECODE_RX = 8'h18;  // [31] valid, [7:0] time-code
    localparam [7:0] SPW_REG_ERROR       = 8'h1C;  // W1C sticky link-error bits

    // ---- Example register file ----
    reg [31:0] scratch_r;
    reg        selftest_en_r;
    reg        selftest_loop_r;   // continuous (free-running) self-check
    reg [31:0] spw_coreid_r;
    reg [31:0] spw_version_r;
    reg [31:0] spw_status_r;
    reg [31:0] txcount_r;
    reg [31:0] rxcount_r;
    reg [31:0] errcount_r;
    reg        selftest_busy_r;
    reg        selftest_done_r;
    reg        selftest_pass_r;
    reg        bringup_done_r;
    reg        axil_err_r;      // sticky: a transfer got a non-OKAY response
    reg [1:0]  errinj_r;          // [0]=freeze (disconnect), [1]=invert D (parity)
    reg [31:0] spw_tc_rx_r;       // mirror of spw_axi_top TIMECODE_RX
    reg [7:0]  tc_send_value;     // time-code byte to send (ctrl[7:6]+time[5:0])
    reg        tc_send_push;      // 1-cycle pulse from W FSM: host requested a send
    reg        tc_send_pending;   // owned by master FSM: a send is queued

    reg        selftest_start_pulse;
    reg        soft_reset_pulse;
    reg        soft_reset_pending;  // soft reset waiting for an AXI-Lite idle point
    wire       soft_reset_go;       // the cycle bring-up actually restarts

    assign m_axil_wstrb   = 4'hF;
    assign link_running   = spw_status_r[2];
    assign selftest_pass  = selftest_pass_r;
    assign selftest_done  = selftest_done_r;
    assign bringup_done   = bringup_done_r;
    assign inj_freeze     = errinj_r[0];
    assign inj_invert     = errinj_r[1];

    // ====================================================================
    // RX capture FIFO (data-mover mode): small synchronous FIFO so a slow
    // JTAG host can pop received N-Chars without stalling the SpaceWire core.
    // Stores {tuser, tlast, tdata} = 10 bits.
    // ====================================================================
    localparam RXFIFO_AW = 6;
    reg  [9:0] rxfifo_mem [0:(1<<RXFIFO_AW)-1];
    reg  [RXFIFO_AW:0] rxfifo_wptr;
    reg  [RXFIFO_AW:0] rxfifo_rptr;
    wire rxfifo_empty = (rxfifo_wptr == rxfifo_rptr);
    wire rxfifo_full  = (rxfifo_wptr[RXFIFO_AW-1:0] == rxfifo_rptr[RXFIFO_AW-1:0]) &&
                        (rxfifo_wptr[RXFIFO_AW] != rxfifo_rptr[RXFIFO_AW]);
    // s_axis_tready is registered and the FIFO write is one clock after the
    // handshake, so a ready decided on this clock's level can still see three
    // more beats land (the handshakes of the previous, this and the next
    // clock): stop taking beats with three entries or fewer free.
    wire [RXFIFO_AW:0] rxfifo_level = rxfifo_wptr - rxfifo_rptr;
    wire rxfifo_afull = (rxfifo_level >= (1 << RXFIFO_AW) - 2);
    reg  rxfifo_push;
    reg  rxfifo_pop;
    reg  [9:0] rxfifo_wdata;   // beat captured at the RX handshake cycle
    wire [9:0] rxfifo_dout = rxfifo_mem[rxfifo_rptr[RXFIFO_AW-1:0]];

    // ---- Data-mover TX one-beat holding register ----
    // dm_tx_push: one-cycle pulse from the AXI write FSM signalling a new beat
    // in dm_tx_beat. dm_tx_pending is owned solely by the TX-path block so every
    // register has exactly one driver.
    reg [9:0] dm_tx_beat;       // {tuser,tlast,tdata}
    reg       dm_tx_pending;
    reg       dm_tx_push;
    reg [9:0] dm_tx_hold;       // beat waiting for the AXIS register

    // ---- DMA builds: packets cut by a change of stream owner or a reset ----
    // A cut is a CTRL[0] change (self-check <-> data mover) or a soft reset.
    // A packet left open by a cut is closed with an EEP, so no two packets
    // are ever spliced:
    //  - RX FIFO: an EEP beat is queued behind the head already captured.
    //  - Core RX: entering data-mover mode inside a packet, its rest is
    //    dropped through its end; the self-check flushes on its own.
    //  - DMA TX stream: the rest of a cut packet is taken and dropped
    //    through its TLAST.
    //  - Core TX: a packet left open is closed with an EEP before the next
    //    owner transmits.
    // The first clock of a new owner (cut_own) moves nothing for it: the
    // stream registers still hold the old owner's decisions. A soft reset
    // re-runs bring-up; from the reset clock until its core reset is over
    // (cut_rst, crst_hold) nothing new is offered to the core by either
    // owner, and the data mover drops what the core offers (the core RX
    // bridge keeps a beat across the core reset). A TX beat stalled on the
    // core when the reset came stays offered (AXIS): the released core
    // takes it, and bring-up resets the core once more (M_STALE), whoever
    // owns the stream by then, before the link can carry it. Register builds (HOST_DMA = 0)
    // keep all of this at 0.
    localparam DMA_CUTS = (HOST_DMA != 0);
    reg  selftest_en_d;     // selftest_en_r one clock earlier
    reg  rx_open;           // RX FIFO: last beat written was not a TLAST
    reg  rx_cut;            // RX FIFO: an EEP may be owed to the open packet
    reg  rx_accept;         // the RX READY now up was raised to capture
    reg  rx_mid;            // core RX: last beat taken was not a TLAST
    reg  rx_skip;           // core RX: drop beats through the next TLAST
    reg  tx_open;           // core TX: last beat accepted was not a TLAST
    reg  tx_close;          // core TX: close tx_open with an EEP first
    reg  m_is_close;        // the beat on m_axis is such a closing EEP
    reg  tx_stale;          // a TX beat was stalled on the core at the soft reset
    reg  crst_again;        // bring-up re-runs the core reset for that beat
    reg  dma_tx_mid;        // DMA TX stream: inside a packet
    reg  dma_tx_drop;       // DMA TX stream: drop beats through TLAST
    wire cut_own = DMA_CUTS && (selftest_en_r != selftest_en_d); // first clock of a new owner
    wire cut_rst;           // soft reset restarts bring-up (DMA builds)
    wire crst_hold;         // bring-up's core reset in progress (DMA builds)
    wire tx_hold = crst_hold || cut_rst;
    wire tx_close_eep = tx_close && tx_open && !m_axis_tvalid && !tx_hold;
    wire s_take = s_axis_tvalid && s_axis_tready;
    wire rx_mid_nx  = s_take ? !s_axis_tlast : rx_mid;
    // rx_skip from the next clock: cleared by the core reset, set on entering
    // data-mover mode inside a packet, else cleared by the packet's end.
    wire rx_skip_nx = crst_hold ? 1'b0 :
                      (cut_own && !selftest_en_r) ? rx_mid_nx :
                      (rx_skip && !(s_take && s_axis_tlast));
    wire rx_drop_nx = crst_hold || rx_skip_nx; // core RX beats taken and dropped


    // Host data path: the TXDATA/RXDATA registers, or the DMA streams. The
    // DMA streams move only in data-mover mode (selftest_en = 0); they use
    // the same one-beat TX holding register and RX FIFO as the registers.
    // The RX FIFO drains to the DMA in either mode (it holds only data-mover
    // traffic and the EEPs that close cut packets), so TVALID is never
    // withdrawn before its handshake.
    wire       dma_mode     = (HOST_DMA != 0) && !selftest_en_r;
    assign dma_tx_tready    = (HOST_DMA != 0) &&
                              (dma_tx_drop || (dma_mode && !dm_tx_pending && !tx_close &&
                                               !tx_hold && !cut_own));
    wire       dma_tx_take  = dma_tx_tvalid && dma_tx_tready;
    wire       dma_tx_mid_nx = dma_tx_take ? !dma_tx_tlast : dma_tx_mid;
    wire       host_tx_push = (HOST_DMA != 0) ? (dma_tx_take && !dma_tx_drop) : dm_tx_push;
    wire [9:0] host_tx_beat = (HOST_DMA != 0) ? {dma_tx_tuser, dma_tx_tlast, dma_tx_tdata}
                                              : dm_tx_beat;
    assign dma_rx_tvalid    = (HOST_DMA != 0) && !rxfifo_empty;
    assign dma_rx_tdata     = rxfifo_dout[7:0];
    assign dma_rx_tlast     = rxfifo_dout[8];
    assign dma_rx_tuser     = rxfifo_dout[9];
    wire       rxfifo_take  = (HOST_DMA != 0) ? (dma_rx_tvalid && dma_rx_tready) : rxfifo_pop;

    // ====================================================================
    // AXI-Lite master bring-up + status poll FSM.
    // Sequence: clear sticky errors (W1C REG_ERROR), write CONTROL
    // (autostart|linkstart), write TXDIVCNT, read CORE_ID and VERSION, then
    // loop reading
    // STATUS forever. soft_reset re-runs from the error clear, so the link
    // recovers and the sticky error bits are cleared.
    // A non-OKAY RRESP/BRESP sets axil_err_r; the transfer still completes and
    // the sequence carries on, but a failed read is not captured and bring-up
    // is not declared done while axil_err_r is set.
    // ====================================================================
    localparam [4:0]
        M_RST       = 5'd0,
        M_CRST_AW   = 5'd1,     // pulse spw core reset (flush RX FIFO/bridges)
        M_CRST_B    = 5'd2,
        M_CTRL_AW   = 5'd3,
        M_CTRL_B    = 5'd4,
        M_DIV_AW    = 5'd5,
        M_DIV_B     = 5'd6,
        M_ID_AR     = 5'd7,
        M_ID_R      = 5'd8,
        M_STAT_AR   = 5'd9,
        M_STAT_R    = 5'd10,
        M_CLR_AW    = 5'd11,
        M_CLR_B     = 5'd12,
        M_TC_CLR_AW = 5'd13,    // W1C the spw received-timecode valid bit
        M_TC_CLR_B  = 5'd14,
        M_TC_TX_AW  = 5'd15,    // write spw TIMECODE_TX (send the time-code)
        M_TC_TX_B   = 5'd16,
        M_TCRX_R    = 5'd17,    // read spw TIMECODE_RX, mirror into spw_tc_rx_r
        M_VER_R     = 5'd18,    // read spw VERSION into spw_version_r
        M_STALE     = 5'd19;    // DMA builds: core takes a stale TX beat, reset again
    reg [4:0] mstate;
    wire rd_ok = (m_axil_rresp == 2'b00);
    wire wr_ok = (m_axil_bresp == 2'b00);
    assign soft_reset_go = (soft_reset_pulse || soft_reset_pending) &&
                           (mstate == M_STAT_AR);
    assign cut_rst   = DMA_CUTS && soft_reset_go;
    // From the restart until the write that takes the core out of reset is
    // acknowledged: a beat the core takes then is flushed or lost.
    assign crst_hold = DMA_CUTS && (mstate == M_RST || mstate == M_CRST_AW ||
                                    mstate == M_CRST_B || mstate == M_CTRL_AW ||
                                    mstate == M_CTRL_B || mstate == M_STALE);
    reg       errclr_pending;   // clear sticky spw errors once after link is up

    always @(posedge clk) begin
        if (rst) begin
            mstate         <= M_RST;
            m_axil_awaddr  <= 8'd0;
            m_axil_awvalid <= 1'b0;
            m_axil_wdata   <= 32'd0;
            m_axil_wvalid  <= 1'b0;
            m_axil_bready  <= 1'b0;
            m_axil_araddr  <= 8'd0;
            m_axil_arvalid <= 1'b0;
            m_axil_rready  <= 1'b0;
            spw_coreid_r   <= 32'd0;
            spw_version_r  <= 32'd0;
            spw_status_r   <= 32'd0;
            bringup_done_r <= 1'b0;
            axil_err_r     <= 1'b0;
            errclr_pending <= 1'b0;
            spw_tc_rx_r    <= 32'd0;
            tc_send_pending<= 1'b0;
            soft_reset_pending <= 1'b0;
            tx_stale       <= 1'b0;
            crst_again     <= 1'b0;
        end else begin
            case (mstate)
                M_RST: begin
                    errclr_pending <= 1'b1;  // clear sticky errors once link is up
                    if (!crst_again)         // each bring-up starts fault-free
                        axil_err_r <= 1'b0;  // (not its automatic M_STALE retry)
                    // assert spw core reset first: flushes the core RX FIFO and
                    // AXIS bridges so a recovery after a mid-stream error starts
                    // from a clean datapath (no stale buffered N-Chars).
                    m_axil_awaddr  <= SPW_REG_CONTROL;
                    m_axil_wdata   <= 32'h0000_0001; // core_rst=1
                    m_axil_awvalid <= 1'b1;
                    m_axil_wvalid  <= 1'b1;
                    mstate         <= M_CRST_AW;
                end
                M_CRST_AW: begin
                    if (m_axil_awready) m_axil_awvalid <= 1'b0;
                    if (m_axil_wready)  m_axil_wvalid  <= 1'b0;
                    if (!m_axil_awvalid && !m_axil_wvalid) begin
                        m_axil_bready <= 1'b1;
                        mstate        <= M_CRST_B;
                    end
                end
                M_CRST_B: begin
                    if (m_axil_bvalid) begin
                        m_axil_bready  <= 1'b0;
                        m_axil_awaddr  <= SPW_REG_CONTROL;
                        m_axil_wdata   <= 32'h0000_0006; // core_rst=0, autostart|linkstart
                        m_axil_awvalid <= 1'b1;
                        m_axil_wvalid  <= 1'b1;
                        mstate         <= M_CTRL_AW;
                    end
                end
                M_CLR_AW: begin
                    if (m_axil_awready) m_axil_awvalid <= 1'b0;
                    if (m_axil_wready)  m_axil_wvalid  <= 1'b0;
                    if (!m_axil_awvalid && !m_axil_wvalid) begin
                        m_axil_bready <= 1'b1;
                        mstate        <= M_CLR_B;
                    end
                end
                M_CLR_B: begin
                    if (m_axil_bvalid) begin
                        m_axil_bready <= 1'b0;
                        mstate        <= M_STAT_AR;  // resume polling
                    end
                end
                M_CTRL_AW: begin
                    if (m_axil_awready) m_axil_awvalid <= 1'b0;
                    if (m_axil_wready)  m_axil_wvalid  <= 1'b0;
                    if (!m_axil_awvalid && !m_axil_wvalid) begin
                        m_axil_bready <= 1'b1;
                        mstate        <= M_CTRL_B;
                    end
                end
                M_CTRL_B: begin
                    // DMA builds: a TX beat stalled on the core when the soft
                    // reset came stays offered (nothing new reaches m_axis
                    // until the core reset is over), and the core takes it as
                    // soon as the write releasing it lands: reset the core
                    // again (M_STALE), whoever owns the stream now (the owner
                    // can change before the link restarts).
                    if (m_axil_bvalid && tx_stale) begin
                        m_axil_bready  <= 1'b0;
                        tx_stale       <= 1'b0;
                        crst_again     <= 1'b1;
                        mstate         <= M_STALE;
                    end else if (m_axil_bvalid) begin
                        m_axil_bready  <= 1'b0;
                        crst_again     <= 1'b0;
                        m_axil_awaddr  <= SPW_REG_TXDIVCNT;
                        m_axil_wdata   <= {24'd0, LINK_TXDIVCNT};
                        m_axil_awvalid <= 1'b1;
                        m_axil_wvalid  <= 1'b1;
                        mstate         <= M_DIV_AW;
                    end
                end
                M_STALE: begin
                    // The core is out of reset and has taken (or takes now)
                    // the TX beat that was stalled at the soft reset; the
                    // link needs tens of microseconds to start, so it is
                    // still unsent when the core is reset once more.
                    if (!m_axis_tvalid)
                        mstate <= M_RST;
                end
                M_DIV_AW: begin
                    if (m_axil_awready) m_axil_awvalid <= 1'b0;
                    if (m_axil_wready)  m_axil_wvalid  <= 1'b0;
                    if (!m_axil_awvalid && !m_axil_wvalid) begin
                        m_axil_bready <= 1'b1;
                        mstate        <= M_DIV_B;
                    end
                end
                M_DIV_B: begin
                    if (m_axil_bvalid) begin
                        m_axil_bready  <= 1'b0;
                        m_axil_araddr  <= SPW_REG_CORE_ID;
                        m_axil_arvalid <= 1'b1;
                        m_axil_rready  <= 1'b1;
                        mstate         <= M_ID_AR;
                    end
                end
                M_ID_AR: begin
                    // advance only on the address handshake, so a late ARREADY
                    // cannot leave ARVALID high and issue the read twice
                    if (m_axil_arready) begin
                        m_axil_arvalid <= 1'b0;
                        mstate         <= M_ID_R;
                    end
                end
                M_ID_R: begin
                    if (m_axil_rvalid) begin
                        if (rd_ok) spw_coreid_r <= m_axil_rdata;
                        m_axil_araddr  <= SPW_REG_VERSION;
                        m_axil_arvalid <= 1'b1;
                        mstate         <= M_VER_R;  // rready stays high
                    end
                end
                M_VER_R: begin
                    if (m_axil_arready) m_axil_arvalid <= 1'b0;
                    if (m_axil_rvalid) begin
                        if (rd_ok) spw_version_r <= m_axil_rdata;
                        m_axil_rready <= 1'b0;
                        mstate        <= M_STAT_AR;
                    end
                end
                M_STAT_AR: begin
                    m_axil_araddr  <= SPW_REG_STATUS;
                    m_axil_arvalid <= 1'b1;
                    m_axil_rready  <= 1'b1;
                    mstate <= M_STAT_R;
                end
                M_STAT_R: begin
                    if (m_axil_arready) m_axil_arvalid <= 1'b0;
                    if (m_axil_rvalid) begin
                        m_axil_rready  <= 1'b0;
                        if (rd_ok) begin
                            spw_status_r <= m_axil_rdata;
                            // done only if no transfer of this bring-up failed
                            if (!axil_err_r) bringup_done_r <= 1'b1;
                        end
                        if (rd_ok && m_axil_rdata[2] && errclr_pending) begin
                            // link up after (re)bring-up: W1C-clear sticky errors once
                            errclr_pending <= 1'b0;
                            m_axil_awaddr  <= SPW_REG_ERROR;
                            m_axil_wdata   <= 32'h0000_000F;
                            m_axil_awvalid <= 1'b1;
                            m_axil_wvalid  <= 1'b1;
                            mstate         <= M_CLR_AW;
                        end else if (tc_send_pending) begin
                            // host requested a time-code send: first W1C the
                            // received-timecode valid so a stale one can't pass.
                            tc_send_pending <= 1'b0;
                            m_axil_awaddr   <= SPW_REG_TIMECODE_RX;
                            m_axil_wdata    <= 32'h8000_0000;
                            m_axil_awvalid  <= 1'b1;
                            m_axil_wvalid   <= 1'b1;
                            mstate          <= M_TC_CLR_AW;
                        end else begin
                            // mirror the received time-code every poll cycle
                            m_axil_araddr  <= SPW_REG_TIMECODE_RX;
                            m_axil_arvalid <= 1'b1;
                            m_axil_rready  <= 1'b1;
                            mstate         <= M_TCRX_R;
                        end
                    end
                end
                M_TC_CLR_AW: begin
                    if (m_axil_awready) m_axil_awvalid <= 1'b0;
                    if (m_axil_wready)  m_axil_wvalid  <= 1'b0;
                    if (!m_axil_awvalid && !m_axil_wvalid) begin
                        m_axil_bready <= 1'b1;
                        mstate        <= M_TC_CLR_B;
                    end
                end
                M_TC_CLR_B: begin
                    if (m_axil_bvalid) begin
                        m_axil_bready  <= 1'b0;
                        // now send the requested time-code (tick + ctrl/time)
                        m_axil_awaddr  <= SPW_REG_TIMECODE_TX;
                        m_axil_wdata   <= {1'b1, 23'd0, tc_send_value};
                        m_axil_awvalid <= 1'b1;
                        m_axil_wvalid  <= 1'b1;
                        mstate         <= M_TC_TX_AW;
                    end
                end
                M_TC_TX_AW: begin
                    if (m_axil_awready) m_axil_awvalid <= 1'b0;
                    if (m_axil_wready)  m_axil_wvalid  <= 1'b0;
                    if (!m_axil_awvalid && !m_axil_wvalid) begin
                        m_axil_bready <= 1'b1;
                        mstate        <= M_TC_TX_B;
                    end
                end
                M_TC_TX_B: begin
                    if (m_axil_bvalid) begin
                        m_axil_bready <= 1'b0;
                        mstate        <= M_STAT_AR;
                    end
                end
                M_TCRX_R: begin
                    if (m_axil_arready) m_axil_arvalid <= 1'b0;
                    if (m_axil_rvalid) begin
                        if (rd_ok) spw_tc_rx_r <= m_axil_rdata;
                        m_axil_rready <= 1'b0;
                        mstate        <= M_STAT_AR;
                    end
                end
                default: mstate <= M_RST;
            endcase
            // Any error response marks the bus faulty (sticky until M_RST).
            if ((m_axil_rvalid && m_axil_rready && !rd_ok) ||
                (m_axil_bvalid && m_axil_bready && !wr_ok))
                axil_err_r <= 1'b1;
            // Latch a host time-code send request (pulse from the W FSM). After
            // the case so a request arriving as one is consumed isn't lost.
            if (tc_send_push) tc_send_pending <= 1'b1;
            // soft_reset waits for M_STAT_AR, where no AXI-Lite transaction is
            // outstanding, so it never abandons an accepted address or an
            // unconsumed response. It must override the case's assignments
            // (M_STAT_AR launches the STATUS read), so it comes after the case
            // (last non-blocking write wins).
            if (soft_reset_go) begin
                soft_reset_pending <= 1'b0;
                tx_stale           <= DMA_CUTS && m_axis_tvalid && !m_axis_tready;
                mstate             <= M_RST;
                bringup_done_r     <= 1'b0;
                m_axil_arvalid     <= 1'b0;
                m_axil_rready      <= 1'b0;
            end else if (soft_reset_pulse) begin
                soft_reset_pending <= 1'b1;
            end
        end
    end

    // ====================================================================
    // AXIS ownership: self-check FSM vs host data-mover, selected by
    // selftest_en_r. The two never drive the AXIS concurrently.
    // ====================================================================
    localparam [2:0]
        T_IDLE = 3'd0,
        T_FLUSH = 3'd1,
        T_DATA = 3'd2,
        T_EOP  = 3'd3,
        T_DONE = 3'd4;
    reg [2:0]  tstate;
    reg [7:0]  tx_idx;        // PRBS byte index within the current TX packet
    reg [7:0]  exp_idx;       // PRBS byte index within the current RX packet
    reg        check_active;
    reg [7:0]  tx_lfsr;       // PRBS generator (TX) - same sequence as rx_lfsr
    reg [7:0]  rx_lfsr;       // PRBS checker (RX)
    reg [31:0] tx_pkt;        // packets transmitted this run (free-running in loop mode)
    reg [31:0] rx_pkt;        // packets received this run (EOP count)
    // RX flush before each run: 16 character times (10 bits each) of silence.
    localparam integer FLUSH_IDLE = 16 * 10 * (LINK_TXDIVCNT + 1);
    reg [15:0] flush_cnt;
    localparam [7:0] PRBS_SEED = 8'hFF;
    localparam [7:0] PRBS_POLY = 8'hB8; // maximal 8-bit Galois LFSR (period 255)

    function [7:0] prbs_next;
        input [7:0] s;
        begin
            prbs_next = s[0] ? ((s >> 1) ^ PRBS_POLY) : (s >> 1);
        end
    endfunction

    // Combolike defaults driven in the clocked block below.
    always @(posedge clk) begin
        if (rst) begin
            tstate          <= T_IDLE;
            tx_idx          <= 8'd0;
            exp_idx         <= 8'd0;
            check_active    <= 1'b0;
            flush_cnt       <= 16'd0;
            tx_lfsr         <= PRBS_SEED;
            rx_lfsr         <= PRBS_SEED;
            tx_pkt          <= 32'd0;
            rx_pkt          <= 32'd0;
            selftest_busy_r <= 1'b0;
            selftest_done_r <= 1'b0;
            selftest_pass_r <= 1'b0;
            txcount_r       <= 32'd0;
            rxcount_r       <= 32'd0;
            errcount_r      <= 32'd0;
            m_axis_tdata    <= 8'd0;
            m_axis_tvalid   <= 1'b0;
            m_axis_tlast    <= 1'b0;
            m_axis_tuser    <= 1'b0;
            s_axis_tready   <= 1'b0;
            rxfifo_push     <= 1'b0;
            dm_tx_pending   <= 1'b0;
            dm_tx_hold      <= 10'd0;
            selftest_en_d   <= 1'b1;
            tx_open         <= 1'b0;
            tx_close        <= 1'b0;
            dma_tx_mid      <= 1'b0;
            dma_tx_drop     <= 1'b0;
            m_is_close      <= 1'b0;
            rx_accept       <= 1'b0;
            rx_mid          <= 1'b0;
            rx_skip         <= 1'b0;
        end else begin
            rxfifo_push   <= 1'b0;
            selftest_en_d <= selftest_en_r;

            // ----- TX path -----
            if (selftest_en_r) begin
                dm_tx_pending <= 1'b0;
                // ---- Self-check transmitter ----
                s_axis_tready <= 1'b1; // checker always accepts RX
                rx_accept     <= !DMA_CUTS; // ... into the checker, never the FIFO
                case (tstate)
                    T_IDLE: begin
                        // AXI-Stream: never retract a beat. The last beat of
                        // an aborted run (TVALID high, not yet accepted) is
                        // held until the core takes it; the flush of the next
                        // run then discards it on the RX side.
                        if (!m_axis_tvalid || m_axis_tready)
                            m_axis_tvalid <= 1'b0;
                        if (tx_close_eep) begin
                            // DMA builds: close the packet the data mover
                            // left open before the run transmits.
                            m_axis_tdata  <= 8'd0;
                            m_axis_tlast  <= 1'b1;
                            m_axis_tuser  <= 1'b1;
                            m_axis_tvalid <= 1'b1;
                            m_is_close    <= 1'b1;
                        end else if ((!m_axis_tvalid || m_axis_tready) &&
                            !tx_close && !cut_own && bringup_done_r && link_running &&
                            (selftest_start_pulse || !selftest_done_r)) begin
                            tx_idx          <= 8'd0;
                            exp_idx         <= 8'd0;
                            tx_pkt          <= 32'd0;
                            rx_pkt          <= 32'd0;
                            tx_lfsr         <= PRBS_SEED;
                            rx_lfsr         <= PRBS_SEED;
                            errcount_r      <= 32'd0;
                            txcount_r       <= 32'd0;
                            rxcount_r       <= 32'd0;
                            selftest_busy_r <= 1'b1;
                            selftest_done_r <= 1'b0;
                            selftest_pass_r <= 1'b0;
                            check_active    <= 1'b0;
                            flush_cnt       <= 16'd0;
                            tstate          <= T_FLUSH;
                        end
                    end
                    T_FLUSH: begin
                        // Discard stale RX (s_axis_tready=1, checker inactive)
                        // until the line has been quiet for FLUSH_IDLE clocks.
                        m_axis_tvalid <= 1'b0;
                        if (!(bringup_done_r && link_running)) begin
                            // Link lost (or bring-up re-running): wait in
                            // T_IDLE and start a fresh run when it is back.
                            tstate <= T_IDLE;
                        end else if (s_axis_tvalid) begin
                            flush_cnt <= 16'd0;
                        end else if (flush_cnt == FLUSH_IDLE - 1) begin
                            check_active <= 1'b1;
                            tstate       <= T_DATA;
                        end else begin
                            flush_cnt <= flush_cnt + 1'b1;
                        end
                    end
                    T_DATA: begin
                        // Present the current PRBS byte; hold it until accepted.
                        m_axis_tdata  <= tx_lfsr;
                        m_axis_tlast  <= 1'b0;
                        m_axis_tuser  <= 1'b0;
                        m_axis_tvalid <= 1'b1;
                        if (m_axis_tvalid && m_axis_tready) begin
                            txcount_r <= txcount_r + 1'b1;
                            tx_lfsr   <= prbs_next(tx_lfsr);
                            if (tx_idx == (SELFTEST_LEN - 1)) begin
                                // End of packet: present EOP next.
                                m_axis_tdata  <= 8'd0; // 0 => EOP
                                m_axis_tlast  <= 1'b1;
                                m_axis_tuser  <= 1'b0;
                                m_axis_tvalid <= 1'b1;
                                tstate        <= T_EOP;
                            end else begin
                                tx_idx        <= tx_idx + 1'b1;
                                m_axis_tdata  <= prbs_next(tx_lfsr); // next PRBS byte
                            end
                        end
                    end
                    T_EOP: begin
                        // EOP presented; on accept start the next packet
                        // back-to-back (PRBS continues across packets) or finish.
                        // In loop mode the run never ends until selftest_en clears.
                        if (m_axis_tvalid && m_axis_tready) begin
                            txcount_r <= txcount_r + 1'b1;
                            if (!selftest_loop_r && (tx_pkt == (SELFTEST_PKTS - 1))) begin
                                m_axis_tvalid <= 1'b0;
                                m_axis_tlast  <= 1'b0;
                                tstate        <= T_DONE;
                            end else begin
                                tx_pkt        <= tx_pkt + 1'b1;
                                tx_idx        <= 8'd0;
                                m_axis_tdata  <= tx_lfsr; // first byte of next packet
                                m_axis_tlast  <= 1'b0;
                                m_axis_tuser  <= 1'b0;
                                m_axis_tvalid <= 1'b1;
                                tstate        <= T_DATA;
                            end
                        end
                    end
                    T_DONE: begin
                        m_axis_tvalid <= 1'b0;
                    end
                    default: tstate <= T_IDLE;
                endcase

                // ---- Self-check receiver/comparator (PRBS, multi-packet) ----
                if (check_active && s_axis_tvalid && s_axis_tready) begin
                    rxcount_r <= rxcount_r + 1'b1;
                    if (s_axis_tlast) begin
                        // EOP must be a real EOP (tuser=0, data=0) closing a packet
                        // of exactly SELFTEST_LEN PRBS bytes.
                        if (s_axis_tuser[0] || (exp_idx != SELFTEST_LEN) ||
                            (s_axis_tdata != 8'd0))
                            errcount_r <= errcount_r + 1'b1;
                        exp_idx <= 8'd0;
                        rx_pkt  <= rx_pkt + 1'b1;
                        // In loop mode never finish: keep checking and accumulating
                        // ERRCOUNT until the host clears selftest_en.
                        if (!selftest_loop_r && (rx_pkt == (SELFTEST_PKTS - 1))) begin
                            check_active    <= 1'b0;
                            selftest_busy_r <= 1'b0;
                            selftest_done_r <= 1'b1;
                            selftest_pass_r <= (errcount_r == 32'd0) &&
                                               !s_axis_tuser[0] &&
                                               (exp_idx == SELFTEST_LEN) &&
                                               (s_axis_tdata == 8'd0);
                        end
                    end else begin
                        if (s_axis_tdata != rx_lfsr)
                            errcount_r <= errcount_r + 1'b1;
                        rx_lfsr <= prbs_next(rx_lfsr);
                        exp_idx <= exp_idx + 1'b1;
                    end
                end
                // START and soft reset abort the current run: the checker stops
                // at once (stale characters must never reach a reseeded PRBS)
                // and the next run starts from T_IDLE with a fresh flush.
                // Soft reset (applied with the bring-up restart, soft_reset_go)
                // keeps selftest_done_r, so an unfinished run is
                // re-run after bring-up and a finished one-shot stays done.
                if (selftest_start_pulse || soft_reset_go) begin
                    tstate          <= T_IDLE;
                    check_active    <= 1'b0;
                end
                // DMA builds: from a soft reset until the core reset is over
                // nothing new is offered to the core, so the only beat the
                // released core can take is one stalled at the reset
                // (tx_stale). A beat taken on the reset clock is not
                // replaced, and none is started on it (the first T_DATA
                // clock offers its first byte with TVALID still low).
                if (cut_rst && (!m_axis_tvalid || m_axis_tready))
                    m_axis_tvalid <= 1'b0;
                if (selftest_start_pulse)
                    selftest_done_r <= 1'b0;
            end else begin
                // ---- Host data-mover ----
                selftest_busy_r <= 1'b0;
                // A stopped run never resumes mid-sequence: re-enabling the
                // self-check always starts a fresh (flushed) run from T_IDLE.
                tstate          <= T_IDLE;
                check_active    <= 1'b0;
                // TX: close a packet a cut left open (DMA builds), else drain
                // the one-beat holding register into AXIS.
                if (tx_close_eep) begin
                    m_axis_tdata  <= 8'd0;
                    m_axis_tlast  <= 1'b1;
                    m_axis_tuser  <= 1'b1;
                    m_axis_tvalid <= 1'b1;
                    m_is_close    <= 1'b1;
                end else if (dm_tx_pending && !m_axis_tvalid && !tx_close && !tx_hold) begin
                    m_axis_tdata  <= dm_tx_hold[7:0];
                    m_axis_tlast  <= dm_tx_hold[8];
                    m_axis_tuser  <= dm_tx_hold[9];
                    m_axis_tvalid <= 1'b1;
                end
                if (m_axis_tvalid && m_axis_tready) begin
                    m_axis_tvalid <= 1'b0;
                    if (!m_is_close) begin       // a closing EEP is not host data
                        txcount_r     <= txcount_r + 1'b1;
                        dm_tx_pending <= 1'b0;
                    end
                end
                // RX: capture into FIFO whenever space allows. Latch the beat
                // at the handshake cycle so the FIFO write (next cycle) uses the
                // correct data, not the following beat.
                // DMA builds: a beat is captured only if READY was raised to
                // capture it (rx_accept); READY raised otherwise takes beats
                // and drops them:
                //  - while the core is being reset: its RX bridge keeps a
                //    beat across the core reset (spw_axis_rx), and that char
                //    of the cut packet must not start a packet of its own.
                //    The link restarts tens of microseconds after the reset
                //    is released, so no new char arrives in this window.
                //  - the rest of a packet the self-check was receiving when
                //    data-mover mode came back (rx_skip).
                // READY set by the self-check (first data-mover clock) never
                // captures. No new beat is captured while an EEP may be owed
                // to the FIFO's open packet.
                rx_accept     <= !DMA_CUTS || (!rx_drop_nx && !rxfifo_afull &&
                                               !rx_cut && !cut_rst);
                s_axis_tready <= (DMA_CUTS && rx_drop_nx) ||
                                 (!rxfifo_afull && !rx_cut && !cut_rst);
                if (s_take && rx_accept) begin
                    rxfifo_push  <= 1'b1;
                    rxfifo_wdata <= {s_axis_tuser[0], s_axis_tlast, s_axis_tdata};
                    rxcount_r    <= rxcount_r + 1'b1;
                end
                // A new host push wins over a same-cycle drain (rare for a
                // slow JTAG host that writes one beat at a time).
                if (host_tx_push) begin
                    dm_tx_pending <= 1'b1;
                    dm_tx_hold    <= host_tx_beat;
                end
            end

            // ----- DMA builds: packet state across cuts -----
            if (DMA_CUTS) begin
                // The core reset empties the core: the write that asserts it
                // has landed when its B arrives (the core takes no beat
                // until the next write releases it).
                if (m_axis_tvalid && m_axis_tready)
                    tx_open <= !m_axis_tlast;
                if (mstate == M_CRST_B && m_axil_bvalid)
                    tx_open <= 1'b0;
                if (cut_own || cut_rst)
                    tx_close <= 1'b1;
                else if (tx_close && !tx_open && !m_axis_tvalid && !crst_hold)
                    tx_close <= 1'b0;
                if (m_axis_tvalid && m_axis_tready)
                    m_is_close <= 1'b0;
                // A TLAST taken on the clock of a cut ends the packet: the
                // decision uses the stream state after this clock's beat.
                dma_tx_mid <= dma_tx_mid_nx;
                if ((cut_own || cut_rst) && dma_tx_mid_nx)
                    dma_tx_drop <= 1'b1;
                else if (dma_tx_drop && dma_tx_take && dma_tx_tlast)
                    dma_tx_drop <= 1'b0;
                // Core RX packet state: entering data-mover mode inside a
                // packet drops its rest. The core reset ends any packet.
                rx_mid  <= rx_mid_nx && !crst_hold;
                rx_skip <= rx_skip_nx;
                // A soft reset discards the beat in the holding register. A
                // beat already offered to the core stays offered (AXIS); the
                // released core takes it and bring-up resets the core again
                // (M_STALE), so it is never sent.
                if (cut_rst)
                    dm_tx_pending <= 1'b0;
            end
        end
    end

    // ---- RX FIFO pointer maintenance ----
    // DMA builds: after a cut into self-check mode or a soft reset, once no
    // beat is still on its way into the FIFO, an open packet gets an EEP beat
    // ({tuser, tlast, 0x01}, as the core delivers one) as soon as it fits.
    wire rx_quiet = !rxfifo_push && !(s_take && rx_accept && !selftest_en_r);
    wire rx_eep   = rx_cut && rx_quiet && rx_open && !rxfifo_full;
    always @(posedge clk) begin
        if (rst) begin
            rxfifo_wptr <= 0;
            rxfifo_rptr <= 0;
            rx_open     <= 1'b0;
            rx_cut      <= 1'b0;
        end else begin
            if (rxfifo_push && !rxfifo_full) begin
                rxfifo_mem[rxfifo_wptr[RXFIFO_AW-1:0]] <= rxfifo_wdata;
                rxfifo_wptr <= rxfifo_wptr + 1'b1;
                rx_open     <= DMA_CUTS && !rxfifo_wdata[8];
            end else if (rx_eep) begin
                rxfifo_mem[rxfifo_wptr[RXFIFO_AW-1:0]] <= 10'h301;
                rxfifo_wptr <= rxfifo_wptr + 1'b1;
                rx_open     <= 1'b0;
            end
            if ((cut_own && selftest_en_r) || cut_rst)
                rx_cut <= 1'b1;
            else if (rx_cut && rx_quiet && (!rx_open || !rxfifo_full))
                rx_cut <= 1'b0;
            if (rxfifo_take && !rxfifo_empty) begin
                rxfifo_rptr <= rxfifo_rptr + 1'b1;
            end
        end
    end

    // ====================================================================
    // AXI4 slave: write FSM and read FSM (single + INCR burst), serving the
    // example register file. Modeled on tb/axi4_test_slave.v.
    // ====================================================================
    localparam [1:0] W_IDLE=2'd0, W_DATA=2'd1, W_RESP=2'd2;
    reg [1:0]  w_state;
    reg [31:0] w_addr;
    reg [7:0]  w_len;

    always @(posedge clk) begin
        if (rst) begin
            w_state       <= W_IDLE;
            s_axi_awready <= 1'b1;
            s_axi_wready  <= 1'b0;
            s_axi_bvalid  <= 1'b0;
            s_axi_bresp   <= 2'b00;
            w_addr        <= 32'd0;
            w_len         <= 8'd0;
            scratch_r     <= 32'd0;
            selftest_en_r <= 1'b1;  // self-test on by default
            selftest_loop_r <= 1'b0;
            errinj_r      <= 2'b00;
            selftest_start_pulse <= 1'b0;
            soft_reset_pulse     <= 1'b0;
            dm_tx_push    <= 1'b0;
            dm_tx_beat    <= 10'd0;
            tc_send_push  <= 1'b0;
            tc_send_value <= 8'd0;
        end else begin
            selftest_start_pulse <= 1'b0;
            soft_reset_pulse     <= 1'b0;
            dm_tx_push           <= 1'b0;
            tc_send_push         <= 1'b0;
            case (w_state)
                W_IDLE: begin
                    s_axi_bvalid <= 1'b0;
                    if (s_axi_awvalid && s_axi_awready) begin
                        w_addr        <= s_axi_awaddr;
                        w_len         <= s_axi_awlen;
                        s_axi_awready <= 1'b0;
                        s_axi_wready  <= 1'b1;
                        w_state       <= W_DATA;
                    end
                end
                W_DATA: begin
                    if (s_axi_wvalid && s_axi_wready) begin
                        if (w_addr[31:8] == 24'd0)
                        case (w_addr[7:0])
                            8'h08: begin
                                if (s_axi_wstrb[0]) scratch_r[7:0]   <= s_axi_wdata[7:0];
                                if (s_axi_wstrb[1]) scratch_r[15:8]  <= s_axi_wdata[15:8];
                                if (s_axi_wstrb[2]) scratch_r[23:16] <= s_axi_wdata[23:16];
                                if (s_axi_wstrb[3]) scratch_r[31:24] <= s_axi_wdata[31:24];
                            end
                            8'h0C: begin
                                if (s_axi_wstrb[0]) begin
                                    selftest_en_r        <= s_axi_wdata[0];
                                    selftest_start_pulse <= s_axi_wdata[1];
                                    soft_reset_pulse     <= s_axi_wdata[2];
                                    selftest_loop_r      <= s_axi_wdata[3];
                                end
                            end
                            8'h1C: begin // TXDATA push (data-mover)
                                if (HOST_DMA == 0) begin
                                    dm_tx_beat <= s_axi_wdata[9:0];
                                    dm_tx_push <= 1'b1;
                                end
                            end
                            8'h34: begin // ERRINJ (internal-loopback error inject)
                                if (s_axi_wstrb[0]) errinj_r <= s_axi_wdata[1:0];
                            end
                            8'h38: begin // TIMECODE: send the requested time-code
                                if (s_axi_wstrb[0]) tc_send_value <= s_axi_wdata[7:0];
                                tc_send_push <= 1'b1;
                            end
                            default: ; // RO or unmapped: ignore
                        endcase
                        w_addr <= w_addr + 32'd4;
                        if (s_axi_wlast || (w_len == 8'd0)) begin
                            s_axi_wready <= 1'b0;
                            s_axi_bvalid <= 1'b1;
                            s_axi_bresp  <= 2'b00;
                            w_state      <= W_RESP;
                        end else begin
                            w_len <= w_len - 8'd1;
                        end
                    end
                end
                W_RESP: begin
                    if (s_axi_bvalid && s_axi_bready) begin
                        s_axi_bvalid  <= 1'b0;
                        s_axi_awready <= 1'b1;
                        w_state       <= W_IDLE;
                    end
                end
                default: w_state <= W_IDLE;
            endcase
        end
    end

    // ---- Read FSM ----
    localparam [1:0] R_IDLE=2'd0, R_DATA=2'd1;
    reg [1:0]  r_state;
    reg [31:0] r_addr;
    reg [7:0]  r_len;

    function [31:0] reg_read;
        input [31:0] addr;
        begin
            if (|addr[31:8]) reg_read = 32'd0;  // out of range: no aliasing
            else
            case (addr[7:0])
                8'h00: reg_read = EXAMPLE_ID;
                8'h04: reg_read = EXAMPLE_VER;
                8'h08: reg_read = scratch_r;
                8'h0C: reg_read = {28'd0, selftest_loop_r, 2'b0, selftest_en_r};
                8'h10: reg_read = {20'd0, spw_status_r[11:8], axil_err_r,
                                   bringup_done_r, ~rxfifo_empty, ~dm_tx_pending,
                                   selftest_pass_r, selftest_done_r,
                                   selftest_busy_r, link_running};
                8'h14: reg_read = spw_coreid_r;
                8'h18: reg_read = spw_status_r;
                8'h20: reg_read = (HOST_DMA != 0 || rxfifo_empty) ? 32'd0
                                  : {1'b1, 21'd0, rxfifo_dout[9], rxfifo_dout[8], rxfifo_dout[7:0]};
                8'h24: reg_read = txcount_r;
                8'h28: reg_read = rxcount_r;
                8'h2C: reg_read = errcount_r;
                8'h30: reg_read = rx_pkt;             // packets received (EOP count)
                8'h34: reg_read = {30'd0, errinj_r};  // error-injection control
                8'h38: reg_read = spw_tc_rx_r;        // received time-code mirror
                8'h3C: reg_read = spw_version_r;      // SpaceWire VERSION readback
                8'h40: reg_read = {31'd0, HOST_DMA != 0}; // EXAMPLE_CAPS
                default: reg_read = 32'd0;
            endcase
        end
    endfunction

    always @(posedge clk) begin
        if (rst) begin
            r_state       <= R_IDLE;
            s_axi_arready <= 1'b1;
            s_axi_rvalid  <= 1'b0;
            s_axi_rdata   <= 32'd0;
            s_axi_rresp   <= 2'b00;
            s_axi_rlast   <= 1'b0;
            r_addr        <= 32'd0;
            r_len         <= 8'd0;
            rxfifo_pop    <= 1'b0;
        end else begin
            rxfifo_pop <= 1'b0;
            case (r_state)
                R_IDLE: begin
                    s_axi_rvalid <= 1'b0;
                    s_axi_rlast  <= 1'b0;
                    if (s_axi_arvalid && s_axi_arready) begin
                        r_addr        <= s_axi_araddr;
                        r_len         <= s_axi_arlen;
                        s_axi_arready <= 1'b0;
                        s_axi_rdata   <= reg_read(s_axi_araddr);
                        s_axi_rresp   <= 2'b00;
                        s_axi_rvalid  <= 1'b1;
                        s_axi_rlast   <= (s_axi_arlen == 8'd0);
                        // Pop RX FIFO once per RXDATA read that returns data.
                        if ((HOST_DMA == 0) && (s_axi_araddr[31:8] == 24'd0) &&
                            (s_axi_araddr[7:0] == 8'h20) && !rxfifo_empty)
                            rxfifo_pop <= 1'b1;
                        r_state <= R_DATA;
                    end
                end
                R_DATA: begin
                    if (s_axi_rvalid && s_axi_rready) begin
                        if (r_len == 8'd0) begin
                            s_axi_rvalid  <= 1'b0;
                            s_axi_rlast   <= 1'b0;
                            s_axi_arready <= 1'b1;
                            r_state       <= R_IDLE;
                        end else begin
                            r_addr      <= r_addr + 32'd4;
                            r_len       <= r_len - 8'd1;
                            s_axi_rdata <= reg_read(r_addr + 32'd4);
                            s_axi_rlast <= (r_len == 8'd1);
                            if ((HOST_DMA == 0) && ((r_addr + 32'd4) == 32'h20) && !rxfifo_empty)
                                rxfifo_pop <= 1'b1;
                        end
                    end
                end
                default: r_state <= R_IDLE;
            endcase
        end
    end

endmodule
