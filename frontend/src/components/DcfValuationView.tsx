'use client';

import React, { useState, useEffect, useRef } from 'react';
import { 
  Calculator, 
  RotateCcw, 
  TrendingUp, 
  TrendingDown, 
  Layers, 
  Sliders, 
  AlertTriangle, 
  Info,
  CheckCircle2,
  RefreshCw,
  Building2,
  FileSpreadsheet
} from 'lucide-react';
import { API_BASE } from '@/lib/api';
import { cachedFetchJson, peekCachedJson } from '@/lib/dataCache';
import { exportCompanyExcelModel } from '@/lib/exportExcel';
import { 
  formatFinancialValue, 
  formatPerShare, 
  formatPercent, 
  normalizeExchange 
} from '@/lib/formatters';

interface ProjectedPeriod {
  year: number;
  fiscal_year_label: string;
  projected_fcf: number;
  discount_factor: number;
  pv_fcf: number;
  growth_rate?: number | null;
  book_equity_open?: number | null;
  book_equity_close?: number | null;
  roe_pct?: number | null;
  net_income?: number | null;
}

interface SensitivityMatrix {
  wacc_rates: number[];
  terminal_growth_rates: number[];
  matrix: (number | null)[][];
  col_axis_type?: string;
}

interface DCFData {
  symbol: string;
  company_name: string;
  currency: string;
  current_price: number;
  intrinsic_value: number;
  upside_downside_pct: number;
  enterprise_value: number;
  equity_value: number;
  pv_cash_flows: number;
  pv_terminal_value: number;
  terminal_value: number;
  net_debt: number;
  shares_outstanding: number;
  fcf_base: number;
  fcf_estimated: boolean;
  growth_rate: number;
  historical_cagr: number;
  wacc: number;
  terminal_growth_rate: number;
  projection_years: number;
  projected_periods: ProjectedPeriod[];
  sensitivity_matrix: SensitivityMatrix;
  valuation_model?: string;
  cost_of_equity?: number | null;
  cost_of_debt?: number | null;
  beta_used?: number | null;
  book_equity_base?: number | null;
  roe_assumed?: number | null;
  total_debt?: number | null;
  cash_and_investments?: number | null;
  short_term_investments?: number | null;
  lease_liabilities?: number | null;
  beta_source?: string | null;
  rf_rate?: number | null;
  erp?: number | null;
  terminal_roe?: number | null;
  payout_ratio?: number | null;
  turnaround_mode?: boolean;
  turnaround_note?: string | null;
  stage1_years?: number | null;
}

interface DcfValuationViewProps {
  ticker: string;
  onSelectTicker?: (ticker: string) => void;
}

