/*
 * Original author: Mohamed Ghonim (Portland State University), 2026,
 * shared in GitHub issue #7 as a reproduction testbench.
 * Licence: the original author's terms, "use and adapt them freely"
 * (issue #7), not the core's LGPL-2.1-or-later.
 * Adapted by: Leonardo Capossio - bard0 design - hello@bard0.com, 2026
 *
 * Self-checking bench: no credit error is reported through the Verilog
 * spw_axi_top while the link initializes (ECSS-E-ST-50-12C 8.9.5a).
 *
 * The original stimulus is kept; the log messages became pass/fail checks.
 *
 * After reset CONTROL is 0, so the link cycles through ErrorReset, ErrorWait
 * and Ready without starting. The host enables the sticky-error interrupt
 * (IRQ_ENABLE = 1). From 7 us after reset release, inside ErrorWait, the far
 * end sends two NULLs, one data character (0x16), then NULLs. Checks:
 *   - ERROR stays 0, IRQ_STATUS bit 0 stays 0 and irq never rises;
 *   - the receiver decodes exactly one N-Char (so the case is exercised);
 *   - the N-Char restarts link initialization: with CONTROL.linkstart written
 *     2 us later, STATUS shows Started or Connecting one ErrorReset plus one
 *     ErrorWait after the N-Char, not at the end of the original ErrorWait.
 *
 * Prints "PASS: ..." at the end; any failed check calls $fatal.
 */

