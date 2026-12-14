--
-- SPDX-License-Identifier: LGPL-2.1-or-later
-- Copyright (C) 2026 Leonardo Capossio - bard0 design
-- Author: Leonardo Capossio - bard0 design - hello@bard0.com
--
-- Simulation-only AXI4-Lite handshake staller (VHDL mirror of
-- tb/axil_stall_shim.v), placed between the loopback engine (master) and
-- spw_axi_top (slave). Each channel withholds its handshake for a fixed number
-- of cycles after VALID rises: AR, AW and B wait STALL cycles, W and R wait
-- STALL+1, so the channels fall out of step. A stalled channel keeps READY
-- (and, toward the master, R/B VALID) low, which is legal slave behaviour, so
-- a compliant master must keep its request stable until the handshake.
-- STALL = 0 is a plain pass-through.
--
-- Error injection (one-shot): with ERR_RD_ADDR >= 0, the (ERR_SKIP+1)-th read
-- of that core address since reset is answered SLVERR with RDATA poisoned to
-- 0xDEADBEEF; with ERR_WR_ADDR >= 0, the (ERR_SKIP+1)-th write to that address
-- gets BRESP SLVERR (the write still reaches the core). Every other response
-- passes through, so a soft reset after the fault sees a healthy core.
--

library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity axil_stall_shim is
    generic (
        STALL:       natural := 0;
        ERR_RD_ADDR: integer := -1;  -- core read address to fail once (-1: none)
        ERR_WR_ADDR: integer := -1;  -- core write address to fail once (-1: none)
        ERR_SKIP:    natural := 0    -- matching transfers to pass before the fault
    );
    port (
        clk:       in  std_logic;
        rst:       in  std_logic;
        -- master side (engine)
        m_awaddr:  in  std_logic_vector(7 downto 0);
        m_awvalid: in  std_logic;
        m_awready: out std_logic;
        m_wdata:   in  std_logic_vector(31 downto 0);
        m_wstrb:   in  std_logic_vector(3 downto 0);
        m_wvalid:  in  std_logic;
        m_wready:  out std_logic;
        m_bresp:   out std_logic_vector(1 downto 0);
        m_bvalid:  out std_logic;
        m_bready:  in  std_logic;
        m_araddr:  in  std_logic_vector(7 downto 0);
        m_arvalid: in  std_logic;
        m_arready: out std_logic;
        m_rdata:   out std_logic_vector(31 downto 0);
        m_rresp:   out std_logic_vector(1 downto 0);
        m_rvalid:  out std_logic;
        m_rready:  in  std_logic;
        -- slave side (spw_axi_top)
        s_awaddr:  out std_logic_vector(7 downto 0);
        s_awvalid: out std_logic;
        s_awready: in  std_logic;
        s_wdata:   out std_logic_vector(31 downto 0);
        s_wstrb:   out std_logic_vector(3 downto 0);
        s_wvalid:  out std_logic;
        s_wready:  in  std_logic;
        s_bresp:   in  std_logic_vector(1 downto 0);
        s_bvalid:  in  std_logic;
        s_bready:  out std_logic;
        s_araddr:  out std_logic_vector(7 downto 0);
        s_arvalid: out std_logic;
        s_arready: in  std_logic;
        s_rdata:   in  std_logic_vector(31 downto 0);
        s_rresp:   in  std_logic_vector(1 downto 0);
        s_rvalid:  in  std_logic;
        s_rready:  out std_logic
    );
end entity axil_stall_shim;

architecture sim of axil_stall_shim is

    function lag(base: natural; extra: natural) return natural is
    begin
        if base = 0 then
            return 0;
        end if;
        return base + extra;
    end function;

    constant N_AW: natural := STALL;
    constant N_W:  natural := lag(STALL, 1);
    constant N_B:  natural := STALL;
    constant N_AR: natural := STALL;
    constant N_R:  natural := lag(STALL, 1);

    signal aw_cnt, w_cnt, b_cnt, ar_cnt, r_cnt: natural range 0 to 255;
    signal aw_open, w_open, b_open, ar_open, r_open: std_logic;
    signal m_awready_i, m_wready_i, m_bvalid_i, m_arready_i, m_rvalid_i: std_logic;

    -- Error injection: address of the transfer in flight, and how many
    -- matching transfers have completed (saturates once the fault is spent).
    signal ar_q, aw_q: std_logic_vector(7 downto 0);
    signal rd_seen, wr_seen: natural range 0 to 65535;
    signal rd_match, wr_match, rd_hit, wr_hit: std_logic;

