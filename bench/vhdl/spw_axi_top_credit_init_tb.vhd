--
-- Original author: Mohamed Ghonim (Portland State University), 2026,
-- shared in GitHub issue #7 as a reproduction testbench.
-- Licence: the original author's terms, "use and adapt them freely"
-- (issue #7), not the core's LGPL-2.1-or-later.
-- Adapted by: Leonardo Capossio - bard0 design - hello@bard0.com, 2026
--
-- Self-checking bench: no credit error is reported through the VHDL
-- spw_axi_top while the link initializes (ECSS-E-ST-50-12C 8.9.5a).
--
-- A VHDL port of bench/verilog/spw_axi_top_credit_init_tb.v.
--
-- After reset CONTROL is 0, so the link cycles through ErrorReset, ErrorWait
-- and Ready without starting. The host enables the sticky-error interrupt
-- (IRQ_ENABLE = 1). From 7 us after reset release, inside ErrorWait, the far
-- end sends two NULLs, one data character (x16), then NULLs. Checks:
--   - ERROR stays 0, IRQ_STATUS bit 0 stays 0 and irq never rises;
--   - the N-Char restarts link initialization: with CONTROL.linkstart written
--     2 us later, STATUS shows Started or Connecting one ErrorReset plus one
--     ErrorWait after the N-Char, not at the end of the original ErrorWait
--     (which also shows that the N-Char was received). The bench uses no
--     VHDL-2008 external names to probe the receiver: GHDL 4.1 (Ubuntu 24.04,
--     the CI simulator) elaborates them, then the run aborts with no output.
--
-- Reports "PASS: ..." at the end; any failed check is a severity failure.
--

library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use work.spwpkg.all;

entity spw_axi_top_credit_init_tb is
end entity;

architecture sim of spw_axi_top_credit_init_tb is
    constant TCLK_C          : time := 50 ns;    -- 20 MHz
    constant TBIT_C          : time := 100 ns;   -- 10 Mb/s
    constant FAR_START_C     : time := 7 us;     -- inside ErrorWait
    constant LINKSTART_DLY_C : time := 2 us;
    -- ErrorReset plus ErrorWait after the N-Char, measured from the end of the
    -- NULL that completes its decoding; widened by the STATUS polling period.
    constant RESTART_MIN_C   : time := 18900 ns;
    constant RESTART_MAX_C   : time := 19500 ns;
    constant DATA_C          : std_logic_vector(7 downto 0) := x"16";

    constant A_CONTROL    : std_logic_vector(7 downto 0) := x"08";
    constant A_STATUS     : std_logic_vector(7 downto 0) := x"0C";
    constant A_ERROR      : std_logic_vector(7 downto 0) := x"1C";
    constant A_IRQ_ENABLE : std_logic_vector(7 downto 0) := x"20";
    constant A_IRQ_STATUS : std_logic_vector(7 downto 0) := x"24";

    signal clk        : std_logic := '0';
    signal rst        : std_logic := '1';
    signal din, sin   : std_logic := '0';
    signal dout, sout : std_logic;
    signal irq        : std_logic;

    signal awaddr, araddr : std_logic_vector(7 downto 0) := (others => '0');
    signal awvalid, wvalid, bready, arvalid, rready : std_logic := '0';
    signal wdata      : std_logic_vector(31 downto 0) := (others => '0');
    signal wstrb      : std_logic_vector(3 downto 0) := (others => '0');
    signal awready, wready, bvalid, arready, rvalid : std_logic;
    signal bresp, rresp : std_logic_vector(1 downto 0);
    signal rdata      : std_logic_vector(31 downto 0);
    signal s_axis_tready, m_axis_tvalid, m_axis_tlast : std_logic;
    signal m_axis_tdata : std_logic_vector(7 downto 0);
    signal m_axis_tuser : std_logic_vector(0 downto 0);

    signal done       : boolean := false;
    signal char_sent  : boolean := false;
    signal t_char     : time := 0 ns;
begin
    clk <= not clk after TCLK_C / 2;

    dut : entity work.spw_axi_top
        generic map (
            sysfreq => 20.0e6,
            rximpl  => impl_generic,
            rxchunk => 1,
            tximpl  => impl_generic)
        port map (
            clk => clk, rxclk => clk, txclk => clk, rst => rst,
            s_axi_awaddr => awaddr, s_axi_awvalid => awvalid, s_axi_awready => awready,
            s_axi_wdata => wdata, s_axi_wstrb => wstrb, s_axi_wvalid => wvalid, s_axi_wready => wready,
            s_axi_bresp => bresp, s_axi_bvalid => bvalid, s_axi_bready => bready,
            s_axi_araddr => araddr, s_axi_arvalid => arvalid, s_axi_arready => arready,
            s_axi_rdata => rdata, s_axi_rresp => rresp, s_axi_rvalid => rvalid, s_axi_rready => rready,
            s_axis_tdata => x"00", s_axis_tvalid => '0', s_axis_tready => s_axis_tready,
            s_axis_tlast => '0', s_axis_tuser => "0",
            m_axis_tdata => m_axis_tdata, m_axis_tvalid => m_axis_tvalid, m_axis_tready => '1',
            m_axis_tlast => m_axis_tlast, m_axis_tuser => m_axis_tuser,
            irq => irq,
            spw_di => din, spw_si => sin, spw_do => dout, spw_so => sout);

    p_reset : process is
    begin
        wait for 1 us;
        wait until rising_edge(clk);
        rst <= '0';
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
        variable dchar : std_logic_vector(0 to 9);
    begin
        wait until rst = '0';
        wait for FAR_START_C;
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
        while not done loop
            send(NULL_C);
        end loop;
        wait;
    end process;

    -- irq must never rise.
    p_mon : process is
    begin
        wait until rising_edge(clk);
        if rst = '0' and not done then
            assert irq = '0'
                report "FAIL: irq raised during link initialization" severity failure;
        end if;
    end process;

    -- Host. The AXI-Lite master drives on the falling edge and samples on the
    -- rising edge.
    p_host : process is
        variable v       : std_logic_vector(31 downto 0);
        variable t_start : time;

        procedure axi_write (constant a : in std_logic_vector(7 downto 0);
                             constant val : in std_logic_vector(31 downto 0)) is
            variable aw_done, w_done : boolean := false;
        begin
            wait until falling_edge(clk);
            awaddr <= a; awvalid <= '1'; wdata <= val; wstrb <= x"F"; wvalid <= '1'; bready <= '1';
            while not (aw_done and w_done) loop
                wait until rising_edge(clk);
                if awready = '1' then aw_done := true; end if;
                if wready = '1' then w_done := true; end if;
                wait until falling_edge(clk);
                if aw_done then awvalid <= '0'; end if;
                if w_done then wvalid <= '0'; end if;
            end loop;
            while bvalid /= '1' loop
                wait until rising_edge(clk);
            end loop;
            assert bresp = "00" report "FAIL: AXI write returned an error response" severity failure;
            wait until falling_edge(clk);
            bready <= '0';
        end procedure;

        procedure axi_read (constant a : in std_logic_vector(7 downto 0);
                            variable val : out std_logic_vector(31 downto 0)) is
        begin
            wait until falling_edge(clk);
            araddr <= a; arvalid <= '1'; rready <= '1';
            wait until rising_edge(clk);
            while arready /= '1' loop
                wait until rising_edge(clk);
            end loop;
            wait until falling_edge(clk);
            arvalid <= '0';
            while rvalid /= '1' loop
                wait until rising_edge(clk);
            end loop;
            assert rresp = "00" report "FAIL: AXI read returned an error response" severity failure;
            val := rdata;
            wait until falling_edge(clk);
            rready <= '0';
        end procedure;
    begin
        wait until rst = '0';
        wait for 200 ns;
        axi_write(A_IRQ_ENABLE, x"00000001");
        axi_read(A_CONTROL, v);
        assert v = x"00000000" report "FAIL: CONTROL not 0 after reset" severity failure;
        axi_read(A_ERROR, v);
        assert v = x"00000000" report "FAIL: ERROR not 0 before the far end starts" severity failure;

        wait until char_sent;
        wait for LINKSTART_DLY_C;
        axi_read(A_STATUS, v);
        assert v(2 downto 0) = "000"
            report "FAIL: link left initialization without linkstart" severity failure;
        axi_read(A_ERROR, v);
        assert v = x"00000000"
            report "FAIL: ERROR set by an N-Char during initialization" severity failure;
        axi_read(A_IRQ_STATUS, v);
        assert v(0) = '0'
            report "FAIL: sticky-error interrupt pending in IRQ_STATUS" severity failure;

        -- Start the link and time the first Started/Connecting state.
        axi_write(A_CONTROL, x"00000004");
        v := (others => '0');
        while v(1 downto 0) = "00" and now - t_char <= RESTART_MAX_C + 1 us loop
            axi_read(A_STATUS, v);
        end loop;
        t_start := now;
        assert v(1 downto 0) /= "00"
            report "FAIL: link never left initialization after linkstart" severity failure;
        assert t_start - t_char >= RESTART_MIN_C and t_start - t_char <= RESTART_MAX_C
            report "FAIL: STATUS showed Started/Connecting " & time'image(t_start - t_char)
                & " after the N-Char, expected an initialization restart" severity failure;
        axi_read(A_ERROR, v);
        assert v = x"00000000" report "FAIL: ERROR not 0 after linkstart" severity failure;
        done <= true;
        report "PASS: spw_axi_top credit init: ERROR = 0, irq low; Started/Connecting seen "
            & time'image(t_start - t_char) & " after the N-Char";
        wait for 1 us;
        std.env.finish;
        wait;
    end process;
end architecture;
