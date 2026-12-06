'use client';

import React, { useState, useEffect } from 'react';
import { 
  FileText, 
  Download, 
  RefreshCw, 
  CheckCircle2, 
  AlertTriangle, 
  ShieldCheck, 
  TrendingUp, 
  TrendingDown, 
  Scale, 
  Layers, 
  Building2, 
  Sparkles,
  ExternalLink,
  ChevronRight,
  Printer,
  FileSpreadsheet
} from 'lucide-react';
import { API_BASE } from '@/lib/api';
import { cachedFetchJson, peekCachedJson } from '@/lib/dataCache';
import { exportCompanyExcelModel, exportCompanyDatasetCsv } from '@/lib/exportExcel';
import { ComplianceFooter, SEBI_COMPLIANCE_TEXT } from '@/components/ComplianceFooter';
import { 
  formatFinancialValue, 
  formatPerShare, 
  formatPercent, 
  normalizeExchange 
} from '@/lib/formatters';

interface FinancialPeriodPreview {
  fiscal_year: number;
  period: string;
  revenue: string;
  operating_income: string;
  opm_pct: string;
  net_income: string;
  eps: string;
  free_cash_flow: string;
}

interface ReportPreviewData {
  company_name: string;
  symbol: string;
  exchange: string;
  currency: string;
  sector: string;
  current_price: number;
  dcf_intrinsic_value: number;
  upside_downside_pct: number;
  rating_stance: string;
  rating_color: string;
  quantitative_signal?: string;
  signal_color?: string;
  recommendation_score?: number | null;
  price_as_of?: string;
  fundamentals_through?: string;
  disclaimer?: string;
  thesis: string;
  dcf_summary: {
    valuation_model?: string;
    is_bfsi?: boolean;
    wacc: number;
    cost_of_equity?: number;
    terminal_growth_rate: number;
    growth_rate: number;
    enterprise_value: string;
    equity_value?: string;
    book_equity_base?: string | null;
    pv_cash_flows?: string | null;
    pv_terminal_value?: string | null;
    terminal_value_raw?: number | null;
    roe_assumed?: number | null;
    terminal_roe?: number | null;
    turnaround_mode?: boolean;
    turnaround_note?: string | null;
    net_debt: string;
    intrinsic_value: string;
  };
  scenarios?: {
    worst_case?: { fair_value: number; target_pe?: number; cagr_pct?: number };
    base_case?: { fair_value: number; target_pe?: number; cagr_pct?: number };
    best_case?: { fair_value: number; target_pe?: number; cagr_pct?: number };
    worst_case_price?: number;
    base_case_price?: number;
    best_case_price?: number;
    downside_worst_pct?: number;
    upside_best_pct?: number;
    trailing_pe?: number;
    [key: string]: any;
  };
  risk_summary: {
    overall_score: number;
    risk_level: string;
    pillars: Record<string, any>;
    watchpoints: Array<{
      category: string;
      title: string;
      description: string;
      severity: string;
    }>;
  };
  financials_preview: FinancialPeriodPreview[];
  generated_at: string;
}

interface ResearchReportsViewProps {
  ticker: string;
  onSelectTicker?: (ticker: string) => void;
}

