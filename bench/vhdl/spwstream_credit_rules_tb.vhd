--
-- Original author: Mohamed Ghonim (Portland State University), 2026,
-- shared in GitHub issue #7 as reproduction testbenches.
-- Licence: the original author's terms, "use and adapt them freely"
-- (issue #7), not the core's LGPL-2.1-or-later.
-- Adapted by: Leonardo Capossio - bard0 design - hello@bard0.com, 2026
--
-- Self-checking ECSS-E-ST-50-12C credit-rule bench for the VHDL spwstream.
--
-- The original stimulus and timing are kept; the log messages became
-- pass/fail checks.
-- The scenarios match bench/verilog/spwstream_credit_rules_tb.v.
--
-- Configuration: spwstream with impl_generic front ends, sysfreq 20 MHz (one
-- clock for clk, rxclk and txclk), txdivcnt 1, autostart and linkdis low, the
-- default FIFO sizes. The far end drives data-strobe at 10 Mb/s, odd parity.
--
-- SCEN 0, credit error during initialization (12C 8.9.5a, 8.9.2.4a).
--   linkstart is low. From 7 us after reset release, inside ErrorWait, the far
--   end sends two NULLs, one data character (x16), then NULLs. Checks:
--   errcred never rises, and the N-Char restarts link initialization: with
--   linkstart raised 2 us later, Started is reached one ErrorReset plus one
--   ErrorWait after the N-Char, not at the end of the original ErrorWait
--   (which also shows that the N-Char was received).
-- SCEN 1, excess FCT with one byte in flight (12C 8.3i, 8.3j).
--   linkstart is high. At 21 us seven FCTs (credit 56), one byte written at
--   25 us (credit 55), an eighth FCT at 29 us. Checks: Run is reached with no
--   error, errcred rises after the excess FCT and the link leaves Run.
-- SCEN 2, excess FCT at exactly 56: as SCEN 1 without the byte.
--
-- The transmit credit is a private field of spwlink's state record, which a
-- bench cannot name. The simulation assertion in spwlink.vhd ("Excess FCT
-- changed the transmit credit") checks it; run with --assert-level=error.
-- The bench uses no VHDL-2008 external names to probe the receiver either:
-- GHDL 4.1 (Ubuntu 24.04, the CI simulator) elaborates them, then the run
-- aborts with no output.
--
-- Reports "PASS: ..." at the end; any failed check is a severity failure.
--

library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use work.spwpkg.all;

entity spwstream_credit_rules_tb is
    generic (
        SCEN : natural range 0 to 2 := 0
    );
end entity;

architecture sim of spwstream_credit_rules_tb is
    constant TCLK_C          : time := 50 ns;    -- 20 MHz
    constant TBIT_C          : time := 100 ns;   -- 10 Mb/s
    constant FAR_START_C     : time := 7 us;     -- inside ErrorWait
    constant FCT1_C          : time := 21 us;
    constant WRITE_C         : time := 25 us;
    constant EXCESS_C        : time := 29 us;
    constant LINKSTART_DLY_C : time := 2 us;
    -- ErrorReset (6.4 us) plus ErrorWait (12.8 us) after the N-Char is decoded,
    -- measured from the end of the NULL that completes its decoding.
    constant RESTART_MIN_C   : time := 18900 ns;
    constant RESTART_MAX_C   : time := 19100 ns;
    constant ERRCRED_WIN_C   : time := 2 us;
    constant DATA_C          : std_logic_vector(7 downto 0) := x"16";

    signal clk        : std_logic := '0';
    signal rst        : std_logic := '1';
    signal din, sin   : std_logic := '0';
    signal dout, sout : std_logic;
    signal linkstart  : std_logic := '0';
    signal txwrite    : std_logic := '0';
    signal started, connecting, running : std_logic;
    signal errdisc, errpar, erresc, errcred : std_logic;
    signal txrdy, txhalff, tick_out, rxvalid, rxhalff, rxflag : std_logic;
    signal ctrl_out   : std_logic_vector(1 downto 0);
    signal time_out   : std_logic_vector(5 downto 0);
    signal rxdata     : std_logic_vector(7 downto 0);
    signal done       : boolean := false;
    signal t_release  : time := 0 ns;
    signal char_sent  : boolean := false;
    signal t_char     : time := 0 ns;
    signal excess_sent : boolean := false;
    signal run_seen     : boolean := false;
    signal errcred_seen : boolean := false;
    signal left_run     : boolean := false;
    signal start_seen   : boolean := false;
    signal t_start      : time := 0 ns;
begin
    clk <= not clk after TCLK_C / 2;

    dut : entity work.spwstream
        generic map (
            sysfreq   => 20.0e6,
            rximpl    => impl_generic,
            rxchunk   => 1,
            tximpl    => impl_generic)
        port map (
            clk => clk, rxclk => clk, txclk => clk, rst => rst,
            autostart => '0', linkstart => linkstart, linkdis => '0',
            txdivcnt => x"01",
            tick_in => '0', ctrl_in => "00", time_in => "000000",
            txwrite => txwrite, txflag => '0', txdata => x"55", txrdy => txrdy, txhalff => txhalff,
            tick_out => tick_out, ctrl_out => ctrl_out, time_out => time_out,
            rxvalid => rxvalid, rxhalff => rxhalff, rxflag => rxflag, rxdata => rxdata, rxread => '0',
            started => started, connecting => connecting, running => running,
            errdisc => errdisc, errpar => errpar, erresc => erresc, errcred => errcred,
            spw_di => din, spw_si => sin, spw_do => dout, spw_so => sout);

    p_reset : process is
    begin
        wait for 1 us;
        wait until rising_edge(clk);
        rst <= '0';
        t_release <= now;
        wait;
    end process;

    -- Far end: P and C first, then the code or data bits least significant
    -- first; d toggles on a new value, s toggles when the bit repeats.
    p_far_end : process is
        variable d, s : std_logic := '0';
        procedure send (constant bits : in std_logic_vector) is
        begin
            for i in bits'range loop
                if bits(i) = d then
                    s := not s;
                else
                    d := bits(i);
                end if;
                din <= d;
                sin <= s;
                wait for TBIT_C;
            end loop;
        end procedure;
        -- NULL after an FCT or NULL: ESC (P 0, C 1, 1 1) then FCT (P 0, C 1, 0 0)
        constant NULL_C       : std_logic_vector(0 to 7) := "01110100";
        -- NULL after the data character: its parity covers x16's three ones, so P = 1
        constant NULL_AFTER_D : std_logic_vector(0 to 7) := "11110100";
        -- FCT after a NULL or an FCT: P 0, C 1, 0 0
        constant FCT_C        : std_logic_vector(0 to 3) := "0100";
        variable dchar : std_logic_vector(0 to 9);
    begin
        wait until rst = '0';
        wait for FAR_START_C;
        if SCEN = 0 then
            send(NULL_C);
            send(NULL_C);
            -- data character after a NULL: P 1, C 0, then the data LSB first
            dchar(0) := '1';
            dchar(1) := '0';
            for i in 0 to 7 loop
                dchar(2 + i) := DATA_C(i);
            end loop;
            send(dchar);
            -- The receiver decodes the data character on the next parity bit.
            send(NULL_AFTER_D);
            t_char <= now;
            char_sent <= true;
        else
            while now - t_release < FCT1_C loop
                send(NULL_C);
            end loop;
            for i in 1 to 7 loop
                send(FCT_C);
            end loop;
            while now - t_release < EXCESS_C loop
                send(NULL_C);
            end loop;
            assert running = '1'
                report "FAIL: link not in Run before the excess FCT" severity failure;
            excess_sent <= true;
            send(FCT_C);
        end if;
        while not done loop
            send(NULL_C);
        end loop;
        wait;
    end process;

    -- Host: SCEN 0 raises linkstart after the N-Char; SCEN 1 writes one byte.
    p_host : process is
    begin
        if SCEN /= 0 then
            linkstart <= '1';
        end if;
        wait until rst = '0';
        if SCEN = 0 then
            wait until char_sent;
            wait for LINKSTART_DLY_C;
            linkstart <= '1';
        elsif SCEN = 1 then
            wait for WRITE_C;
            wait until rising_edge(clk) and txrdy = '1';
            txwrite <= '1';
            wait until rising_edge(clk);
            txwrite <= '0';
        end if;
        wait;
    end process;

    -- Monitor, sampled at each rising clock edge.
    p_mon : process is
    begin
        wait until rising_edge(clk);
        if rst = '0' and not done then
            if running = '1' then
                run_seen <= true;
            end if;
            if SCEN = 0 then
                assert errcred = '0'
                    report "FAIL: errcred raised during link initialization" severity failure;
                if (started = '1' or connecting = '1' or running = '1') and not start_seen then
                    start_seen <= true;
                    t_start <= now;
                end if;
            else
                assert errcred = '0' or excess_sent
                    report "FAIL: errcred raised before the excess FCT" severity failure;
                if errcred = '1' then
                    errcred_seen <= true;
                end if;
                if errcred_seen and running = '0' then
                    left_run <= true;
                end if;
            end if;
        end if;
    end process;

    p_end : process is
    begin
        if SCEN = 0 then
            wait until char_sent;
            wait for RESTART_MAX_C + 1 us;
            done <= true;
            assert start_seen
                report "FAIL: link never left initialization after linkstart" severity failure;
            assert t_start - t_char >= RESTART_MIN_C and t_start - t_char <= RESTART_MAX_C
                report "FAIL: Started " & time'image(t_start - t_char)
                    & " after the N-Char, expected an initialization restart" severity failure;
            report "PASS: spwstream credit rules SCEN 0: no credit error during initialization; Started "
                & time'image(t_start - t_char) & " after the N-Char";
        else
            wait until excess_sent;
            wait for ERRCRED_WIN_C;
            done <= true;
            assert run_seen report "FAIL: link never reached Run" severity failure;
            assert errcred_seen
                report "FAIL: errcred not raised after the excess FCT" severity failure;
            assert left_run
                report "FAIL: link stayed in Run after the credit error" severity failure;
            report "PASS: spwstream credit rules SCEN " & integer'image(SCEN)
                & ": excess FCT rejected";
        end if;
        wait for 1 us;
        std.env.finish;
        wait;
    end process;
end architecture;
