/*
 * Original author: Mohamed Ghonim (Portland State University), 2026,
 * shared in GitHub issue #7 as reproduction testbenches.
 * Licence: the original author's terms, "use and adapt them freely"
 * (issue #7), not the core's LGPL-2.1-or-later.
 * Adapted by: Leonardo Capossio - bard0 design - hello@bard0.com, 2026
 *
 * Self-checking ECSS-E-ST-50-12C credit-rule bench for the Verilog spwstream.
 *
 * The original stimulus and timing are kept; the log messages became
 * pass/fail checks.
 *
 * Configuration: spwstream with the generic front ends, one 20 MHz clock for
 * clk, rxclk and txclk, txdivcnt 1, autostart and linkdis low, the default
 * FIFO sizes. The far end drives data-strobe at 10 Mb/s with odd parity.
 *
 * SCEN 0, credit error during initialization (12C 8.9.5a, 8.9.2.4a).
 *   linkstart is low. From 7 us after reset release, inside ErrorWait, the far
 *   end sends two NULLs, one data character (0x16), then NULLs. Checks:
 *   - errcred never rises;
 *   - the receiver decodes exactly one N-Char (so the case is exercised);
 *   - the N-Char restarts link initialization: with linkstart raised 2 us
 *     later, Started is reached one ErrorReset plus one ErrorWait after the
 *     N-Char, not at the end of the original ErrorWait.
 * SCEN 1, excess FCT with one byte in flight (12C 8.3i, 8.3j).
 *   linkstart is high. At 21 us the far end sends seven FCTs (credit 56), the
 *   host writes one byte at 25 us (credit 55) and at 29 us an eighth FCT
 *   arrives. Checks: Run is reached with no error, the transmit credit is 55
 *   before the excess FCT, it never exceeds 56, it is unchanged when errcred
 *   rises, and the link then leaves Run.
 * SCEN 2, excess FCT at exactly 56: as SCEN 1 without the byte.
 *
 * Prints "PASS: ..." at the end; any failed check calls $fatal.
 */