begin

    aw_open <= '1' when aw_cnt >= N_AW else '0';
    w_open  <= '1' when w_cnt  >= N_W  else '0';
    b_open  <= '1' when b_cnt  >= N_B  else '0';
    ar_open <= '1' when ar_cnt >= N_AR else '0';
    r_open  <= '1' when r_cnt  >= N_R  else '0';

    s_awaddr    <= m_awaddr;
    s_awvalid   <= m_awvalid and aw_open;
    m_awready_i <= s_awready and aw_open;
    s_wdata     <= m_wdata;
    s_wstrb     <= m_wstrb;
    s_wvalid    <= m_wvalid and w_open;
    m_wready_i  <= s_wready and w_open;
    m_bresp     <= "10" when wr_hit = '1' else s_bresp;
    m_bvalid_i  <= s_bvalid and b_open;
    s_bready    <= m_bready and b_open;
    s_araddr    <= m_araddr;
    s_arvalid   <= m_arvalid and ar_open;
    m_arready_i <= s_arready and ar_open;
    m_rdata     <= x"DEADBEEF" when rd_hit = '1' else s_rdata;
    m_rresp     <= "10" when rd_hit = '1' else s_rresp;

    rd_match <= '1' when ERR_RD_ADDR >= 0 and to_integer(unsigned(ar_q)) = ERR_RD_ADDR else '0';
    wr_match <= '1' when ERR_WR_ADDR >= 0 and to_integer(unsigned(aw_q)) = ERR_WR_ADDR else '0';
    rd_hit   <= '1' when rd_match = '1' and rd_seen = ERR_SKIP else '0';
    wr_hit   <= '1' when wr_match = '1' and wr_seen = ERR_SKIP else '0';
    m_rvalid_i  <= s_rvalid and r_open;
    s_rready    <= m_rready and r_open;

    m_awready <= m_awready_i;
    m_wready  <= m_wready_i;
    m_bvalid  <= m_bvalid_i;
    m_arready <= m_arready_i;
    m_rvalid  <= m_rvalid_i;

    -- A channel's counter runs while its VALID waits and clears on the handshake.
    process (clk) is
    begin
        if rising_edge(clk) then
            if rst = '1' then
                aw_cnt <= 0; w_cnt <= 0; b_cnt <= 0; ar_cnt <= 0; r_cnt <= 0;
                ar_q <= (others => '0'); aw_q <= (others => '0');
                rd_seen <= 0; wr_seen <= 0;
            else
                if m_arvalid = '1' and m_arready_i = '1' then ar_q <= m_araddr; end if;
                if m_awvalid = '1' and m_awready_i = '1' then aw_q <= m_awaddr; end if;
                if m_rvalid_i = '1' and m_rready = '1' and rd_match = '1' and
                   rd_seen <= ERR_SKIP then
                    rd_seen <= rd_seen + 1;
                end if;
                if m_bvalid_i = '1' and m_bready = '1' and wr_match = '1' and
                   wr_seen <= ERR_SKIP then
                    wr_seen <= wr_seen + 1;
                end if;
                if m_awvalid = '1' and m_awready_i = '1' then
                    aw_cnt <= 0;
                elsif m_awvalid = '1' and aw_open = '0' then
                    aw_cnt <= aw_cnt + 1;
                end if;
                if m_wvalid = '1' and m_wready_i = '1' then
                    w_cnt <= 0;
                elsif m_wvalid = '1' and w_open = '0' then
                    w_cnt <= w_cnt + 1;
                end if;
                if m_bvalid_i = '1' and m_bready = '1' then
                    b_cnt <= 0;
                elsif s_bvalid = '1' and b_open = '0' then
                    b_cnt <= b_cnt + 1;
                end if;
                if m_arvalid = '1' and m_arready_i = '1' then
                    ar_cnt <= 0;
                elsif m_arvalid = '1' and ar_open = '0' then
                    ar_cnt <= ar_cnt + 1;
                end if;
                if m_rvalid_i = '1' and m_rready = '1' then
                    r_cnt <= 0;
                elsif s_rvalid = '1' and r_open = '0' then
                    r_cnt <= r_cnt + 1;
                end if;
            end if;
        end if;
    end process;

end architecture sim;