`timescale 1ns / 1ps

module spw_axi_top_credit_init_tb;
    localparam integer TCLK = 50;               // 20 MHz
    localparam integer TBIT = 100;              // 10 Mb/s
    localparam integer FAR_START_NS = 7000;     // inside ErrorWait
    localparam integer LINKSTART_DELAY_NS = 2000;
    // ErrorReset plus ErrorWait after the N-Char, measured from the end of the
    // NULL that completes its decoding; widened by the STATUS polling period.
    localparam integer RESTART_MIN_NS = 18900;
    localparam integer RESTART_MAX_NS = 19500;
    localparam [7:0] A_CONTROL = 8'h08, A_STATUS = 8'h0C, A_ERROR = 8'h1C;
    localparam [7:0] A_IRQ_ENABLE = 8'h20, A_IRQ_STATUS = 8'h24;

    reg clk = 1'b0, rst = 1'b1;
    reg din = 1'b0, sin = 1'b0;
    wire dout, sout, irq;
    reg  [7:0]  awaddr = 8'd0, araddr = 8'd0;
    reg         awvalid = 1'b0, wvalid = 1'b0, bready = 1'b0, arvalid = 1'b0, rready = 1'b0;
    reg  [31:0] wdata = 32'd0;
    reg  [3:0]  wstrb = 4'd0;
    wire        awready, wready, bvalid, arready, rvalid;
    wire [1:0]  bresp, rresp;
    wire [31:0] rdata;
    wire        s_axis_tready, m_axis_tvalid, m_axis_tlast;
    wire [7:0]  m_axis_tdata;
    wire [0:0]  m_axis_tuser;
    reg done = 1'b0;

    always #(TCLK / 2) clk = ~clk;

    spw_axi_top #(.SYS_CLOCK_HZ(20000000), .RXIMPL(0), .TXIMPL(0), .RXCHUNK(1)) dut (
        .clk(clk), .rxclk(clk), .txclk(clk), .rst(rst),
        .s_axi_awaddr(awaddr), .s_axi_awvalid(awvalid), .s_axi_awready(awready),
        .s_axi_wdata(wdata), .s_axi_wstrb(wstrb), .s_axi_wvalid(wvalid), .s_axi_wready(wready),
        .s_axi_bresp(bresp), .s_axi_bvalid(bvalid), .s_axi_bready(bready),
        .s_axi_araddr(araddr), .s_axi_arvalid(arvalid), .s_axi_arready(arready),
        .s_axi_rdata(rdata), .s_axi_rresp(rresp), .s_axi_rvalid(rvalid), .s_axi_rready(rready),
        .s_axis_tdata(8'h00), .s_axis_tvalid(1'b0), .s_axis_tready(s_axis_tready), .s_axis_tlast(1'b0),
        .s_axis_tuser(1'b0),
        .m_axis_tdata(m_axis_tdata), .m_axis_tvalid(m_axis_tvalid), .m_axis_tready(1'b1),
        .m_axis_tlast(m_axis_tlast), .m_axis_tuser(m_axis_tuser),
        .irq(irq),
        .spw_di(din), .spw_si(sin), .spw_do(dout), .spw_so(sout));

    // AXI-Lite master: drives on the falling edge, samples on the rising edge.
    task axi_write(input [7:0] a, input [31:0] v);
        reg aw_done, w_done;
        begin
            @(negedge clk);
            awaddr = a; awvalid = 1'b1; wdata = v; wstrb = 4'hF; wvalid = 1'b1; bready = 1'b1;
            aw_done = 1'b0; w_done = 1'b0;
            while (!(aw_done && w_done)) begin
                @(posedge clk);
                if (awready) aw_done = 1'b1;
                if (wready)  w_done = 1'b1;
                @(negedge clk);
                if (aw_done) awvalid = 1'b0;
                if (w_done)  wvalid = 1'b0;
            end
            while (!bvalid) @(posedge clk);
            if (bresp !== 2'b00) begin
                $display("FAIL: AXI write to 0x%02h returned BRESP %b", a, bresp);
                $fatal;
            end
            @(negedge clk); bready = 1'b0;
        end
    endtask

    task axi_read(input [7:0] a, output [31:0] v);
        begin
            @(negedge clk);
            araddr = a; arvalid = 1'b1; rready = 1'b1;
            @(posedge clk);
            while (!arready) @(posedge clk);
            @(negedge clk); arvalid = 1'b0;
            while (!rvalid) @(posedge clk);
            if (rresp !== 2'b00) begin
                $display("FAIL: AXI read from 0x%02h returned RRESP %b", a, rresp);
                $fatal;
            end
            v = rdata;
            @(negedge clk); rready = 1'b0;
        end
    endtask

    initial begin
        #1000;
        @(posedge clk);
        rst <= 1'b0;   // non-blocking: the DUT samples reset high at this edge
    end

    // Far end. Bit edges fall on rising clock edges; the line is driven
    // non-blocking so the receiver samples the previous bit there.
    reg d = 1'b0, s = 1'b0;
    task send_bit(input b);
        begin
            if (b == d) s = ~s; else d = b;
            din <= d;
            sin <= s;
            #TBIT;
        end
    endtask
    // bits[0] goes out first
    task send(input [9:0] bits, input integer n);
        integer i;
        begin
            for (i = 0; i < n; i = i + 1) send_bit(bits[i]);
        end
    endtask
    // NULL after a NULL: ESC (P 0, C 1, 1 1), then FCT (P 0, C 1, 0 0)
    task send_null; send({2'b00, 8'b0010_1110}, 8); endtask
    // NULL after the data character 0x16 (three ones): P = 1
    task send_null_after_d; send({2'b00, 8'b0010_1111}, 8); endtask
    // data character 0x16 after a NULL: P 1, C 0, then 0x16 least significant bit first
    task send_data16; send({8'h16, 1'b0, 1'b1}, 10); endtask

    time t_char_done = 0;
    reg  char_sent = 1'b0;
    initial begin
        wait (rst == 1'b0);
        #(FAR_START_NS);
        send_null;
        send_null;
        send_data16;
        // The receiver decodes the data character on the next parity bit.
        send_null_after_d;
        t_char_done = $time;
        char_sent = 1'b1;
        while (!done) send_null;
    end

    // Monitor: irq must never rise; count decoded N-Chars.
    integer rxchar_count = 0;
    always @(posedge clk) begin
        if (!rst && !done) begin
            if (irq) begin
                $display("FAIL: irq raised during link initialization at %0d ns (ERROR=%b)",
                         $time, dut.regs_inst.error_r);
                $fatal;
            end
            if (dut.core_inst.recvo_rxchar) rxchar_count = rxchar_count + 1;
        end
    end

    // Host.
    reg [31:0] v;
    time t_start;
    initial begin
        wait (rst == 1'b0);
        #200;
        axi_write(A_IRQ_ENABLE, 32'h1);
        axi_read(A_CONTROL, v);
        if (v !== 32'd0) begin
            $display("FAIL: CONTROL = 0x%08h after reset, expected 0", v);
            $fatal;
        end
        axi_read(A_ERROR, v);
        if (v !== 32'd0) begin
            $display("FAIL: ERROR = 0x%08h before the far end starts", v);
            $fatal;
        end

        wait (char_sent);
        #(LINKSTART_DELAY_NS);
        axi_read(A_STATUS, v);
        if (v[2:0] !== 3'b000) begin
            $display("FAIL: STATUS = 0x%08h, link left initialization without linkstart", v);
            $fatal;
        end
        axi_read(A_ERROR, v);
        if (v !== 32'd0) begin
            $display("FAIL: ERROR = 0x%08h after an N-Char during initialization", v);
            $fatal;
        end
        axi_read(A_IRQ_STATUS, v);
        if (v[0] !== 1'b0) begin
            $display("FAIL: IRQ_STATUS = 0x%08h, sticky-error interrupt pending", v);
            $fatal;
        end
        if (rxchar_count != 1) begin
            $display("FAIL: receiver decoded %0d N-Chars, expected 1", rxchar_count);
            $fatal;
        end

        // Start the link and time the first Started/Connecting state.
        axi_write(A_CONTROL, 32'h4);
        v = 32'd0;
        while (v[1:0] == 2'b00 && ($time - t_char_done) <= RESTART_MAX_NS + 1000)
            axi_read(A_STATUS, v);
        t_start = $time;
        if (v[1:0] == 2'b00) begin
            $display("FAIL: link never left initialization after linkstart");
            $fatal;
        end
        if ((t_start - t_char_done) < RESTART_MIN_NS || (t_start - t_char_done) > RESTART_MAX_NS) begin
            $display("FAIL: STATUS showed Started/Connecting %0d ns after the N-Char, expected %0d to %0d ns",
                     t_start - t_char_done, RESTART_MIN_NS, RESTART_MAX_NS);
            $fatal;
        end
        axi_read(A_ERROR, v);
        if (v !== 32'd0) begin
            $display("FAIL: ERROR = 0x%08h after linkstart", v);
            $fatal;
        end
        done = 1'b1;
        $display("PASS: spw_axi_top credit init: ERROR = 0, irq low; Started/Connecting seen %0d ns after the N-Char",
                 t_start - t_char_done);
        $finish;
    end
endmodule