`timescale 1ns / 1ps

module spwstream_credit_rules_tb;
    parameter integer SCEN = 0;

    localparam integer TCLK = 50;               // 20 MHz
    localparam integer TBIT = 100;              // 10 Mb/s
    localparam integer FAR_START_NS = 7000;     // inside ErrorWait
    localparam integer FCT1_NS = 21000;
    localparam integer WRITE_NS = 25000;
    localparam integer EXCESS_NS = 29000;
    localparam integer LINKSTART_DELAY_NS = 2000;
    // ErrorReset (6.4 us) plus ErrorWait (12.8 us) after the N-Char is decoded,
    // measured from the end of the NULL that completes its decoding.
    localparam integer RESTART_MIN_NS = 18900;
    localparam integer RESTART_MAX_NS = 19100;
    localparam integer ERRCRED_WINDOW_NS = 2000;
    localparam [5:0] EXPECTED_CREDIT = (SCEN == 1) ? 6'd55 : 6'd56;

    reg clk = 1'b0;
    reg rst = 1'b1;
    reg din = 1'b0, sin = 1'b0;
    reg txwrite = 1'b0;
    reg linkstart = 1'b0;
    wire dout, sout;
    wire started, connecting, running, errdisc, errpar, erresc, errcred;
    wire txrdy, txhalff, tick_out, rxvalid, rxhalff, rxflag;
    wire [1:0] ctrl_out;
    wire [5:0] time_out;
    wire [7:0] rxdata;
    time t_release = 0;
    reg done = 1'b0;

    always #(TCLK / 2) clk = ~clk;

    spwstream #(
        .SYS_CLOCK_HZ(20000000), .RXIMPL(0), .TXIMPL(0), .RXCHUNK(1)
    ) dut (
        .clk(clk), .rxclk(clk), .txclk(clk), .rst(rst),
        .autostart(1'b0), .linkstart(linkstart), .linkdis(1'b0),
        .txdivcnt(8'h01),
        .tick_in(1'b0), .ctrl_in(2'b00), .time_in(6'b000000),
        .txwrite(txwrite), .txflag(1'b0), .txdata(8'h55), .txrdy(txrdy), .txhalff(txhalff),
        .tick_out(tick_out), .ctrl_out(ctrl_out), .time_out(time_out),
        .rxvalid(rxvalid), .rxhalff(rxhalff), .rxflag(rxflag), .rxdata(rxdata), .rxread(1'b0),
        .started(started), .connecting(connecting), .running(running),
        .errdisc(errdisc), .errpar(errpar), .erresc(erresc), .errcred(errcred),
        .spw_di(din), .spw_si(sin), .spw_do(dout), .spw_so(sout));

    initial begin
        if (SCEN != 0) linkstart = 1'b1;
        #1000;
        @(posedge clk);
        rst <= 1'b0;   // non-blocking: the DUT samples reset high at this edge
        t_release = $time;
    end

    // Far end. d takes each new bit value; s toggles when the bit repeats.
    // Bit edges fall on rising clock edges; the line is driven non-blocking so
    // the receiver samples the previous bit there, as in the VHDL bench.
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
    // NULL after a NULL or an FCT: ESC (P 0, C 1, 1 1), then FCT (P 0, C 1, 0 0)
    task send_null; send({2'b00, 8'b0010_1110}, 8); endtask
    // NULL after the data character 0x16 (three ones): P = 1
    task send_null_after_d; send({2'b00, 8'b0010_1111}, 8); endtask
    // FCT after a NULL or an FCT: P 0, C 1, 0 0
    task send_fct; send({6'd0, 4'b0010}, 4); endtask
    // data character 0x16 after a NULL: P 1, C 0, then 0x16 least significant bit first
    task send_data16; send({8'h16, 1'b0, 1'b1}, 10); endtask

    time t_char_done = 0;
    reg  excess_sent = 1'b0;
    reg  char_sent = 1'b0;
    integer k;
    initial begin
        wait (rst == 1'b0);
        #(FAR_START_NS);
        if (SCEN == 0) begin
            send_null;
            send_null;
            send_data16;
            // The receiver decodes the data character on the next parity bit.
            send_null_after_d;
            t_char_done = $time;
            char_sent = 1'b1;
        end else begin
            while ($time - t_release < FCT1_NS) send_null;
            for (k = 1; k <= 7; k = k + 1) send_fct;
            while ($time - t_release < EXCESS_NS) send_null;
            if (!running) begin
                $display("FAIL: link not in Run before the excess FCT");
                $fatal;
            end
            if (dut.link_inst.tx_credit !== EXPECTED_CREDIT) begin
                $display("FAIL: transmit credit %0d before the excess FCT, expected %0d",
                         dut.link_inst.tx_credit, EXPECTED_CREDIT);
                $fatal;
            end
            excess_sent = 1'b1;
            send_fct;
        end
        while (!done) send_null;
    end

    // Host: SCEN 0 raises linkstart after the N-Char; SCEN 1 writes one byte.
    initial begin
        wait (rst == 1'b0);
        if (SCEN == 0) begin
            wait (char_sent);
            #(LINKSTART_DELAY_NS);
            linkstart = 1'b1;
        end else if (SCEN == 1) begin
            #(WRITE_NS);
            @(posedge clk);
            while (!txrdy) @(posedge clk);
            txwrite <= 1'b1;
            @(posedge clk);
            txwrite <= 1'b0;
        end
    end

    // Monitor, sampled at each rising clock edge.
    integer rxchar_count = 0;
    integer peak = 0;
    reg     run_seen = 1'b0;
    reg     errcred_seen = 1'b0;
    reg     left_run = 1'b0;
    time    t_start = 0;
    reg     start_seen = 1'b0;
    always @(posedge clk) begin
        if (!rst && !done) begin
            if (dut.recvo_rxchar) rxchar_count = rxchar_count + 1;
            if (running) run_seen = 1'b1;
            if (dut.link_inst.tx_credit > peak) peak = dut.link_inst.tx_credit;
            if (dut.link_inst.tx_credit > 6'd56) begin
                $display("FAIL: transmit credit %0d above 56 at %0d ns", dut.link_inst.tx_credit, $time);
                $fatal;
            end
            if (SCEN == 0) begin
                if (errcred) begin
                    $display("FAIL: errcred raised during link initialization at %0d ns", $time);
                    $fatal;
                end
                if ((started || connecting || running) && !start_seen) begin
                    start_seen = 1'b1;
                    t_start = $time;
                end
            end else begin
                if (errcred && !excess_sent) begin
                    $display("FAIL: errcred raised before the excess FCT at %0d ns", $time);
                    $fatal;
                end
                if (errcred && !errcred_seen) begin
                    errcred_seen = 1'b1;
                    if (dut.link_inst.tx_credit !== EXPECTED_CREDIT) begin
                        $display("FAIL: transmit credit %0d when errcred rose, expected %0d",
                                 dut.link_inst.tx_credit, EXPECTED_CREDIT);
                        $fatal;
                    end
                end
                if (errcred_seen && !running) left_run = 1'b1;
            end
        end
    end

    initial begin
        wait (rst == 1'b0);
        if (SCEN == 0) begin
            wait (char_sent);
            #(RESTART_MAX_NS + 1000);
            done = 1'b1;
            if (rxchar_count != 1) begin
                $display("FAIL: receiver decoded %0d N-Chars, expected 1", rxchar_count);
                $fatal;
            end
            if (!start_seen) begin
                $display("FAIL: link never left initialization after linkstart");
                $fatal;
            end
            if ((t_start - t_char_done) < RESTART_MIN_NS || (t_start - t_char_done) > RESTART_MAX_NS) begin
                $display("FAIL: Started %0d ns after the N-Char, expected %0d to %0d ns (initialization restart)",
                         t_start - t_char_done, RESTART_MIN_NS, RESTART_MAX_NS);
                $fatal;
            end
            $display("PASS: spwstream credit rules SCEN 0: no credit error during initialization; Started %0d ns after the N-Char",
                     t_start - t_char_done);
        end else begin
            wait (excess_sent);
            #(ERRCRED_WINDOW_NS);
            done = 1'b1;
            if (!run_seen) begin
                $display("FAIL: link never reached Run");
                $fatal;
            end
            if (!errcred_seen) begin
                $display("FAIL: errcred not raised within %0d ns of the excess FCT", ERRCRED_WINDOW_NS);
                $fatal;
            end
            if (!left_run) begin
                $display("FAIL: link stayed in Run after the credit error");
                $fatal;
            end
            if (peak != 56) begin
                $display("FAIL: peak transmit credit %0d, expected 56", peak);
                $fatal;
            end
            $display("PASS: spwstream credit rules SCEN %0d: excess FCT rejected at credit %0d, peak 56",
                     SCEN, EXPECTED_CREDIT);
        end
        $finish;
    end
endmodule