export const ResearchReportsView: React.FC<ResearchReportsViewProps> = ({
  ticker,
  onSelectTicker,
}) => {
  const [report, setReport] = useState<ReportPreviewData | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [downloading, setDownloading] = useState<boolean>(false);
  const [downloadingExcel, setDownloadingExcel] = useState<boolean>(false);
  const [downloadingCsv, setDownloadingCsv] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);

  const sym = ticker || 'ASIANPAINT.NS';

  // 1. Fetch Report Preview (cached)
  const fetchReportPreview = async (forceRefresh: boolean = false) => {
    const previewUrl = `${API_BASE}/companies/${encodeURIComponent(sym)}/report/preview`;
    const cachedHit = !forceRefresh ? peekCachedJson<ReportPreviewData>(previewUrl) : null;
    if (!cachedHit) {
      setLoading(true);
    } else {
      setReport(cachedHit);
      setLoading(false);
      return;
    }
    setError(null);
    try {
      const data = await cachedFetchJson<ReportPreviewData>(previewUrl, {
        forceRefresh,
        timeoutMs: 12000,
      });
      setReport(data);
    } catch (err: any) {
      console.error('Error fetching report preview:', err);
      setError(err.message || 'Unable to generate research report preview.');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchReportPreview();
  }, [sym]);

  // 2. Download Institutional PDF Report
  const handleDownloadPdf = async () => {
    setDownloading(true);
    setExportError(null);
    try {
      const res = await fetch(`${API_BASE}/companies/${encodeURIComponent(sym)}/report/pdf`);
      if (!res.ok) {
        throw new Error(`PDF generation failed with HTTP ${res.status}`);
      }
      const blob = await res.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      const cleanSym = (report?.symbol || sym).replace(/\./g, '_');
      a.download = `FinSight_${cleanSym}_Research_Report.pdf`;
      document.body.appendChild(a);
      a.click();
      window.URL.revokeObjectURL(url);
      document.body.removeChild(a);
    } catch (err: any) {
      console.error('Error downloading PDF report:', err);
      setExportError(`Could not export PDF memo: ${err.message || 'Unknown error'}`);
    } finally {
      setDownloading(false);
    }
  };

  // 3. Download Institutional Excel (.xlsx) Model
  const handleDownloadExcel = async () => {
    if (downloadingExcel) return;
    setDownloadingExcel(true);
    try {
      await exportCompanyExcelModel(report?.symbol || sym);
    } catch (err: any) {
      console.error('Error downloading Excel model:', err);
      alert(`Could not download Excel financial model: ${err.message}`);
    } finally {
      setDownloadingExcel(false);
    }
  };

  // 4. Download Raw Dataset (CSV)
  const handleDownloadCsv = async () => {
    if (downloadingCsv) return;
    setDownloadingCsv(true);
    try {
      await exportCompanyDatasetCsv(report?.symbol || sym);
    } catch (err: any) {
      console.error('Error downloading raw dataset CSV:', err);
      alert(`Could not download raw dataset CSV: ${err.message}`);
    } finally {
      setDownloadingCsv(false);
    }
  };

  const isUpside = (report?.upside_downside_pct ?? 0) >= 0;
  const quantSignal =
    report?.quantitative_signal ||
    (report?.rating_stance?.includes('BUY') || report?.rating_stance?.includes('OVERWEIGHT')
      ? 'Constructive'
      : report?.rating_stance?.includes('SELL') || report?.rating_stance?.includes('UNDERWEIGHT')
      ? 'Cautious'
      : report?.rating_stance
      ? 'Neutral'
      : '');
  const ratingBadgeClass =
    quantSignal === 'Constructive'
      ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30'
      : quantSignal === 'Cautious'
      ? 'bg-rose-500/10 text-rose-400 border-rose-500/30'
      : 'bg-amber-500/10 text-amber-400 border-amber-500/30';

  const isBfsiModel = Boolean(
    report?.dcf_summary?.is_bfsi || report?.dcf_summary?.valuation_model === 'BANK_EXCESS_RETURN'
  );
  const keRate = report?.dcf_summary?.cost_of_equity ?? report?.dcf_summary?.wacc ?? 0;
  const exchangeLabel = normalizeExchange(report?.exchange, report?.symbol || sym);

  return (
    <div className="space-y-6">
      {/* 1. Header & Actions Strip — ALWAYS VISIBLE & CLICKABLE */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 pb-2 border-b border-navy-800">
        <div>
          <div className="flex items-center gap-3 flex-wrap">
            <h1 className="text-2xl font-bold text-white tracking-tight flex items-center gap-2">
              <FileText className="h-6 w-6 text-gold-accent" />
              Institutional Research Memo
            </h1>
            {quantSignal ? (
              <span className={`px-2.5 py-1 rounded-full text-xs font-semibold border ${ratingBadgeClass}`}>
                Signal: {quantSignal}
              </span>
            ) : (
              <span className="px-2.5 py-1 rounded-full text-xs font-semibold border bg-navy-800 text-slate-300 border-navy-700">
                ANALYST MEMO
              </span>
            )}
            <span className="px-2 py-0.5 rounded text-[11px] font-medium bg-navy-800 text-slate-300 border border-navy-700 whitespace-nowrap">
              {exchangeLabel}: {report?.symbol || sym}
            </span>
            {report?.price_as_of && (
              <span className="px-2 py-0.5 rounded text-[11px] font-mono bg-navy-900 text-slate-300 border border-navy-700/80 whitespace-nowrap">
                Price as of {report.price_as_of}
              </span>
            )}
            {report?.fundamentals_through && (
              <span className="px-2 py-0.5 rounded text-[11px] font-mono bg-navy-900 text-cyan-300 border border-cyan-500/20 whitespace-nowrap">
                Fundamentals through {report.fundamentals_through}
              </span>
            )}
          </div>
          <p className="text-xs text-slate-400 mt-1">
            Publication-grade institutional equity memo compiled from canonical Neon PostgreSQL financials, DCF models, and risk scorecard.
          </p>
        </div>

        <div className="flex items-center gap-3 flex-wrap">
          <button
            onClick={() => fetchReportPreview(true)}
            disabled={loading}
            className="p-2.5 rounded-lg bg-navy-850 hover:bg-navy-800 text-slate-300 border border-navy-700 transition-colors disabled:opacity-50"
            title="Refresh Preview"
          >
            <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin text-gold-400' : ''}`} />
          </button>
          <button
            onClick={handleDownloadCsv}
            disabled={downloadingCsv}
            className="flex items-center gap-2 px-3.5 py-2.5 rounded-lg bg-navy-850 hover:bg-navy-800 text-emerald-400 hover:text-emerald-300 border border-emerald-500/30 text-sm font-semibold transition-all disabled:opacity-50 shadow-sm"
            title="Download full 10-year annual and quarterly raw dataset in clean RFC-4180 CSV format"
          >
            {downloadingCsv ? (
              <>
                <RefreshCw className="h-4 w-4 animate-spin text-emerald-400" />
                <span>Downloading CSV...</span>
              </>
            ) : (
              <>
                <Download className="h-4 w-4 text-emerald-400" />
                <span>Download Raw Dataset (CSV)</span>
              </>
            )}
          </button>
          <button
            onClick={handleDownloadExcel}
            disabled={downloadingExcel}
            className="flex items-center gap-2 px-4 py-2.5 rounded-lg bg-emerald-500/10 hover:bg-emerald-500/20 text-emerald-400 hover:text-emerald-300 border border-emerald-500/30 text-sm font-semibold transition-all disabled:opacity-50 shadow-sm"
            title="Download multi-tab institutional Excel model (.xlsx) with live formulas"
          >
            {downloadingExcel ? (
              <>
                <RefreshCw className="h-4 w-4 animate-spin text-emerald-400" />
                Exporting Excel...
              </>
            ) : (
              <>
                <FileSpreadsheet className="h-4 w-4 text-emerald-400" />
                Export Excel Model (.xlsx)
              </>
            )}
          </button>
          <button
            onClick={handleDownloadPdf}
            disabled={downloading}
            className="flex items-center gap-2 px-5 py-2.5 rounded-lg bg-gradient-to-r from-gold-500 to-amber-500 hover:from-gold-400 hover:to-amber-400 text-navy-950 font-bold text-sm shadow-lg shadow-gold-500/20 transition-all disabled:opacity-50"
          >
            {downloading ? (
              <>
                <RefreshCw className="h-4 w-4 animate-spin text-navy-950" />
                Generating PDF...
              </>
            ) : (
              <>
                <Download className="h-4 w-4 text-navy-950" />
                Export PDF Memo
              </>
            )}
          </button>
        </div>
      </div>

      {exportError && (
        <div className="flex items-center justify-between gap-3 px-4 py-2.5 rounded-lg bg-rose-500/10 border border-rose-500/30 text-xs text-rose-300">
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 text-rose-400 shrink-0" />
            <span>{exportError}</span>
          </div>
          <button
            onClick={() => setExportError(null)}
            className="text-rose-300 hover:text-white font-semibold"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* 2. Body State: Skeleton Loader (when loading and no report yet), Explicit Error Card (with Retry), or Full Preview */}
      {loading && !report ? (
        <div className="space-y-6">
          <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
            {[1, 2, 3, 4, 5].map((i) => (
              <div key={i} className="h-20 bg-navy-900 border border-navy-800 rounded-xl p-3.5 animate-pulse"></div>
            ))}
          </div>
          <div className="h-44 bg-navy-900 border border-navy-800 rounded-xl p-6 animate-pulse"></div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
            <div className="h-48 bg-navy-900 border border-navy-800 rounded-xl p-6 animate-pulse"></div>
            <div className="h-48 bg-navy-900 border border-navy-800 rounded-xl p-6 animate-pulse"></div>
          </div>
          <div className="h-60 bg-navy-900 border border-navy-800 rounded-xl p-6 animate-pulse"></div>
        </div>
      ) : error && !report ? (
        <div className="bg-navy-900 border border-navy-800 rounded-xl p-8 text-center space-y-4 shadow-lg">
          <div className="h-12 w-12 rounded-full bg-rose-500/10 border border-rose-500/30 text-rose-400 flex items-center justify-center mx-auto">
            <AlertTriangle className="h-6 w-6" />
          </div>
          <h3 className="text-lg font-bold text-white">
            Unable to Load Research Report Preview
          </h3>
          <p className="text-sm text-slate-300 max-w-lg mx-auto leading-relaxed">
            {error}
          </p>
          <div className="flex items-center justify-center gap-3 pt-2">
            <button
              onClick={() => fetchReportPreview(true)}
              className="inline-flex items-center gap-2 px-5 py-2.5 bg-navy-800 hover:bg-navy-750 text-gold-400 hover:text-gold-300 border border-gold-500/30 rounded-lg text-sm font-semibold transition-colors shadow-md"
            >
              <RefreshCw className="h-4 w-4" />
              Retry Report Preview
            </button>
          </div>
          <p className="text-xs text-slate-400 max-w-md mx-auto pt-2">
            The full institutional Excel financial model (.xlsx) and publication PDF report generation remain available via the action buttons above.
          </p>
        </div>
      ) : report ? (
        <>
          {/* Key Investment Metrics Cards */}
          <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
            <div className="bg-navy-900 border border-navy-800 rounded-xl p-3.5">
              <span className="text-[11px] font-medium text-slate-400 uppercase tracking-wider block">Market Price</span>
              <p className="text-lg font-bold text-white mt-1">
                {formatPerShare(report.current_price, report.currency)}
              </p>
              <span className="text-[10px] text-slate-400">Live Quote</span>
            </div>

            <div className="bg-navy-900 border border-navy-800 rounded-xl p-3.5">
              <span className="text-[11px] font-medium text-slate-400 uppercase tracking-wider block">
                {isBfsiModel ? 'Excess Return Fair Value' : 'DCF Intrinsic Value'}
              </span>
              <p className="text-lg font-bold text-gold-400 mt-1 tabular-nums">
                {formatPerShare(report.dcf_intrinsic_value, report.currency)}
              </p>
              <span className="text-[10px] text-slate-400">
                {isBfsiModel ? 'BFSI Excess Return Model' : 'Fair Value Target'}
              </span>
            </div>

            <div className="bg-navy-900 border border-navy-800 rounded-xl p-3.5">
              <span className="text-[11px] font-medium text-slate-400 uppercase tracking-wider block">Implied Upside</span>
              <p className={`text-lg font-bold mt-1 flex items-center gap-1 tabular-nums ${isUpside ? 'text-emerald-400' : 'text-rose-400'}`}>
                {isUpside ? <TrendingUp className="h-4 w-4" /> : <TrendingDown className="h-4 w-4" />}
                {report.upside_downside_pct > 0 ? '+' : ''}{report.upside_downside_pct.toFixed(2)}%
              </p>
              <span className="text-[10px] text-slate-400">{isUpside ? 'Discount to Fair Value' : 'Premium to Fair Value'}</span>
            </div>

            <div className="bg-navy-900 border border-navy-800 rounded-xl p-3.5">
              <span className="text-[11px] font-medium text-slate-400 uppercase tracking-wider block">
                {isBfsiModel ? 'Ke / Term. ROE' : 'WACC / TG'}
              </span>
              <p className="text-lg font-bold text-slate-200 mt-1 tabular-nums">
                {isBfsiModel
                  ? `${(keRate * 100).toFixed(1)}% / ${
                      report.dcf_summary.turnaround_mode
                        ? 'TV=0'
                        : report.dcf_summary.terminal_roe != null
                        ? `${(report.dcf_summary.terminal_roe * 100).toFixed(1)}%`
                        : `${(report.dcf_summary.terminal_growth_rate * 100).toFixed(1)}%`
                    }`
                  : `${(report.dcf_summary.wacc * 100).toFixed(1)}% / ${(report.dcf_summary.terminal_growth_rate * 100).toFixed(1)}%`}
              </p>
              <span className="text-[10px] text-slate-400">
                {isBfsiModel ? 'Cost of Equity & Terminal' : 'Discount & Terminal Rates'}
              </span>
            </div>

            <div className="bg-navy-900 border border-navy-800 rounded-xl p-3.5 col-span-2 md:col-span-1">
              <span className="text-[11px] font-medium text-slate-400 uppercase tracking-wider block">Composite Risk</span>
              <p className="text-lg font-bold text-cyan-400 mt-1 flex items-center gap-1.5">
                <ShieldCheck className="h-4 w-4 text-cyan-400" />
                {report.risk_summary.overall_score}/100
              </p>
              <span className="text-[10px] text-slate-400">{report.risk_summary.risk_level} Risk Tier</span>
            </div>
          </div>

          {/* Executive Investment Thesis */}
          <div className="bg-navy-900 border border-navy-800 rounded-xl p-5 sm:p-6 space-y-4">
            <div className="flex items-center justify-between border-b border-navy-800/80 pb-3">
              <div className="flex items-center gap-2">
                <Sparkles className="h-5 w-5 text-gold-accent" />
                <h2 className="text-base font-bold text-white tracking-tight">Executive Investment Thesis</h2>
              </div>
              <span className="text-[10px] text-slate-400 font-mono bg-navy-800 px-2 py-0.5 rounded border border-navy-700">
                Grounded in Neon DB Canonical Records
              </span>
            </div>

            <div className="space-y-3 text-sm text-slate-300 leading-relaxed font-sans">
              {report.thesis.split('\n\n').map((paragraph, idx) => (
                <p key={idx} className="bg-navy-950/40 border border-navy-800/60 rounded-lg p-3.5">
                  {paragraph}
                </p>
              ))}
            </div>
          </div>

          {/* Financial Performance Snapshot (Pruned Historical Financials) */}
          <div className="bg-navy-900 border border-navy-800 rounded-xl p-5 sm:p-6 space-y-4">
            <div className="flex items-center justify-between border-b border-navy-800/80 pb-3">
              <div>
                <h2 className="text-base font-bold text-white tracking-tight">Financial Performance Snapshot</h2>
                <p className="text-xs text-slate-400 mt-0.5">
                  Multi-year standardized financials formatted in {report.currency === 'INR' ? '₹ Crores' : '$ Millions / Billions'}
                </p>
              </div>
              <span className="text-xs font-semibold px-2 py-0.5 rounded bg-navy-800 text-slate-300 border border-navy-700">
                {report.financials_preview.length} Periods
              </span>
            </div>

            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs border-collapse">
                <thead>
                  <tr className="bg-navy-950/80 text-slate-400 border-b border-navy-800 font-semibold uppercase tracking-wider">
                    <th className="py-2.5 px-3">Metric / Fiscal Period</th>
                    {report.financials_preview.map((p) => (
                      <th key={p.fiscal_year} className="py-2.5 px-3 text-right">
                        {p.period}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-navy-800/60 text-slate-200">
                  <tr className="hover:bg-navy-850/50 transition-colors">
                    <td className="py-2.5 px-3 font-semibold text-white">Revenue</td>
                    {report.financials_preview.map((p) => (
                      <td key={p.fiscal_year} className="py-2.5 px-3 text-right font-mono">
                        {p.revenue}
                      </td>
                    ))}
                  </tr>
                  <tr className="hover:bg-navy-850/50 transition-colors">
                    <td className="py-2.5 px-3 text-slate-300">Operating Profit (EBIT)</td>
                    {report.financials_preview.map((p) => (
                      <td key={p.fiscal_year} className="py-2.5 px-3 text-right font-mono text-slate-300">
                        {p.operating_income}
                      </td>
                    ))}
                  </tr>
                  <tr className="hover:bg-navy-850/50 transition-colors">
                    <td className="py-2.5 px-3 text-slate-300">Operating Margin (OPM %)</td>
                    {report.financials_preview.map((p) => (
                      <td key={p.fiscal_year} className="py-2.5 px-3 text-right font-mono text-cyan-400">
                        {p.opm_pct}
                      </td>
                    ))}
                  </tr>
                  <tr className="hover:bg-navy-850/50 transition-colors">
                    <td className="py-2.5 px-3 font-semibold text-white">Net Income</td>
                    {report.financials_preview.map((p) => (
                      <td key={p.fiscal_year} className="py-2.5 px-3 text-right font-mono font-medium text-emerald-400">
                        {p.net_income}
                      </td>
                    ))}
                  </tr>
                  <tr className="hover:bg-navy-850/50 transition-colors">
                    <td className="py-2.5 px-3 text-slate-300">Reported EPS</td>
                    {report.financials_preview.map((p) => (
                      <td key={p.fiscal_year} className="py-2.5 px-3 text-right font-mono text-slate-300">
                        {p.eps}
                      </td>
                    ))}
                  </tr>
                  <tr className="hover:bg-navy-850/50 transition-colors bg-navy-950/30">
                    <td className="py-2.5 px-3 font-semibold text-gold-400">Free Cash Flow (FCF)</td>
                    {report.financials_preview.map((p) => (
                      <td key={p.fiscal_year} className="py-2.5 px-3 text-right font-mono font-semibold text-gold-400">
                        {p.free_cash_flow}
                      </td>
                    ))}
                  </tr>
                </tbody>
              </table>
            </div>
          </div>

          {/* DCF Valuation & Scenarios Summary */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
            <div className="bg-navy-900 border border-navy-800 rounded-xl p-5 space-y-4">
              <div className="flex items-center justify-between gap-2 border-b border-navy-800 pb-3">
                <div className="flex items-center gap-2">
                  <Scale className="h-5 w-5 text-gold-accent" />
                  <h2 className="text-base font-bold text-white">
                    {isBfsiModel ? 'BFSI Excess Return Model' : 'DCF Model Architecture'}
                  </h2>
                </div>
                {isBfsiModel && (
                  <span className="text-[10px] font-mono px-2 py-0.5 rounded bg-sky-500/10 text-sky-300 border border-sky-500/20">
                    2-Stage Equity Residual Income
                  </span>
                )}
              </div>
              {isBfsiModel ? (
                <div className="space-y-2.5 text-xs">
                  {report.dcf_summary.book_equity_base && (
                    <div className="flex items-center justify-between p-2.5 rounded bg-navy-950/60 border border-navy-800/80">
                      <span className="text-slate-400">Common Book Equity (BV₀)</span>
                      <span className="font-mono font-semibold text-white whitespace-nowrap">{report.dcf_summary.book_equity_base}</span>
                    </div>
                  )}
                  <div className="flex items-center justify-between p-2.5 rounded bg-navy-950/60 border border-navy-800/80">
                    <span className="text-slate-400">Cost of Equity (Ke)</span>
                    <span className="font-mono font-semibold text-cyan-400">{(keRate * 100).toFixed(1)}%</span>
                  </div>
                  <div className="flex items-center justify-between p-2.5 rounded bg-navy-950/60 border border-navy-800/80">
                    <span className="text-slate-400">Terminal Excess Value</span>
                    <span className="font-mono font-semibold text-slate-200 whitespace-nowrap">
                      {report.dcf_summary.turnaround_mode
                        ? 'TV = ₹0 (Turnaround Guardrail)'
                        : (report.dcf_summary.pv_terminal_value || '—')}
                    </span>
                  </div>
                  <div className="flex items-center justify-between p-2.5 rounded bg-navy-950/60 border border-navy-800/80">
                    <span className="text-slate-400">Equity Value</span>
                    <span className="font-mono font-semibold text-white whitespace-nowrap">
                      {report.dcf_summary.equity_value || report.dcf_summary.enterprise_value}
                    </span>
                  </div>
                  <div className="flex items-center justify-between p-2.5 rounded bg-navy-950/60 border border-navy-800/80">
                    <span className="text-slate-400">Intrinsic Fair Value Per Share</span>
                    <span className="font-mono font-bold text-gold-400 whitespace-nowrap">{report.dcf_summary.intrinsic_value}</span>
                  </div>
                </div>
              ) : (
                <div className="space-y-2.5 text-xs">
                  <div className="flex items-center justify-between p-2.5 rounded bg-navy-950/60 border border-navy-800/80">
                    <span className="text-slate-400">Projected Enterprise Value</span>
                    <span className="font-mono font-semibold text-white whitespace-nowrap">{report.dcf_summary.enterprise_value}</span>
                  </div>
                  <div className="flex items-center justify-between p-2.5 rounded bg-navy-950/60 border border-navy-800/80">
                    <span className="text-slate-400">Net Debt Position</span>
                    <span className="font-mono font-semibold text-slate-200 whitespace-nowrap">{report.dcf_summary.net_debt}</span>
                  </div>
                  <div className="flex items-center justify-between p-2.5 rounded bg-navy-950/60 border border-navy-800/80">
                    <span className="text-slate-400">Weighted Average Cost of Capital (WACC)</span>
                    <span className="font-mono font-semibold text-cyan-400">{(report.dcf_summary.wacc * 100).toFixed(2)}%</span>
                  </div>
                  <div className="flex items-center justify-between p-2.5 rounded bg-navy-950/60 border border-navy-800/80">
                    <span className="text-slate-400">Terminal Growth Rate (g)</span>
                    <span className="font-mono font-semibold text-slate-200">{(report.dcf_summary.terminal_growth_rate * 100).toFixed(2)}%</span>
                  </div>
                  <div className="flex items-center justify-between p-2.5 rounded bg-navy-950/60 border border-navy-800/80">
                    <span className="text-slate-400">Intrinsic Fair Value Per Share</span>
                    <span className="font-mono font-bold text-gold-400 whitespace-nowrap">{report.dcf_summary.intrinsic_value}</span>
                  </div>
                </div>
              )}
            </div>

            {/* Valuation Scenarios */}
            <div className="bg-navy-900 border border-navy-800 rounded-xl p-5 space-y-4">
              <div className="flex items-center gap-2 border-b border-navy-800 pb-3">
                <Layers className="h-5 w-5 text-cyan-400" />
                <h2 className="text-base font-bold text-white">Valuation Scenario Spectrum</h2>
              </div>
              {report.scenarios && Object.keys(report.scenarios).length > 0 ? (() => {
                const worstVal = report.scenarios.worst_case?.fair_value ?? report.scenarios.worst_case_price ?? (report.dcf_intrinsic_value ? report.dcf_intrinsic_value * 0.75 : null);
                const baseVal = report.scenarios.base_case?.fair_value ?? report.scenarios.base_case_price ?? report.dcf_intrinsic_value;
                const bestVal = report.scenarios.best_case?.fair_value ?? report.scenarios.best_case_price ?? (report.dcf_intrinsic_value ? report.dcf_intrinsic_value * 1.30 : null);
                const worstCagr = report.scenarios.worst_case?.cagr_pct ?? report.scenarios.downside_worst_pct;
                const baseCagr = report.scenarios.base_case?.cagr_pct ?? (report.dcf_summary?.growth_rate ? (report.dcf_summary.growth_rate * 100).toFixed(1) : null);
                const bestCagr = report.scenarios.best_case?.cagr_pct ?? report.scenarios.upside_best_pct;

                return (
                  <div className="grid grid-cols-3 gap-3 pt-1">
                    {/* Worst Case */}
                    <div className="p-3 bg-navy-950/70 border border-rose-500/20 rounded-lg text-center space-y-1">
                      <span className="text-[10px] uppercase font-bold text-rose-400">Worst Case</span>
                      <p className="text-base font-bold text-white font-mono mt-1">
                        {formatPerShare(worstVal, report.currency)}
                      </p>
                      <div className="text-[10px] text-slate-400">
                        {worstCagr ? `${worstCagr}% CAGR` : 'Pessimistic'}
                      </div>
                    </div>

                    {/* Base Case */}
                    <div className="p-3 bg-navy-950/70 border border-gold-500/30 rounded-lg text-center space-y-1">
                      <span className="text-[10px] uppercase font-bold text-gold-400">Base Case</span>
                      <p className="text-base font-bold text-gold-300 font-mono mt-1">
                        {formatPerShare(baseVal, report.currency)}
                      </p>
                      <div className="text-[10px] text-slate-400">
                        {baseCagr ? `${baseCagr}% CAGR` : 'Consensus'}
                      </div>
                    </div>

                    {/* Best Case */}
                    <div className="p-3 bg-navy-950/70 border border-emerald-500/20 rounded-lg text-center space-y-1">
                      <span className="text-[10px] uppercase font-bold text-emerald-400">Best Case</span>
                      <p className="text-base font-bold text-white font-mono mt-1">
                        {formatPerShare(bestVal, report.currency)}
                      </p>
                      <div className="text-[10px] text-slate-400">
                        {bestCagr ? `${bestCagr}% CAGR` : 'Optimistic'}
                      </div>
                    </div>
                  </div>
                );
              })() : (
                <div className="p-4 bg-navy-950/50 rounded-lg border border-navy-800 text-xs text-slate-400 text-center">
                  Deterministic 3-scenario bracket calibrated against historical CAGR ({((report.dcf_summary.growth_rate || 0.1) * 100).toFixed(1)}%).
                </div>
              )}

              <div className="p-3 bg-navy-950/40 rounded-lg border border-navy-800/60 text-[11px] text-slate-400 space-y-1">
                <span className="text-slate-300 font-semibold block">Scenario Governance</span>
                Scenarios reflect 3Y trailing margin stability, reinvestment rate, and cost of equity calibrated from live exchange data.
              </div>
            </div>
          </div>

          {/* Institutional Risk Intelligence Scorecard */}
          <div className="bg-navy-900 border border-navy-800 rounded-xl p-5 sm:p-6 space-y-4">
            <div className="flex items-center justify-between border-b border-navy-800 pb-3">
              <div className="flex items-center gap-2">
                <ShieldCheck className="h-5 w-5 text-rose-400" />
                <h2 className="text-base font-bold text-white">Institutional Risk Intelligence Scorecard</h2>
              </div>
              <span className="px-2.5 py-1 rounded text-xs font-bold bg-navy-800 text-cyan-400 border border-navy-700">
                Composite Score: {report.risk_summary.overall_score}/100 ({report.risk_summary.risk_level})
              </span>
            </div>

            {/* 4 Pillars Summary Grid */}
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-3">
              {report.risk_summary.pillars && Object.entries(report.risk_summary.pillars).map(([key, pillar]: [string, any]) => {
                const pillarTitle = key.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
                const levelColor = 
                  pillar.risk_level === 'Low' ? 'text-emerald-400 border-emerald-500/30' :
                  pillar.risk_level === 'High' ? 'text-rose-400 border-rose-500/30' :
                  'text-amber-400 border-amber-500/30';
                
                return (
                  <div key={key} className="p-3.5 bg-navy-950/60 border border-navy-800 rounded-lg space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="text-xs font-semibold text-white">{pillarTitle}</span>
                      <span className={`text-[10px] px-1.5 py-0.5 rounded border font-bold ${levelColor}`}>
                        {pillar.risk_level}
                      </span>
                    </div>
                    <div className="text-lg font-bold text-slate-200 font-mono">
                      {pillar.pillar_score}<span className="text-xs text-slate-500">/100</span>
                    </div>
                    <p className="text-[11px] text-slate-400 leading-tight">
                      {pillar.assessment}
                    </p>
                  </div>
                );
              })}
            </div>

            {/* Grounded Watchpoints */}
            {report.risk_summary.watchpoints && report.risk_summary.watchpoints.length > 0 && (
              <div className="pt-2 space-y-2">
                <span className="text-xs font-bold text-slate-300 uppercase tracking-wider block">
                  Grounded Institutional Watchpoints
                </span>
                <div className="space-y-2">
                  {report.risk_summary.watchpoints.map((wp, idx) => {
                    const sevColor = 
                      wp.severity === 'High' ? 'bg-rose-500/10 text-rose-400 border-rose-500/30' :
                      wp.severity === 'Moderate' ? 'bg-amber-500/10 text-amber-400 border-amber-500/30' :
                      'bg-emerald-500/10 text-emerald-400 border-emerald-500/30';

                    return (
                      <div key={idx} className="p-3 bg-navy-950/80 border border-navy-800/80 rounded-lg flex items-start gap-3">
                        <span className={`px-2 py-0.5 rounded text-[10px] font-bold border uppercase tracking-wider flex-shrink-0 mt-0.5 ${sevColor}`}>
                          {wp.severity}
                        </span>
                        <div className="space-y-0.5 flex-1 min-w-0">
                          <div className="flex items-center gap-2">
                            <span className="text-xs font-bold text-white">{wp.title}</span>
                            <span className="text-[10px] text-slate-500">({wp.category})</span>
                          </div>
                          <p className="text-xs text-slate-300 leading-relaxed">{wp.description}</p>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </div>

          {/* Institutional Disclaimers & Regulatory Notice */}
          <div className="p-4 bg-navy-900/60 border border-navy-800 rounded-xl text-[11px] text-slate-400 space-y-1.5 leading-relaxed">
            <span className="font-semibold text-slate-300 uppercase tracking-wider block text-[10px]">
              Institutional Compliance &amp; SEBI Notice
            </span>
            <p>{report.disclaimer || SEBI_COMPLIANCE_TEXT}</p>
            <p className="text-slate-400 text-[10px]">
              Generated on {new Date(report.generated_at).toLocaleString()} • FinSight AI Architecture v4.0.0
            </p>
          </div>
          <ComplianceFooter compact className="rounded-xl border border-navy-800" />
        </>
      ) : null}
    </div>
  );
};