export const DcfValuationView: React.FC<DcfValuationViewProps> = ({
  ticker,
  onSelectTicker,
}) => {
  const [data, setData] = useState<DCFData | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [calculating, setCalculating] = useState<boolean>(false);
  const [downloadingExcel, setDownloadingExcel] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  // Sliders state (in percentage terms: e.g. 10.0 for 10%, 11.5 for 11.5%)
  const [fcfGrowthPct, setFcfGrowthPct] = useState<number>(10.0);
  const [waccPct, setWaccPct] = useState<number>(11.5);
  const [terminalGrowthPct, setTerminalGrowthPct] = useState<number>(5.5);
  const [projectionYears, setProjectionYears] = useState<number>(10);
  const [terminalRoePct, setTerminalRoePct] = useState<number>(14.5);
  const [payoutRatioPct, setPayoutRatioPct] = useState<number>(20.0);

  const initialLoadedRef = useRef<boolean>(false);
  const lastPayloadRef = useRef<string>('');
  const abortControllerRef = useRef<AbortController | null>(null);

  const sym = ticker || 'ASIANPAINT.NS';

  // 1. Initial Load of Auto-seeded Defaults (with shared client cache)
  const loadDcfData = async (customPayload?: Record<string, any>) => {
    const defaultDcfUrl = `${API_BASE}/companies/${encodeURIComponent(sym)}/dcf`;
    const cachedHit = !customPayload ? peekCachedJson<DCFData>(defaultDcfUrl) : null;

    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
    }
    const controller = new AbortController();
    abortControllerRef.current = controller;

    let timeoutId: ReturnType<typeof setTimeout> | null = null;
    if (customPayload) {
      setCalculating(true);
      timeoutId = setTimeout(() => controller.abort(), 20000);
    } else if (!cachedHit) {
      setLoading(true);
    }
    setError(null);

    try {
      let resData: DCFData;
      if (!customPayload) {
        resData = cachedHit ?? (await cachedFetchJson<DCFData>(defaultDcfUrl, { timeoutMs: 20000 }));
      } else {
        const res = await fetch(defaultDcfUrl, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(customPayload),
          signal: controller.signal,
        });

        if (!res.ok) {
          const errJson = await res.json().catch(() => ({}));
          throw new Error(errJson.detail || `Server error: ${res.statusText}`);
        }

        resData = await res.json();
      }
      if (abortControllerRef.current !== controller) return;
      setData(resData);

      // Sync slider states from response
      const gPct = Math.round(resData.growth_rate * 1000) / 10;
      const wPct = Math.round(resData.wacc * 1000) / 10;
      const tPct = Math.round(resData.terminal_growth_rate * 1000) / 10;
      const isBankRes = resData.valuation_model === 'EXCESS_RETURN_BANK';
      const pYears = resData.projection_years || (isBankRes ? 5 : 10);
      const tRoePct = Math.round(((resData.terminal_roe ?? resData.roe_assumed ?? 0.14) * 1000)) / 10;
      const payPct = Math.round(((resData.payout_ratio ?? 0.2) * 1000)) / 10;

      setFcfGrowthPct(gPct);
      setWaccPct(wPct);
      setTerminalGrowthPct(tPct);
      setProjectionYears(pYears);
      setTerminalRoePct(tRoePct);
      setPayoutRatioPct(payPct);

      lastPayloadRef.current = JSON.stringify(
        isBankRes
          ? {
              terminal_roe: tRoePct / 100.0,
              payout_ratio: payPct / 100.0,
              wacc: wPct / 100.0,
              terminal_growth_rate: tPct / 100.0,
              projection_years: pYears,
            }
          : {
              growth_rate: gPct / 100.0,
              wacc: wPct / 100.0,
              terminal_growth_rate: tPct / 100.0,
              projection_years: pYears,
            }
      );
      initialLoadedRef.current = true;
    } catch (err: any) {
      if (err.name === 'AbortError') {
        if (abortControllerRef.current === controller) {
          setError('Valuation engine request timed out (20s). Click retry to recalculate.');
        }
        return;
      }
      setError(err.message || 'Failed to calculate DCF model');
    } finally {
      if (timeoutId) clearTimeout(timeoutId);
      if (abortControllerRef.current === controller) {
        setLoading(false);
        setCalculating(false);
      }
    }
  };

  useEffect(() => {
    initialLoadedRef.current = false;
    lastPayloadRef.current = '';
    loadDcfData();

    return () => {
      abortControllerRef.current?.abort();
    };
  }, [sym]);

  // Validation
  const spread = Math.round((waccPct - terminalGrowthPct) * 100) / 100;
  const isSpreadInvalid = spread < 1.5;

  const buildPayload = () => {
    if (data?.valuation_model === 'EXCESS_RETURN_BANK') {
      return {
        terminal_roe: terminalRoePct / 100.0,
        payout_ratio: payoutRatioPct / 100.0,
        wacc: waccPct / 100.0,
        terminal_growth_rate: terminalGrowthPct / 100.0,
        projection_years: projectionYears,
      };
    }
    return {
      growth_rate: fcfGrowthPct / 100.0,
      wacc: waccPct / 100.0,
      terminal_growth_rate: terminalGrowthPct / 100.0,
      projection_years: projectionYears,
    };
  };

  // 400ms Debounced Auto-Recalculation when any slider moves
  useEffect(() => {
    if (!initialLoadedRef.current || isSpreadInvalid) return;

    const payload = buildPayload();
    const payloadStr = JSON.stringify(payload);
    if (payloadStr === lastPayloadRef.current) return;

    const timer = setTimeout(() => {
      lastPayloadRef.current = payloadStr;
      loadDcfData(payload);
    }, 400);

    return () => clearTimeout(timer);
  }, [fcfGrowthPct, waccPct, terminalGrowthPct, projectionYears, terminalRoePct, payoutRatioPct, isSpreadInvalid]);

  // Handle Recalculate with Slider Values
  const handleRecalculate = () => {
    if (isSpreadInvalid) return;
    const payload = buildPayload();
    lastPayloadRef.current = JSON.stringify(payload);
    loadDcfData(payload);
  };

  // Reset Defaults
  const handleReset = () => {
    lastPayloadRef.current = '';
    loadDcfData({});
  };

  // Download Institutional Excel Model with Current Sliders
  const handleDownloadExcel = async () => {
    if (downloadingExcel) return;
    setDownloadingExcel(true);
    try {
      await exportCompanyExcelModel(sym, {
        fcf_growth: fcfGrowthPct,
        wacc: waccPct,
        terminal_growth: terminalGrowthPct,
        projection_years: projectionYears,
      });
    } catch (err: any) {
      console.error('Error exporting DCF Excel model:', err);
      alert(`Could not export Excel model: ${err.message}`);
    } finally {
      setDownloadingExcel(false);
    }
  };

  if (loading && !data) {
    return (
      <div className="bg-[#11141B] border border-white/[0.08] rounded-xl p-12 text-center text-slate-400">
        <RefreshCw className="h-8 w-8 text-gold-accent animate-spin mx-auto mb-3" />
        <p className="text-sm font-medium text-slate-200">Computing Multi-Year DCF Projections...</p>
        <p className="text-xs text-slate-500 mt-1">Seeding deterministic FCF, WACC, and Sensitivity Matrix for {sym}</p>
      </div>
    );
  }

  if (error && !data) {
    const isCold = error.toLowerCase().includes('failed to fetch') || error.toLowerCase().includes('network');
    return (
      <div className="bg-[#11141B] border border-white/[0.08] rounded-xl p-8 text-center shadow-lg">
        <div className={`h-12 w-12 rounded-full ${isCold ? 'bg-amber-500/10 text-amber-400' : 'bg-rose-500/10 text-rose-400'} flex items-center justify-center mx-auto mb-3`}>
          {isCold ? <RefreshCw className="h-6 w-6 animate-spin" /> : <AlertTriangle className="h-6 w-6" />}
        </div>
        <h3 className="text-base font-semibold text-white">
          {isCold ? 'Connecting to Valuation Engine...' : 'DCF Calculation Unavailable'}
        </h3>
        <p className="text-xs text-slate-300 mt-1 max-w-md mx-auto leading-relaxed">
          {isCold ? 'The live market server on Render may be waking up from standby. Click retry to connect.' : error}
        </p>
        <button
          onClick={() => loadDcfData({})}
          className="mt-4 px-4 py-2 rounded-lg bg-[#161A23] hover:bg-[#1E2430] text-xs font-medium text-gold-400 hover:text-white border border-gold-500/30 shadow-md"
        >
          Retry Calculation
        </button>
      </div>
    );
  }

  if (!data) return null;

  const isUndervalued = data.upside_downside_pct >= 10.0;
  const isOvervalued = data.upside_downside_pct <= -10.0;
  const stanceLabel = isUndervalued ? 'UNDERVALUED' : isOvervalued ? 'OVERVALUED' : 'FAIRLY VALUED';
  const stanceBadgeClass = isUndervalued
    ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30'
    : isOvervalued
    ? 'bg-rose-500/10 text-rose-400 border-rose-500/30'
    : 'bg-amber-500/10 text-amber-400 border-amber-500/30';

  const maxFcf = Math.max(...data.projected_periods.map((p) => Math.abs(p.projected_fcf)), 1);
  const isBankModel = data.valuation_model === 'EXCESS_RETURN_BANK';
  const isTurnaroundMatrix =
    isBankModel &&
    (data.sensitivity_matrix.col_axis_type === 'terminal_roe' ||
      Boolean(data.turnaround_mode) ||
      data.pv_terminal_value === 0);

  // Use backend matrix when it already matches turnaround col_axis_type, else compute Ke x Terminal ROE dynamically
  const effectiveSensitivity: SensitivityMatrix = (() => {
    if (!isTurnaroundMatrix || data.sensitivity_matrix.col_axis_type === 'terminal_roe') {
      return data.sensitivity_matrix;
    }
    const bv0 = data.book_equity_base ?? 0;
    const roeStart = data.roe_assumed ?? 0.08;
    const baseTermRoe = data.terminal_roe ?? Math.min(data.wacc, Math.max(roeStart + 0.04, 0.115));
    const payout = data.payout_ratio ?? 0.0;
    const yrs = Math.max(5, data.projection_years || 5);
    const tg = data.terminal_growth_rate || 0.06;
    const safeShares = data.shares_outstanding > 0 ? data.shares_outstanding : 1;
    const keRows = data.sensitivity_matrix.wacc_rates;
    const colRates = [-0.02, -0.01, 0, 0.01, 0.02].map((d) =>
      Math.round(Math.max(0.02, Math.min(0.3, baseTermRoe + d)) * 10000) / 10000
    );
    const mat = keRows.map((ke) =>
      colRates.map((tRoe) => {
        if (ke < tg + 0.015 - 1e-6) return null;
        let bv = bv0;
        let pvEr = 0;
        for (let t = 1; t <= yrs; t++) {
          const roeT = roeStart + (tRoe - roeStart) * (t / yrs);
          const niT = bv * roeT;
          const erT = bv * (roeT - ke);
          pvEr += erT / Math.pow(1 + ke, t);
          bv += niT * (1 - payout);
        }
        const tv = tRoe <= ke + 1e-6 ? 0 : (bv * (tRoe - ke) * (1 + tg)) / (ke - tg);
        const eq = Math.max(0.01, bv0 + pvEr + tv / Math.pow(1 + ke, yrs));
        return Math.max(0.01, Math.round((eq / safeShares) * 100) / 100);
      })
    );
    return {
      wacc_rates: keRows,
      terminal_growth_rates: colRates,
      matrix: mat,
      col_axis_type: 'terminal_roe',
    };
  })();

  const fmtCompact = (val: number | null | undefined) =>
    formatFinancialValue(val, data.currency, { compact: true });
  const betaSourceShort =
    data.beta_source === 'regression'
      ? 'Reg'
      : data.beta_source === 'sector_fallback'
      ? 'Sector'
      : 'Quote';

  return (
    <div className="space-y-6">
      {/* 1. Header Banner */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 bg-[#11141B] border border-white/[0.08] rounded-xl p-5 shadow-sm">
        <div className="flex items-center gap-3">
          <div className="p-2.5 rounded-lg bg-gold-500/10 border border-gold-500/30 text-gold-accent">
            <Calculator className="h-6 w-6" />
          </div>
          <div>
            <div className="flex items-center gap-2 flex-wrap">
              <h1 className="text-xl font-bold text-white tracking-tight">
                {data.company_name}
              </h1>
              <span className="px-2 py-0.5 rounded text-[11px] font-semibold bg-[#161A23] text-gold-400 border border-gold-500/25 whitespace-nowrap">
                {data.symbol}
              </span>
              <span className="px-2 py-0.5 rounded text-[11px] font-medium bg-[#161A23] text-slate-300 border border-white/[0.08] whitespace-nowrap">
                {normalizeExchange('', data.symbol)}
              </span>
              <span className={`px-2 py-0.5 rounded text-[10px] font-semibold border whitespace-nowrap ${isBankModel ? 'bg-sky-500/10 text-sky-300 border-sky-500/30' : 'bg-emerald-500/10 text-emerald-300 border-emerald-500/30'}`}>
                {isBankModel ? 'BFSI Excess Return Model' : 'CAPM FCFF Model'}
              </span>
              {data.beta_used != null && (
                <span className="px-2.5 py-0.5 rounded text-[10px] font-mono tabular-nums bg-[#161A23] text-slate-200 border border-white/[0.08] whitespace-nowrap">
                  CAPM: Rf {((data.rf_rate ?? 0.068) * 100).toFixed(1)}% + β {data.beta_used.toFixed(2)} ({betaSourceShort}) × {((data.erp ?? 0.055) * 100).toFixed(1)}% • {isBankModel ? 'Ke' : 'WACC'} {(data.wacc * 100).toFixed(1)}%
                </span>
              )}
            </div>
            <p className="text-xs text-slate-400 mt-0.5">
              Deterministic Institutional Discounted Cash Flow (DCF) & Sensitivity Model
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2.5 self-start sm:self-auto flex-shrink-0">
          <button
            onClick={handleDownloadExcel}
            disabled={downloadingExcel || calculating}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-emerald-500/10 hover:bg-emerald-500/20 text-emerald-400 hover:text-emerald-300 border border-emerald-500/30 text-xs font-semibold shadow-sm transition-all disabled:opacity-50 whitespace-nowrap"
            title="Download multi-tab institutional Excel model (.xlsx) with current DCF slider assumptions"
          >
            {downloadingExcel ? (
              <>
                <RefreshCw className="h-3.5 w-3.5 animate-spin text-emerald-400 shrink-0" />
                <span>Exporting Excel...</span>
              </>
            ) : (
              <>
                <FileSpreadsheet className="h-3.5 w-3.5 text-emerald-400 shrink-0" />
                <span>Export Excel Model (.xlsx)</span>
              </>
            )}
          </button>
          <button
            onClick={handleReset}
            disabled={calculating}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[#161A23] hover:bg-[#1E2430] text-slate-200 hover:text-white border border-white/[0.10] text-xs font-medium transition-colors whitespace-nowrap"
          >
            <RotateCcw className="h-3.5 w-3.5 shrink-0" />
            <span>Reset Defaults</span>
          </button>
          <button
            onClick={handleRecalculate}
            disabled={calculating || isSpreadInvalid}
            className="flex items-center gap-1.5 px-4 py-1.5 rounded-lg bg-gradient-to-r from-gold-500 to-gold-accent text-navy-950 font-semibold text-xs shadow-sm hover:brightness-110 transition-all disabled:opacity-50 whitespace-nowrap"
          >
            {calculating ? (
              <RefreshCw className="h-3.5 w-3.5 animate-spin shrink-0" />
            ) : (
              <TrendingUp className="h-3.5 w-3.5 shrink-0" />
            )}
            <span>{calculating ? 'Calculating...' : 'Recalculate DCF'}</span>
          </button>
        </div>
      </div>

      {/* 2. Intrinsic Value vs Market Price Hero Card */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
        <div className="lg:col-span-2 bg-gradient-to-br from-[#11141B] to-[#0C0E14] border border-white/[0.08] rounded-xl p-6 relative overflow-hidden shadow-md">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 pb-5 border-b border-white/[0.07]">
            <div>
              <span className="text-[11px] font-semibold text-slate-400 uppercase tracking-wider">
                Model-Derived Intrinsic Value
              </span>
              <div className="flex items-baseline gap-3 mt-1">
                <span className="text-3xl sm:text-4xl font-extrabold text-white tracking-tight tabular-nums whitespace-nowrap">
                  {formatPerShare(data.intrinsic_value, data.currency)}
                </span>
                <span className={`px-2.5 py-1 rounded-full text-xs font-bold border whitespace-nowrap ${stanceBadgeClass}`}>
                  {stanceLabel}
                </span>
              </div>
            </div>

            <div className="sm:text-right">
              <span className="text-[11px] font-medium text-slate-400 uppercase tracking-wider">
                Current Market Price
              </span>
              <div className="text-2xl font-bold text-slate-100 mt-1 tabular-nums whitespace-nowrap">
                {formatPerShare(data.current_price, data.currency)}
              </div>
              <div className="flex sm:justify-end items-center gap-1 mt-0.5">
                {data.upside_downside_pct >= 0 ? (
                  <TrendingUp className="h-3.5 w-3.5 text-emerald-400" />
                ) : (
                  <TrendingDown className="h-3.5 w-3.5 text-rose-400" />
                )}
                <span
                  className={`text-xs font-semibold tabular-nums whitespace-nowrap ${
                    data.upside_downside_pct >= 0 ? 'text-emerald-400' : 'text-rose-400'
                  }`}
                >
                  {data.upside_downside_pct >= 0 ? '+' : ''}
                  {data.upside_downside_pct.toFixed(2)}% implied {data.upside_downside_pct >= 0 ? 'upside' : 'downside'}
                </span>
              </div>
            </div>
          </div>

          {/* Quick Metrics Strip */}
          {isBankModel ? (
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-4 pt-5">
              <div>
                <span className="text-[10px] uppercase font-semibold text-slate-400">Common Book Equity Base</span>
                <div className="text-sm font-bold text-slate-100 mt-0.5 tabular-nums whitespace-nowrap">
                  {fmtCompact(data.book_equity_base ?? data.enterprise_value)}
                </div>
              </div>
              <div>
                <span className="text-[10px] uppercase font-semibold text-slate-400">Equity Value</span>
                <div className="text-sm font-bold text-slate-100 mt-0.5 tabular-nums whitespace-nowrap">
                  {fmtCompact(data.equity_value)}
                </div>
              </div>
              <div>
                <span className="text-[10px] uppercase font-semibold text-slate-400">Diluted Shares</span>
                <div className="text-sm font-bold text-slate-100 mt-0.5 tabular-nums whitespace-nowrap">
                  {data.shares_outstanding > 0
                    ? data.currency === 'INR'
                      ? `${(data.shares_outstanding / 1e7).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} Cr`
                      : `${(data.shares_outstanding / 1e6).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} M`
                    : '—'}
                </div>
              </div>
            </div>
          ) : (
            <div className="grid grid-cols-2 sm:grid-cols-5 gap-4 pt-5">
              <div>
                <span className="text-[10px] uppercase font-semibold text-slate-400">Enterprise Value</span>
                <div className="text-sm font-bold text-slate-100 mt-0.5 tabular-nums whitespace-nowrap">
                  {fmtCompact(data.enterprise_value)}
                </div>
              </div>
              <div>
                <span className="text-[10px] uppercase font-semibold text-slate-400">Net Debt</span>
                <div className="text-sm font-bold text-slate-100 mt-0.5 tabular-nums whitespace-nowrap">
                  {fmtCompact(data.net_debt)}
                </div>
              </div>
              <div>
                <span className="text-[10px] uppercase font-semibold text-slate-400">Equity Value</span>
                <div className="text-sm font-bold text-slate-100 mt-0.5 tabular-nums whitespace-nowrap">
                  {fmtCompact(data.equity_value)}
                </div>
              </div>
              <div>
                <span className="text-[10px] uppercase font-semibold text-slate-400">Diluted Shares</span>
                <div className="text-sm font-bold text-slate-100 mt-0.5 tabular-nums whitespace-nowrap">
                  {data.shares_outstanding > 0
                    ? data.currency === 'INR'
                      ? `${(data.shares_outstanding / 1e7).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} Cr`
                      : `${(data.shares_outstanding / 1e6).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} M`
                    : '—'}
                </div>
              </div>
              <div>
                <span className="text-[10px] uppercase font-semibold text-slate-400">
                  Base FCF ({data.fcf_estimated ? 'Est.' : 'Actual'})
                </span>
                <div className="text-sm font-bold text-slate-100 mt-0.5 tabular-nums whitespace-nowrap">
                  {fmtCompact(data.fcf_base)}
                </div>
              </div>
            </div>
          )}

          {isBankModel && data.turnaround_mode && data.turnaround_note && (
            <div className="mt-4 p-3 rounded-lg bg-amber-500/10 border border-amber-500/30 text-amber-200 text-xs flex items-start gap-2.5">
              <AlertTriangle className="h-4 w-4 text-amber-400 flex-shrink-0 mt-0.5" />
              <div>
                <div className="font-semibold text-amber-300">Turnaround Guardrail Active (Zero Terminal Perpetuity)</div>
                <p className="text-[11px] text-amber-100/90 mt-0.5">{data.turnaround_note}</p>
              </div>
            </div>
          )}
        </div>

        {/* 3. Valuation Parameter Sliders Card */}
        <div className="bg-[#11141B] border border-white/[0.08] rounded-xl p-5 space-y-4 shadow-sm">
          <div className="flex items-center justify-between pb-2 border-b border-white/[0.07]">
            <div className="flex items-center gap-2">
              <Sliders className="h-4 w-4 text-gold-accent" />
              <h3 className="text-xs font-bold text-white uppercase tracking-wider">Interactive DCF Controls</h3>
            </div>
            <span className="text-[10px] text-slate-400">Live Math</span>
          </div>

          {/* Slider 1: FCF Stage-1 Growth (Non-BFSI) or Terminal ROE & Payout (BFSI) */}
          {isBankModel ? (
            <>
              <div>
                <div className="flex justify-between text-xs mb-1">
                  <span className="text-slate-300 font-medium">Terminal ROE (Year {projectionYears}):</span>
                  <span className="text-gold-400 font-bold tabular-nums">{terminalRoePct.toFixed(1)}%</span>
                </div>
                <input
                  type="range"
                  min="4"
                  max="24"
                  step="0.5"
                  value={terminalRoePct}
                  onChange={(e) => setTerminalRoePct(parseFloat(e.target.value))}
                  className="w-full accent-gold-500 h-1.5 bg-[#1E2430] rounded-lg cursor-pointer"
                />
                <div className="flex justify-between text-[10px] text-slate-400 mt-0.5 tabular-nums">
                  <span>4%</span>
                  <span>Current ROE: {((data.roe_assumed ?? 0.13) * 100).toFixed(1)}%</span>
                  <span>24%</span>
                </div>
              </div>
              <div>
                <div className="flex justify-between text-xs mb-1">
                  <span className="text-slate-300 font-medium">Payout Ratio:</span>
                  <span className="text-gold-400 font-bold tabular-nums">{payoutRatioPct.toFixed(1)}%</span>
                </div>
                <input
                  type="range"
                  min="0"
                  max="60"
                  step="1"
                  value={payoutRatioPct}
                  onChange={(e) => setPayoutRatioPct(parseFloat(e.target.value))}
                  className="w-full accent-gold-500 h-1.5 bg-[#1E2430] rounded-lg cursor-pointer"
                />
                <div className="flex justify-between text-[10px] text-slate-400 mt-0.5 tabular-nums">
                  <span>0%</span>
                  <span>Retention: {(100 - payoutRatioPct).toFixed(0)}%</span>
                  <span>60%</span>
                </div>
              </div>
            </>
          ) : (
            <div>
              <div className="flex justify-between text-xs mb-1">
                <span className="text-slate-300 font-medium">Stage-1 FCF Growth (Y1–Y{Math.min(5, projectionYears)}):</span>
                <span className="text-gold-400 font-bold tabular-nums">{fcfGrowthPct.toFixed(1)}%</span>
              </div>
              <input
                type="range"
                min="0"
                max="25"
                step="0.5"
                value={fcfGrowthPct}
                onChange={(e) => setFcfGrowthPct(parseFloat(e.target.value))}
                className="w-full accent-gold-500 h-1.5 bg-[#1E2430] rounded-lg cursor-pointer"
              />
              <div className="flex justify-between text-[10px] text-slate-400 mt-0.5 tabular-nums">
                <span>0%</span>
                <span>Hist CAGR: {(data.historical_cagr * 100).toFixed(1)}%</span>
                <span>25%</span>
              </div>
            </div>
          )}

          {/* Slider 2: WACC / Cost of Equity */}
          <div>
            <div className="flex justify-between text-xs mb-1">
              <span className="text-slate-300 font-medium">{isBankModel ? 'Cost of Equity (Ke):' : 'WACC (Discount Rate):'}</span>
              <span className="text-gold-400 font-bold tabular-nums">{waccPct.toFixed(1)}%</span>
            </div>
            <input
              type="range"
              min="6"
              max="20"
              step="0.1"
              value={waccPct}
              onChange={(e) => setWaccPct(parseFloat(e.target.value))}
              className="w-full accent-gold-500 h-1.5 bg-[#1E2430] rounded-lg cursor-pointer"
            />
            <div className="flex justify-between text-[10px] text-slate-400 mt-0.5 tabular-nums">
              <span>6.0%</span>
              <span>Base: {(data.wacc * 100).toFixed(1)}%</span>
              <span>20.0%</span>
            </div>
          </div>

          {/* Slider 3: Terminal Growth */}
          <div className={isTurnaroundMatrix ? 'opacity-55' : ''}>
            <div className="flex justify-between text-xs mb-1 gap-2">
              <span className="text-slate-300 font-medium">Terminal Growth Rate:</span>
              {isTurnaroundMatrix ? (
                <span className="text-[10px] font-semibold text-amber-300 whitespace-nowrap">
                  Inactive (TV = ₹0 while Terminal ROE ≤ Ke)
                </span>
              ) : (
                <span className="text-gold-400 font-bold tabular-nums">{terminalGrowthPct.toFixed(1)}%</span>
              )}
            </div>
            <input
              type="range"
              min="2.0"
              max="6.5"
              step="0.25"
              value={terminalGrowthPct}
              disabled={isTurnaroundMatrix}
              onChange={(e) => setTerminalGrowthPct(parseFloat(e.target.value))}
              className="w-full accent-gold-500 h-1.5 bg-[#1E2430] rounded-lg cursor-pointer disabled:cursor-not-allowed"
            />
            <div className="flex justify-between text-[10px] text-slate-400 mt-0.5 tabular-nums">
              <span>2.0%</span>
              <span>Base: {(data.terminal_growth_rate * 100).toFixed(1)}%</span>
              <span>6.5%</span>
            </div>
          </div>

          {/* Projection Horizon Years */}
          <div>
            <div className="flex justify-between text-xs mb-1">
              <span className="text-slate-300 font-medium">Projection Horizon:</span>
              <span className="text-gold-400 font-bold">{projectionYears} Years</span>
            </div>
            <div className="grid grid-cols-6 gap-1 mt-1">
              {[5, 6, 7, 8, 9, 10].map((yr) => (
                <button
                  key={yr}
                  onClick={() => setProjectionYears(yr)}
                  className={`py-1 text-xs rounded font-medium transition-colors ${
                    projectionYears === yr
                      ? 'bg-gold-500 text-navy-950 font-bold'
                      : 'bg-[#161A23] text-slate-400 hover:text-white border border-white/[0.06]'
                  }`}
                >
                  {yr}Y
                </button>
              ))}
            </div>
          </div>

          {/* Validation Alert */}
          {isSpreadInvalid && (
            <div className="p-2.5 rounded-lg bg-rose-500/10 border border-rose-500/30 text-rose-300 text-[11px] flex items-start gap-2">
              <AlertTriangle className="h-4 w-4 text-rose-400 flex-shrink-0 mt-0.5" />
              <span>{isBankModel ? 'Ke' : 'WACC'} ({waccPct.toFixed(1)}%) must exceed Terminal Growth ({terminalGrowthPct.toFixed(2)}%) by at least 1.50%. Current spread: {spread.toFixed(2)}%.</span>
            </div>
          )}
        </div>
      </div>

      {/* 4. Projected FCF / Book Equity Roll-Forward Schedule */}
      <div className="bg-[#11141B] border border-white/[0.08] rounded-xl p-5 shadow-sm">
        <div className="flex items-center justify-between pb-3 border-b border-white/[0.07] mb-4">
          <div className="flex items-center gap-2">
            <Layers className="h-4 w-4 text-cyan-400" />
            <h3 className="text-xs font-bold text-white uppercase tracking-wider">
              {isBankModel
                ? `BFSI Book Equity & Excess Return Roll-Forward (${data.projection_years}Y)`
                : `2-Stage Projected Free Cash Flows (${data.projection_years}-Year Horizon)`}
            </h3>
          </div>
          <span className="text-[11px] text-slate-300 tabular-nums whitespace-nowrap">
            Discounted using {(data.wacc * 100).toFixed(1)}% {isBankModel ? 'Ke' : 'WACC'}
          </span>
        </div>

        <div className="bg-slate-950/60 border border-slate-800 rounded-lg p-3">
          <div className={`w-full grid gap-4 ${data.projected_periods.length <= 5 ? 'grid-cols-5' : 'grid-cols-5 lg:grid-cols-10'}`}>
            {data.projected_periods.map((p) => {
              const heightPct = Math.min(100, Math.max(15, Math.round((Math.abs(p.projected_fcf) / maxFcf) * 100)));
              const isNeg = p.projected_fcf < 0;
              return (
                <div key={p.year} className="flex flex-col items-center">
                  <div className={`text-[10px] mb-1 tabular-nums whitespace-nowrap ${isNeg ? 'text-rose-400' : 'text-slate-300'}`}>
                    {fmtCompact(p.projected_fcf)}
                  </div>

                  {/* Vertical Bar Container — Dark Obsidian Track */}
                  <div className="w-full bg-[#090B0F]/80 border border-slate-800 rounded-t h-28 flex flex-col justify-end p-1.5 relative group overflow-hidden">
                    <div className="pointer-events-none absolute inset-x-0 top-1/3 border-t border-dashed border-[#1e293b]" />
                    <div className="pointer-events-none absolute inset-x-0 top-2/3 border-t border-dashed border-[#1e293b]" />
                    <div
                      style={{ height: `${heightPct}%` }}
                      className={`w-full rounded-t transition-all duration-300 group-hover:brightness-125 relative z-10 ${
                        isNeg ? 'bg-gradient-to-t from-rose-700 to-rose-500' : 'bg-gradient-to-t from-gold-600 to-gold-accent'
                      }`}
                    />
                    {/* Tooltip on hover */}
                    <div className="absolute inset-0 z-20 flex items-center justify-center opacity-0 group-hover:opacity-100 transition-opacity bg-[#090B0F]/95 rounded text-[9px] p-1 text-center font-mono text-slate-100">
                      <div>
                        <div className="whitespace-nowrap">PV: {fmtCompact(p.pv_fcf)}</div>
                        {p.roe_pct != null ? (
                          <div className="text-sky-300 text-[8px]">ROE: {p.roe_pct.toFixed(1)}%</div>
                        ) : p.growth_rate != null ? (
                          <div className="text-amber-300 text-[8px]">g: {(p.growth_rate * 100).toFixed(1)}%</div>
                        ) : null}
                        <div className="text-slate-400 text-[8px]">DF: {p.discount_factor.toFixed(3)}</div>
                      </div>
                    </div>
                  </div>

                  <div className="text-[11px] font-semibold text-slate-200 mt-2">
                    {p.fiscal_year_label}
                  </div>
                  <div className="text-[9px] text-slate-400 tabular-nums">
                    {p.roe_pct != null
                      ? `ROE ${p.roe_pct.toFixed(1)}%`
                      : p.growth_rate != null
                      ? `g ${(p.growth_rate * 100).toFixed(1)}%`
                      : `Year ${p.year}`}
                  </div>
                </div>
              );
            })}
          </div>
        </div>

        {/* Detailed Institutional Roll-Forward Table */}
        <div className="mt-5 pt-4 border-t border-white/[0.07] overflow-x-auto">
          <table className="w-full text-[11px] font-mono tabular-nums border-collapse">
            <thead>
              <tr className="text-slate-400 border-b border-white/[0.08]">
                <th className="py-1.5 px-2 text-left font-sans">Period</th>
                {isBankModel ? (
                  <>
                    <th className="py-1.5 px-2 text-right font-sans">Opening BV</th>
                    <th className="py-1.5 px-2 text-right font-sans">ROE %</th>
                    <th className="py-1.5 px-2 text-right font-sans">Net Income</th>
                    <th className="py-1.5 px-2 text-right font-sans">Excess Return</th>
                    <th className="py-1.5 px-2 text-right font-sans">PV Excess Ret.</th>
                    <th className="py-1.5 px-2 text-right font-sans">Closing BV</th>
                  </>
                ) : (
                  <>
                    <th className="py-1.5 px-2 text-right font-sans">Stage</th>
                    <th className="py-1.5 px-2 text-right font-sans">Annual Growth</th>
                    <th className="py-1.5 px-2 text-right font-sans">Projected FCFF</th>
                    <th className="py-1.5 px-2 text-right font-sans">Discount Factor</th>
                    <th className="py-1.5 px-2 text-right font-sans">PV of FCFF</th>
                  </>
                )}
              </tr>
            </thead>
            <tbody>
              {data.projected_periods.map((p) => (
                <tr key={p.year} className="border-b border-white/[0.05] hover:bg-white/[0.03]">
                  <td className="py-1.5 px-2 text-slate-200 font-semibold">{p.fiscal_year_label}</td>
                  {isBankModel ? (
                    <>
                      <td className="py-1.5 px-2 text-right text-slate-300 whitespace-nowrap">{fmtCompact(p.book_equity_open ?? 0)}</td>
                      <td className="py-1.5 px-2 text-right text-sky-300 whitespace-nowrap">{(p.roe_pct ?? (data.roe_assumed ?? 0) * 100).toFixed(2)}%</td>
                      <td className="py-1.5 px-2 text-right text-slate-200 whitespace-nowrap">{fmtCompact(p.net_income ?? 0)}</td>
                      <td className={`py-1.5 px-2 text-right whitespace-nowrap ${p.projected_fcf < 0 ? 'text-rose-400' : 'text-emerald-300'}`}>{fmtCompact(p.projected_fcf)}</td>
                      <td className={`py-1.5 px-2 text-right whitespace-nowrap ${p.pv_fcf < 0 ? 'text-rose-400' : 'text-slate-200'}`}>{fmtCompact(p.pv_fcf)}</td>
                      <td className="py-1.5 px-2 text-right text-amber-300 whitespace-nowrap">{fmtCompact(p.book_equity_close ?? 0)}</td>
                    </>
                  ) : (
                    <>
                      <td className="py-1.5 px-2 text-right text-slate-400 font-sans whitespace-nowrap">
                        {p.year <= (data.stage1_years ?? 5) ? 'Stage 1' : 'Stage 2 Fade'}
                      </td>
                      <td className="py-1.5 px-2 text-right text-sky-300 whitespace-nowrap">
                        {((p.growth_rate ?? data.growth_rate) * 100).toFixed(2)}%
                      </td>
                      <td className="py-1.5 px-2 text-right text-slate-200 whitespace-nowrap">{fmtCompact(p.projected_fcf)}</td>
                      <td className="py-1.5 px-2 text-right text-slate-400 whitespace-nowrap">{p.discount_factor.toFixed(4)}</td>
                      <td className="py-1.5 px-2 text-right text-emerald-300 whitespace-nowrap">{fmtCompact(p.pv_fcf)}</td>
                    </>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* 5. Enterprise-to-Equity Value Bridge */}
      <div className="bg-[#11141B] border border-white/[0.08] rounded-xl p-5 shadow-sm">
        <h3 className="text-xs font-bold text-white uppercase tracking-wider mb-4">
          {isBankModel ? 'Excess Return to Equity Value Bridge' : 'Enterprise to Equity Value Bridge'}
        </h3>

        {isBankModel ? (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 text-center tabular-nums">
            <div className="p-3 rounded-lg bg-[#0C0E14] border border-white/[0.08]">
              <span className="text-[10px] uppercase font-semibold text-slate-400">
                Common Equity (BV₀)
              </span>
              <div className="text-sm font-bold text-slate-50 mt-1 whitespace-nowrap">
                {fmtCompact(data.book_equity_base ?? 0)}
              </div>
              <span className="text-[9px] text-slate-400">Excl. MI &amp; Hybrids</span>
            </div>

            <div className="p-3 rounded-lg bg-[#0C0E14] border border-white/[0.08]">
              <span className="text-[10px] uppercase font-semibold text-slate-400">
                + PV {data.projection_years}Y Excess Ret.
              </span>
              <div className={`text-sm font-bold mt-1 whitespace-nowrap ${data.pv_cash_flows < 0 ? 'text-rose-300' : 'text-slate-50'}`}>
                {fmtCompact(data.pv_cash_flows)}
              </div>
              <span className="text-[9px] text-slate-400">
                ROE Fade → {((data.terminal_roe ?? data.roe_assumed ?? 0) * 100).toFixed(1)}%
              </span>
            </div>

            <div className="p-3 rounded-lg bg-slate-900/90 border border-slate-700/70 text-slate-100">
              <span className="text-[10px] uppercase font-semibold text-amber-300">
                + PV Terminal Excess
              </span>
              <div className="text-sm font-bold text-white mt-1 whitespace-nowrap">
                {fmtCompact(data.pv_terminal_value)}
              </div>
              <span className="text-[9px] text-slate-400">
                {data.turnaround_mode && data.terminal_value === 0 ? 'Turnaround TV = 0' : 'Perpetuity Value'}
              </span>
            </div>

            <div className="p-3 rounded-lg bg-slate-900/95 border border-emerald-500/40 text-white">
              <span className="text-[10px] uppercase font-semibold text-emerald-300">= Equity Value</span>
              <div className="text-sm font-bold text-white mt-1 whitespace-nowrap">
                {fmtCompact(data.equity_value)}
              </div>
              <span className="text-[9px] text-slate-400">Shareholder Equity</span>
            </div>
          </div>
        ) : (
          <div className="grid grid-cols-2 md:grid-cols-6 gap-3 text-center tabular-nums">
            <div className="p-3 rounded-lg bg-[#0C0E14] border border-white/[0.08]">
              <span className="text-[10px] uppercase font-semibold text-slate-400">PV of {data.projection_years}Y FCFs</span>
              <div className="text-sm font-bold text-slate-50 mt-1 whitespace-nowrap">
                {fmtCompact(data.pv_cash_flows)}
              </div>
              <span className="text-[9px] text-slate-400">Cash Flow Horizon</span>
            </div>

            <div className="p-3 rounded-lg bg-[#0C0E14] border border-white/[0.08]">
              <span className="text-[10px] uppercase font-semibold text-slate-400">+ PV of Terminal Value</span>
              <div className="text-sm font-bold text-slate-50 mt-1 whitespace-nowrap">
                {fmtCompact(data.pv_terminal_value)}
              </div>
              <span className="text-[9px] text-slate-400">Gordon Growth TV</span>
            </div>

            <div className="p-3 rounded-lg bg-slate-900/90 border border-slate-700/70 text-slate-100">
              <span className="text-[10px] uppercase font-semibold text-amber-300">= Enterprise Value</span>
              <div className="text-sm font-bold text-white mt-1 whitespace-nowrap">
                {fmtCompact(data.enterprise_value)}
              </div>
              <span className="text-[9px] text-slate-400">Firm Asset Value</span>
            </div>

            <div className="p-3 rounded-lg bg-[#0C0E14] border border-white/[0.08]">
              <span className="text-[10px] uppercase font-semibold text-slate-400">- Net Debt</span>
              <div className="text-sm font-bold text-slate-50 mt-1 whitespace-nowrap">
                {fmtCompact(data.net_debt)}
              </div>
              <span className="text-[9px] text-slate-400 block leading-tight mt-0.5">
                {data.total_debt != null && data.cash_and_investments != null
                  ? `Debt ${fmtCompact(data.total_debt)} − Cash & Inv ${fmtCompact(data.cash_and_investments)}`
                  : 'Debt less Cash & Inv'}
              </span>
            </div>

            <div className="p-3 rounded-lg bg-slate-900/95 border border-emerald-500/40 text-white">
              <span className="text-[10px] uppercase font-semibold text-emerald-300">= Equity Value</span>
              <div className="text-sm font-bold text-white mt-1 whitespace-nowrap">
                {fmtCompact(data.equity_value)}
              </div>
              <span className="text-[9px] text-slate-400">Shareholder Equity</span>
            </div>

            <div className="p-3 rounded-lg bg-gradient-to-br from-gold-500/20 to-[#0C0E14] border border-gold-500/40">
              <span className="text-[10px] uppercase font-bold text-amber-300">Intrinsic Target</span>
              <div className="text-sm font-extrabold text-white mt-1 whitespace-nowrap">
                {formatPerShare(data.intrinsic_value, data.currency)}
              </div>
              <span className="text-[9px] text-amber-200/80">Per Share Fair Value</span>
            </div>
          </div>
        )}
      </div>

      {/* 6. 5x5 Color-Coded Sensitivity Matrix */}
      <div className="bg-[#11141B] border border-white/[0.08] rounded-xl p-5 shadow-sm overflow-x-auto">
        <div className="flex items-center justify-between pb-3 border-b border-white/[0.07] mb-4">
          <div className="flex items-center gap-2">
            <div className="h-2 w-2 rounded-full bg-gold-400" />
            <h3 className="text-xs font-bold text-white uppercase tracking-wider">
              {isTurnaroundMatrix
                ? '5×5 Valuation Sensitivity Matrix (Ke vs. Terminal ROE)'
                : isBankModel
                ? '5×5 Valuation Sensitivity Matrix (Ke vs. Terminal Growth Rate)'
                : '5×5 Valuation Sensitivity Matrix (WACC vs. Terminal Growth Rate)'}
            </h3>
          </div>
          <div className="flex items-center gap-4 text-[10px]">
            <span className="flex items-center gap-1.5 text-emerald-400">
              <span className="h-2 w-2 rounded-full bg-emerald-400" />
              Above Market Price (Upside)
            </span>
            <span className="flex items-center gap-1.5 text-rose-400">
              <span className="h-2 w-2 rounded-full bg-rose-400" />
              Below Market Price (Downside)
            </span>
          </div>
        </div>

        <table className="w-full text-xs border-collapse">
          <thead>
            <tr>
              <th className="p-2.5 text-left text-[11px] font-bold text-slate-400 bg-[#090B0F] border border-white/[0.08]">
                {isTurnaroundMatrix ? 'Ke \\ Terminal ROE' : isBankModel ? 'Ke \\ Term. Growth' : 'WACC \\ Term. Growth'}
              </th>
              {effectiveSensitivity.terminal_growth_rates.map((colVal) => (
                <th
                  key={colVal}
                  className="p-2.5 text-center text-[11px] font-bold text-slate-300 bg-[#090B0F] border border-white/[0.08] tabular-nums"
                >
                  {(colVal * 100).toFixed(1)}%
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {effectiveSensitivity.wacc_rates.map((w, rowIdx) => (
              <tr key={w}>
                <td className="p-2.5 text-left font-bold text-slate-300 bg-[#090B0F]/90 border border-white/[0.08] tabular-nums">
                  {(w * 100).toFixed(1)}%
                </td>
                {effectiveSensitivity.matrix[rowIdx].map((cellPrice, colIdx) => {
                  const colVal = effectiveSensitivity.terminal_growth_rates[colIdx] ?? 0;
                  if (cellPrice === null || (!isTurnaroundMatrix && w - colVal < 0.015 - 1e-6)) {
                    return (
                      <td
                        key={colIdx}
                        className="p-2.5 text-center text-slate-600 bg-[#090B0F] border border-white/[0.08] font-mono"
                      >
                        N/A
                      </td>
                    );
                  }

                  const isAboveMarket = cellPrice >= data.current_price;
                  const isBaseCase = rowIdx === 2 && colIdx === 2;

                  const cellClass = isAboveMarket
                    ? 'bg-emerald-950/40 text-emerald-300 border-emerald-500/25 hover:bg-emerald-900/40'
                    : 'bg-rose-950/40 text-rose-300 border-rose-500/25 hover:bg-rose-900/40';

                  return (
                    <td
                      key={colIdx}
                      className={`p-2.5 text-center font-semibold font-mono tabular-nums whitespace-nowrap border transition-colors ${cellClass} ${
                        isBaseCase ? 'ring-2 ring-gold-400 ring-offset-1 ring-offset-[#090B0F] font-bold' : ''
                      }`}
                    >
                      {formatPerShare(cellPrice, data.currency)}
                      {isBaseCase && (
                        <div className="text-[9px] text-amber-300 font-sans tracking-tight">Base Case</div>
                      )}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
};
