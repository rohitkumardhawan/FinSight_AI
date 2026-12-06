'use client';

import React, { useState, useEffect, useMemo } from 'react';
import {
  Award,
  TrendingUp,
  TrendingDown,
  RefreshCw,
  CheckCircle2,
  AlertTriangle,
  Users,
  Building2,
  ArrowUpDown,
  ShieldCheck,
  Info,
  Layers,
  Activity,
} from 'lucide-react';
import { API_BASE } from '@/lib/api';
import { cachedFetchJson, peekCachedJson } from '@/lib/dataCache';
import { formatPerShare, normalizeExchange } from '@/lib/formatters';

interface PillarScore {
  id: string;
  name: string;
  weight_pct: number;
  score: number;
  summary: string;
}

interface AnalystConsensus {
  recommendation_key?: string | null;
  analyst_count?: number | null;
  target_mean?: number | null;
  target_high?: number | null;
  target_low?: number | null;
  current_price?: number | null;
  breakdown?: {
    strong_buy: number;
    buy: number;
    hold: number;
    sell: number;
    strong_sell: number;
  };
}

interface RecommendationPayload {
  symbol: string;
  company_name: string;
  currency: string;
  sector: string;
  is_financial_sector: boolean;
  verdict: string;
  rating: string;
  rating_color: string;
  quantitative_signal?: string;
  signal_color?: string;
  score: number;
  composite_score: number;
  current_price: number | null;
  dcf_intrinsic_value: number | null;
  dcf_upside_pct: number;
  analyst_consensus: AnalystConsensus;
  pillars: PillarScore[];
  bull_points: string[];
  bear_points: string[];
  key_metrics_used: Record<string, any>;
  disclaimer: string;
  generated_at: string;
}

interface HolderRow {
  holder_name: string;
  holder_type: string;
  shares: number | null;
  pct_out: number | null;
  value_cr: number | null;
  pct_change: number | null;
  date_reported: string | null;
}

interface InsiderTxRow {
  insider_name: string;
  role: string;
  transaction_type: 'Purchase' | 'Sale' | 'Filing' | string;
  shares: number | null;
  value_cr: number | null;
  date: string | null;
  details: string;
}

interface OwnershipPayload {
  symbol: string;
  company_name: string;
  currency: string;
  unit: string;
  shareholding_pattern: {
    promoters_insiders_pct: number;
    institutions_pct: number;
    institutional_float_pct: number | null;
    public_retail_pct: number;
    institutions_count: number | null;
    has_data: boolean;
  };
  top_institutional_holders: HolderRow[];
  insider_transactions: InsiderTxRow[];
  insider_summary: {
    total_shares_bought: number;
    total_shares_sold: number;
    net_shares: number;
    purchases_count: number;
    sales_count: number;
    net_signal: 'Net Buying' | 'Net Selling' | 'Neutral' | string;
  };
  analyst_consensus?: AnalystConsensus;
  data_note?: string | null;
}

interface VerdictOwnershipViewProps {
  ticker: string;
  onSelectTicker?: (ticker: string) => void;
}

export function toQuantitativeSignal(score?: number | null, fallbackVerdict?: string | null): 'Constructive' | 'Neutral' | 'Cautious' {
  if (score !== undefined && score !== null && Number.isFinite(score)) {
    if (score >= 70) return 'Constructive';
    if (score >= 45) return 'Neutral';
    return 'Cautious';
  }
  const v = (fallbackVerdict || '').toUpperCase();
  if (v === 'CONSTRUCTIVE' || v === 'STRONG BUY' || v === 'BUY') return 'Constructive';
  if (v === 'CAUTIOUS' || v === 'SELL' || v === 'STRONG SELL') return 'Cautious';
  return 'Neutral';
}

export function getRatingBadgeStyles(verdict?: string | null): {
  pill: string;
  text: string;
  stroke: string;
  bar: string;
} {
  const v = (verdict || '').toUpperCase();
  if (v === 'CONSTRUCTIVE' || v === 'STRONG BUY') {
    return {
      pill: 'bg-emerald-500/15 text-emerald-400 border-emerald-500/40',
      text: 'text-emerald-400',
      stroke: '#10b981',
      bar: 'bg-emerald-500',
    };
  }
  if (v === 'BUY') {
    return {
      pill: 'bg-green-500/15 text-green-400 border-green-500/40',
      text: 'text-green-400',
      stroke: '#22c55e',
      bar: 'bg-green-500',
    };
  }
  if (v === 'NEUTRAL' || v === 'HOLD') {
    return {
      pill: 'bg-amber-500/15 text-amber-400 border-amber-500/40',
      text: 'text-amber-400',
      stroke: '#f59e0b',
      bar: 'bg-amber-500',
    };
  }
  if (v === 'CAUTIOUS' || v === 'SELL') {
    return {
      pill: 'bg-rose-500/15 text-rose-400 border-rose-500/40',
      text: 'text-rose-400',
      stroke: '#f43f5e',
      bar: 'bg-rose-500',
    };
  }
  return {
    pill: 'bg-rose-500/15 text-rose-400 border-rose-500/40',
    text: 'text-rose-400',
    stroke: '#f43f5e',
    bar: 'bg-rose-500',
  };
}

function getPillarBarColor(score: number): string {
  if (score >= 75) return 'bg-emerald-500';
  if (score >= 60) return 'bg-sky-400';
  if (score >= 45) return 'bg-amber-400';
  return 'bg-rose-500';
}

export const VerdictOwnershipView: React.FC<VerdictOwnershipViewProps> = ({ ticker }) => {
  const sym = ticker || 'ASIANPAINT.NS';
  const recUrl = `${API_BASE}/companies/${encodeURIComponent(sym)}/recommendation`;
  const ownUrl = `${API_BASE}/companies/${encodeURIComponent(sym)}/ownership`;

  const [recData, setRecData] = useState<RecommendationPayload | null>(() =>
    peekCachedJson<RecommendationPayload>(recUrl)
  );
  const [ownData, setOwnData] = useState<OwnershipPayload | null>(() =>
    peekCachedJson<OwnershipPayload>(ownUrl)
  );
  const [loading, setLoading] = useState<boolean>(
    () => !(peekCachedJson<RecommendationPayload>(recUrl) && peekCachedJson<OwnershipPayload>(ownUrl))
  );
  const [refreshing, setRefreshing] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [recError, setRecError] = useState<string | null>(null);

  const [txSortKey, setTxSortKey] = useState<'date' | 'shares' | 'value_cr'>('date');
  const [txSortAsc, setTxSortAsc] = useState<boolean>(false);

  const requestSeqRef = React.useRef<number>(0);

  const fetchAll = async (forceRefresh: boolean = false) => {
    const reqId = ++requestSeqRef.current;
    const cachedRec = !forceRefresh ? peekCachedJson<RecommendationPayload>(recUrl) : null;
    const cachedOwn = !forceRefresh ? peekCachedJson<OwnershipPayload>(ownUrl) : null;

    if (forceRefresh) {
      setRefreshing(true);
    } else if (!cachedRec || !cachedOwn) {
      if (!cachedRec) setRecData(null);
      if (!cachedOwn) setOwnData(null);
      setLoading(true);
    } else {
      setRecData(cachedRec);
      setOwnData(cachedOwn);
      setLoading(false);
    }
    setError(null);
    setRecError(null);

    let timeoutHandle: ReturnType<typeof setTimeout> | null = null;
    try {
      const timeoutPromise = new Promise<never>((_, reject) => {
        timeoutHandle = setTimeout(() => {
          reject(new Error('Request timed out after 20s while loading Verdict & Ownership. Click Retry.'));
        }, 20000);
      });

      const [recRes, ownRes] = (await Promise.race([
        Promise.allSettled([
          cachedRec
            ? Promise.resolve(cachedRec)
            : cachedFetchJson<RecommendationPayload>(
                forceRefresh ? `${recUrl}?refresh=true` : recUrl,
                { forceRefresh, timeoutMs: 20000 }
              ),
          cachedOwn
            ? Promise.resolve(cachedOwn)
            : cachedFetchJson<OwnershipPayload>(
                forceRefresh ? `${ownUrl}?refresh=true` : ownUrl,
                { forceRefresh, timeoutMs: 20000 }
              ),
        ]),
        timeoutPromise,
      ])) as [PromiseSettledResult<RecommendationPayload>, PromiseSettledResult<OwnershipPayload>];

      if (requestSeqRef.current !== reqId) return;

      if (recRes.status === 'fulfilled') {
        setRecData(recRes.value);
      } else {
        setRecError(recRes.reason?.message || 'Quantitative verdict unavailable.');
      }
      if (ownRes.status === 'fulfilled') {
        setOwnData(ownRes.value);
      }

      if (recRes.status === 'rejected' && ownRes.status === 'rejected') {
        const msg =
          recRes.reason?.message ||
          ownRes.reason?.message ||
          'Unable to load Quantitative Verdict & Ownership intelligence.';
        setError(msg);
      }
    } catch (err: any) {
      if (requestSeqRef.current !== reqId) return;
      const msg = err?.message || 'Failed to load Verdict & Ownership data.';
      setError(msg);
      setRecError((prev) => prev || msg);
    } finally {
      if (timeoutHandle) clearTimeout(timeoutHandle);
      if (requestSeqRef.current === reqId) {
        setLoading(false);
        setRefreshing(false);
      }
    }
  };

  useEffect(() => {
    fetchAll(false);
    return () => {
      requestSeqRef.current += 1;
    };
  }, [sym]);

  const sortedInsiderTxs = useMemo(() => {
    const txs = ownData?.insider_transactions || [];
    return [...txs].sort((a, b) => {
      let cmp = 0;
      if (txSortKey === 'date') {
        cmp = (a.date || '').localeCompare(b.date || '');
      } else if (txSortKey === 'shares') {
        cmp = (a.shares || 0) - (b.shares || 0);
      } else {
        cmp = (a.value_cr || 0) - (b.value_cr || 0);
      }
      return txSortAsc ? cmp : -cmp;
    });
  }, [ownData?.insider_transactions, txSortKey, txSortAsc]);

  const handleSortTx = (key: 'date' | 'shares' | 'value_cr') => {
    if (txSortKey === key) {
      setTxSortAsc((prev) => !prev);
    } else {
      setTxSortKey(key);
      setTxSortAsc(false);
    }
  };

  if (loading && !recData && !ownData) {
    return (
      <div className="space-y-6">
        <div className="bg-[#11141B] border border-white/[0.07] rounded-xl p-6 animate-pulse space-y-4">
          <div className="flex items-center justify-between">
            <div className="h-7 w-64 bg-white/[0.06] rounded-md" />
            <div className="h-8 w-32 bg-white/[0.06] rounded-full" />
          </div>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div className="h-36 bg-white/[0.04] rounded-xl" />
            <div className="h-36 bg-white/[0.04] rounded-xl md:col-span-2" />
          </div>
        </div>
        <div className="bg-[#11141B] border border-white/[0.07] rounded-xl p-6 animate-pulse space-y-3">
          <div className="h-6 w-56 bg-white/[0.06] rounded-md" />
          <div className="h-40 bg-white/[0.03] rounded-xl" />
        </div>
      </div>
    );
  }

  if (error && !recData && !ownData) {
    return (
      <div className="bg-[#11141B] border border-white/[0.08] rounded-xl p-8 text-center space-y-4 shadow-xl">
        <div className="h-12 w-12 rounded-full bg-rose-500/10 border border-rose-500/30 text-rose-400 flex items-center justify-center mx-auto">
          <AlertTriangle className="h-6 w-6" />
        </div>
        <h3 className="text-lg font-bold text-white">Verdict & Ownership Unavailable</h3>
        <p className="text-sm text-slate-300 max-w-md mx-auto">{error}</p>
        <button
          onClick={() => fetchAll(true)}
          className="inline-flex items-center gap-2 px-5 py-2.5 rounded-lg bg-white/[0.05] hover:bg-white/[0.1] text-sky-400 border border-sky-500/30 text-sm font-semibold transition-all"
        >
          <RefreshCw className="h-4 w-4" />
          Retry Analysis
        </button>
      </div>
    );
  }

  const currency = recData?.currency || ownData?.currency || (sym.endsWith('.NS') ? 'INR' : 'USD');
  const unitLabel = ownData?.unit || (currency === 'INR' ? '₹ Cr' : '$ M');
  const quantSignal = recData
    ? recData.quantitative_signal || toQuantitativeSignal(recData.score, recData.verdict)
    : undefined;
  const styles = getRatingBadgeStyles(quantSignal || recData?.verdict);
  const scoreVal = recData?.score ?? 50;

  // SVG Semi-circle gauge geometry
  const radius = 56;
  const circumference = Math.PI * radius;
  const clampedScore = Math.max(0, Math.min(100, scoreVal));
  const strokeDashoffset = circumference * (1 - clampedScore / 100);

  // Shareholding Donut geometry
  const sh = ownData?.shareholding_pattern;
  const promotersPct = sh?.promoters_insiders_pct ?? 0;
  const instPct = sh?.institutions_pct ?? 0;
  const publicPct = sh?.public_retail_pct ?? 100;
  const donutR = 44;
  const donutCirc = 2 * Math.PI * donutR;
  const seg1Len = (promotersPct / 100) * donutCirc;
  const seg2Len = (instPct / 100) * donutCirc;
  const seg3Len = Math.max(0, donutCirc - seg1Len - seg2Len);

  // Consensus votes
  const consensus = recData?.analyst_consensus || ownData?.analyst_consensus;
  const bd = consensus?.breakdown;
  const totalVotes = bd
    ? bd.strong_buy + bd.buy + bd.hold + bd.sell + bd.strong_sell
    : 0;

  const insiderSum = ownData?.insider_summary;
  const netSignal = insiderSum?.net_signal || 'Neutral';
  const netSignalClass =
    netSignal === 'Net Buying'
      ? 'bg-emerald-500/15 text-emerald-400 border-emerald-500/30'
      : netSignal === 'Net Selling'
      ? 'bg-rose-500/15 text-rose-400 border-rose-500/30'
      : 'bg-slate-500/15 text-slate-300 border-white/[0.12]';

  return (
    <div className="space-y-6">
      {/* Header Strip */}
      <div className="bg-[#11141B] border border-white/[0.07] rounded-xl p-5 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <div className="p-2.5 rounded-lg bg-sky-500/10 border border-sky-500/25 text-sky-400">
            <Award className="h-6 w-6" />
          </div>
          <div>
            <div className="flex items-center gap-2 flex-wrap">
              <h1 className="text-xl font-bold text-white tracking-tight">
                {recData?.company_name || ownData?.company_name || sym}
              </h1>
              <span className="px-2 py-0.5 rounded text-xs font-mono font-bold bg-white/[0.05] text-sky-400 border border-white/[0.08]">
                {sym}
              </span>
              <span className="px-2 py-0.5 rounded text-[11px] font-mono bg-white/[0.04] text-slate-300 border border-white/[0.07]">
                {normalizeExchange('', sym)}
              </span>
              {recData?.is_financial_sector && (
                <span className="px-2 py-0.5 rounded text-[11px] font-mono bg-amber-500/10 text-amber-300 border border-amber-500/25">
                  Banking / Financial Model
                </span>
              )}
            </div>
            <p className="text-xs text-slate-400 mt-0.5">
              5-Pillar Quantitative Rating, Shareholding Structure & Institutional / Insider Activity
            </p>
          </div>
        </div>

        <button
          onClick={() => fetchAll(true)}
          disabled={refreshing}
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg bg-white/[0.04] hover:bg-white/[0.08] text-slate-200 border border-white/[0.08] text-xs font-medium transition-colors self-start sm:self-auto"
        >
          <RefreshCw className={`h-3.5 w-3.5 text-sky-400 ${refreshing ? 'animate-spin' : ''}`} />
          <span>{refreshing ? 'Refreshing...' : 'Refresh Verdict'}</span>
        </button>
      </div>

      {/* SECTION A: QUANTITATIVE RECOMMENDATION CARD */}
      {!recData && recError ? (
        <div className="bg-[#11141B] border border-white/[0.08] rounded-xl p-6 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div className="flex items-start gap-3">
            <AlertTriangle className="h-5 w-5 text-amber-400 flex-shrink-0 mt-0.5" />
            <div>
              <h3 className="text-sm font-bold text-white">Quantitative Verdict Temporarily Unavailable</h3>
              <p className="text-xs text-slate-400 mt-0.5">{recError}</p>
            </div>
          </div>
          <button
            onClick={() => fetchAll(true)}
            className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-white/[0.05] hover:bg-white/[0.1] text-sky-400 border border-sky-500/30 text-xs font-semibold self-start sm:self-auto"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Retry Rating
          </button>
        </div>
      ) : recData && (
        <div className="bg-[#11141B] border border-white/[0.07] rounded-xl p-5 sm:p-6 space-y-6 shadow-[0_1px_0_0_rgba(255,255,255,0.04)_inset]">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 border-b border-white/[0.06] pb-4">
            <div>
              <span className="text-[10px] font-mono uppercase tracking-wider text-sky-400 font-semibold">
                Section A • Quantitative Scoring Model
              </span>
              <h2 className="text-base sm:text-lg font-bold text-white mt-0.5">
                Quantitative Multi-Factor Scorecard (Informational Only)
              </h2>
            </div>
            <span
              className={`inline-flex items-center gap-2 px-4 py-1.5 rounded-full text-sm font-mono font-bold border ${styles.pill} self-start sm:self-auto`}
            >
              <span>{quantSignal || toQuantitativeSignal(recData.score, recData.verdict)}</span>
              <span className="opacity-75">•</span>
              <span className="tabular-nums">{recData.score.toFixed(1)}/100</span>
            </span>
          </div>

          {/* Gauge + Target Prices Row */}
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-center">
            {/* Semi-Circle 0-100 Score Gauge */}
            <div className="lg:col-span-4 bg-[#0C0E14] border border-white/[0.06] rounded-xl p-5 flex flex-col items-center justify-center">
              <svg viewBox="0 0 140 86" className="w-44 h-28 overflow-visible">
                <path
                  d="M 14 74 A 56 56 0 0 1 126 74"
                  fill="none"
                  stroke="rgba(255,255,255,0.08)"
                  strokeWidth="12"
                  strokeLinecap="round"
                />
                <path
                  d="M 14 74 A 56 56 0 0 1 126 74"
                  fill="none"
                  stroke={styles.stroke}
                  strokeWidth="12"
                  strokeLinecap="round"
                  strokeDasharray={circumference}
                  strokeDashoffset={strokeDashoffset}
                  style={{ transition: 'stroke-dashoffset 0.6s ease' }}
                />
                <text
                  x="70"
                  y="62"
                  textAnchor="middle"
                  className="fill-white font-mono font-bold text-2xl tabular-nums"
                >
                  {recData.score.toFixed(0)}
                </text>
                <text
                  x="70"
                  y="78"
                  textAnchor="middle"
                  className="fill-slate-400 font-mono text-[9px] uppercase tracking-wider"
                >
                  Composite / 100
                </text>
              </svg>

              <div className="w-full flex items-center justify-between text-[10px] font-mono text-slate-500 mt-1 px-2">
                <span>0 (CAUTIOUS)</span>
                <span>50 (NEUTRAL)</span>
                <span>100 (CONSTRUCTIVE)</span>
              </div>
            </div>

            {/* Valuation Anchors: CMP vs DCF Fair Value vs Street Consensus */}
            <div className="lg:col-span-8 grid grid-cols-1 sm:grid-cols-3 gap-4">
              <div className="bg-[#0C0E14] border border-white/[0.06] rounded-xl p-4 space-y-1">
                <span className="text-[11px] font-mono uppercase tracking-wider text-slate-400">
                  Current Market Price
                </span>
                <div className="text-2xl font-bold font-mono text-white tabular-nums">
                  {recData.current_price != null
                    ? formatPerShare(recData.current_price, currency)
                    : '—'}
                </div>
                <p className="text-[11px] text-slate-400">
                  P/E:{' '}
                  <strong className="text-slate-200 font-mono">
                    {recData.key_metrics_used?.trailing_pe != null
                      ? `${Number(recData.key_metrics_used.trailing_pe).toFixed(1)}x`
                      : 'N/A'}
                  </strong>
                </p>
              </div>

              <div className="bg-[#0C0E14] border border-white/[0.06] rounded-xl p-4 space-y-1">
                <span className="text-[11px] font-mono uppercase tracking-wider text-slate-400">
                  DCF Intrinsic Value
                </span>
                <div className="text-2xl font-bold font-mono text-sky-400 tabular-nums">
                  {recData.dcf_intrinsic_value != null
                    ? formatPerShare(recData.dcf_intrinsic_value, currency)
                    : '—'}
                </div>
                <p
                  className={`text-[11px] font-mono font-semibold tabular-nums ${
                    recData.dcf_upside_pct >= 0 ? 'text-emerald-400' : 'text-rose-400'
                  }`}
                >
                  {recData.dcf_upside_pct >= 0 ? '+' : ''}
                  {recData.dcf_upside_pct.toFixed(1)}% implied{' '}
                  {recData.dcf_upside_pct >= 0 ? 'upside' : 'downside'}
                </p>
              </div>

              <div className="bg-[#0C0E14] border border-white/[0.06] rounded-xl p-4 space-y-1">
                <span className="text-[11px] font-mono uppercase tracking-wider text-slate-400">
                  Street Consensus Target
                </span>
                <div className="text-2xl font-bold font-mono text-amber-300 tabular-nums">
                  {consensus?.target_mean != null
                    ? formatPerShare(consensus.target_mean, currency)
                    : 'N/A'}
                </div>
                <p className="text-[11px] text-slate-400 font-mono">
                  {consensus?.target_low != null && consensus?.target_high != null
                    ? `Range: ${formatPerShare(consensus.target_low, currency)} – ${formatPerShare(
                        consensus.target_high,
                        currency
                      )}`
                    : consensus?.analyst_count
                    ? `${consensus.analyst_count} analysts covering`
                    : 'No analyst target data'}
                </p>
              </div>
            </div>
          </div>

          {/* 5-Pillar Score Breakdown */}
          <div className="space-y-3">
            <h3 className="text-xs font-mono uppercase tracking-wider text-slate-300 font-semibold flex items-center gap-2">
              <Layers className="h-3.5 w-3.5 text-sky-400" />
              <span>5-Pillar Quantitative Score Breakdown</span>
            </h3>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3.5">
              {recData.pillars.map((pillar) => (
                <div
                  key={pillar.id}
                  className="bg-[#0C0E14] border border-white/[0.06] rounded-xl p-4 space-y-2"
                  title={pillar.summary}
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 min-w-0">
                      <span className="text-xs font-semibold text-white truncate">
                        {pillar.name}
                      </span>
                      <span className="px-1.5 py-0.5 rounded bg-white/[0.04] border border-white/[0.08] text-[10px] font-mono text-slate-400">
                        {pillar.weight_pct}% wt
                      </span>
                    </div>
                    <span className="text-sm font-bold font-mono text-white tabular-nums">
                      {pillar.score.toFixed(0)}
                      <span className="text-slate-500 text-xs">/100</span>
                    </span>
                  </div>
                  <div className="h-2 w-full rounded-full bg-white/[0.06] overflow-hidden">
                    <div
                      className={`h-full rounded-full transition-all duration-500 ${getPillarBarColor(
                        pillar.score
                      )}`}
                      style={{ width: `${Math.max(4, Math.min(100, pillar.score))}%` }}
                    />
                  </div>
                  <p className="text-[11px] font-mono text-slate-400 truncate">{pillar.summary}</p>
                </div>
              ))}
            </div>
          </div>

          {/* Bull Case vs Bear Case */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div className="bg-emerald-950/15 border border-emerald-500/25 rounded-xl p-4 space-y-3">
              <div className="flex items-center gap-2 text-emerald-400 font-semibold text-sm">
                <TrendingUp className="h-4 w-4" />
                <span>Data-Backed Bull Case (Pros)</span>
              </div>
              <ul className="space-y-2.5">
                {recData.bull_points.map((pt, idx) => (
                  <li key={idx} className="flex items-start gap-2.5 text-xs text-slate-200 leading-relaxed">
                    <CheckCircle2 className="h-4 w-4 text-emerald-400 flex-shrink-0 mt-0.5" />
                    <span>{pt}</span>
                  </li>
                ))}
              </ul>
            </div>

            <div className="bg-rose-950/15 border border-rose-500/25 rounded-xl p-4 space-y-3">
              <div className="flex items-center gap-2 text-rose-400 font-semibold text-sm">
                <TrendingDown className="h-4 w-4" />
                <span>Key Risks / Bear Case (Cons)</span>
              </div>
              <ul className="space-y-2.5">
                {recData.bear_points.map((pt, idx) => (
                  <li key={idx} className="flex items-start gap-2.5 text-xs text-slate-200 leading-relaxed">
                    <AlertTriangle className="h-4 w-4 text-rose-400 flex-shrink-0 mt-0.5" />
                    <span>{pt}</span>
                  </li>
                ))}
              </ul>
            </div>
          </div>

          {/* Wall Street / Analyst Consensus Bar */}
          <div className="bg-[#0C0E14] border border-white/[0.06] rounded-xl p-4 space-y-3">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
              <span className="text-xs font-semibold text-white flex items-center gap-2">
                <Activity className="h-3.5 w-3.5 text-sky-400" />
                <span>Street / Institutional Analyst Consensus</span>
              </span>
              {totalVotes > 0 ? (
                <span className="text-[11px] font-mono text-slate-400">
                  {totalVotes} Analyst Ratings • Consensus:{' '}
                  <strong className="text-white uppercase">
                    {(consensus?.recommendation_key || 'N/A').replace(/_/g, ' ')}
                  </strong>
                </span>
              ) : (
                <span className="text-[11px] font-mono text-slate-400">
                  No active institutional sell-side ratings reported
                </span>
              )}
            </div>

            {totalVotes > 0 && bd ? (
              <>
                <div className="h-3 w-full rounded-full overflow-hidden flex bg-white/[0.05]">
                  {bd.strong_buy > 0 && (
                    <div
                      className="bg-emerald-500 h-full"
                      style={{ width: `${(bd.strong_buy / totalVotes) * 100}%` }}
                      title={`Strong Buy: ${bd.strong_buy}`}
                    />
                  )}
                  {bd.buy > 0 && (
                    <div
                      className="bg-green-400 h-full"
                      style={{ width: `${(bd.buy / totalVotes) * 100}%` }}
                      title={`Buy: ${bd.buy}`}
                    />
                  )}
                  {bd.hold > 0 && (
                    <div
                      className="bg-amber-400 h-full"
                      style={{ width: `${(bd.hold / totalVotes) * 100}%` }}
                      title={`Hold: ${bd.hold}`}
                    />
                  )}
                  {bd.sell > 0 && (
                    <div
                      className="bg-orange-500 h-full"
                      style={{ width: `${(bd.sell / totalVotes) * 100}%` }}
                      title={`Sell: ${bd.sell}`}
                    />
                  )}
                  {bd.strong_sell > 0 && (
                    <div
                      className="bg-rose-500 h-full"
                      style={{ width: `${(bd.strong_sell / totalVotes) * 100}%` }}
                      title={`Strong Sell: ${bd.strong_sell}`}
                    />
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-4 text-[11px] font-mono text-slate-300">
                  <span className="flex items-center gap-1.5">
                    <span className="h-2 w-2 rounded-full bg-emerald-500" />
                    Strong Buy: <strong>{bd.strong_buy}</strong>
                  </span>
                  <span className="flex items-center gap-1.5">
                    <span className="h-2 w-2 rounded-full bg-green-400" />
                    Buy: <strong>{bd.buy}</strong>
                  </span>
                  <span className="flex items-center gap-1.5">
                    <span className="h-2 w-2 rounded-full bg-amber-400" />
                    Hold: <strong>{bd.hold}</strong>
                  </span>
                  <span className="flex items-center gap-1.5">
                    <span className="h-2 w-2 rounded-full bg-orange-500" />
                    Sell: <strong>{bd.sell}</strong>
                  </span>
                  <span className="flex items-center gap-1.5">
                    <span className="h-2 w-2 rounded-full bg-rose-500" />
                    Strong Sell: <strong>{bd.strong_sell}</strong>
                  </span>
                </div>
              </>
            ) : null}
          </div>

          {/* Subtle Disclaimer */}
          <div className="flex items-start gap-2 px-3.5 py-2.5 rounded-lg bg-white/[0.02] border border-white/[0.05] text-[11px] text-slate-400">
            <ShieldCheck className="h-4 w-4 text-slate-400 flex-shrink-0 mt-0.5" />
            <span>{recData.disclaimer}</span>
          </div>
        </div>
      )}

      {/* SECTION B: SHAREHOLDING PATTERN & INSIDER ACTIVITY */}
      {ownData && (
        <div className="bg-[#11141B] border border-white/[0.07] rounded-xl p-5 sm:p-6 space-y-6 shadow-[0_1px_0_0_rgba(255,255,255,0.04)_inset]">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 border-b border-white/[0.06] pb-4">
            <div>
              <span className="text-[10px] font-mono uppercase tracking-wider text-sky-400 font-semibold">
                Section B • Ownership & Smart Money Flow
              </span>
              <h2 className="text-base sm:text-lg font-bold text-white mt-0.5">
                Shareholding Pattern & Insider / Institutional Activity
              </h2>
            </div>
            {sh?.institutions_count != null && (
              <span className="px-3 py-1 rounded-lg bg-white/[0.04] border border-white/[0.08] text-xs font-mono text-slate-300 self-start sm:self-auto">
                {sh.institutions_count.toLocaleString()} Reporting Institutions
              </span>
            )}
          </div>

          {/* Shareholding Donut + Stacked Bar */}
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-center">
            <div className="lg:col-span-4 bg-[#0C0E14] border border-white/[0.06] rounded-xl p-5 flex items-center justify-center gap-6">
              <svg viewBox="0 0 112 112" className="w-28 h-28 flex-shrink-0 -rotate-90">
                <circle
                  cx="56"
                  cy="56"
                  r={donutR}
                  fill="none"
                  stroke="rgba(255,255,255,0.06)"
                  strokeWidth="14"
                />
                {seg1Len > 0 && (
                  <circle
                    cx="56"
                    cy="56"
                    r={donutR}
                    fill="none"
                    stroke="#38bdf8"
                    strokeWidth="14"
                    strokeDasharray={`${seg1Len} ${donutCirc}`}
                    strokeDashoffset={0}
                  />
                )}
                {seg2Len > 0 && (
                  <circle
                    cx="56"
                    cy="56"
                    r={donutR}
                    fill="none"
                    stroke="#fbbf24"
                    strokeWidth="14"
                    strokeDasharray={`${seg2Len} ${donutCirc}`}
                    strokeDashoffset={-seg1Len}
                  />
                )}
                {seg3Len > 0 && (
                  <circle
                    cx="56"
                    cy="56"
                    r={donutR}
                    fill="none"
                    stroke="#64748b"
                    strokeWidth="14"
                    strokeDasharray={`${seg3Len} ${donutCirc}`}
                    strokeDashoffset={-(seg1Len + seg2Len)}
                  />
                )}
              </svg>
              <div className="space-y-2 text-xs font-mono">
                <div className="flex items-center justify-between gap-4">
                  <span className="flex items-center gap-1.5 text-slate-300">
                    <span className="h-2.5 w-2.5 rounded-sm bg-sky-400" />
                    Promoters
                  </span>
                  <strong className="text-white tabular-nums">{promotersPct.toFixed(2)}%</strong>
                </div>
                <div className="flex items-center justify-between gap-4">
                  <span className="flex items-center gap-1.5 text-slate-300">
                    <span className="h-2.5 w-2.5 rounded-sm bg-amber-400" />
                    Institutions
                  </span>
                  <strong className="text-white tabular-nums">{instPct.toFixed(2)}%</strong>
                </div>
                <div className="flex items-center justify-between gap-4">
                  <span className="flex items-center gap-1.5 text-slate-300">
                    <span className="h-2.5 w-2.5 rounded-sm bg-slate-500" />
                    Public
                  </span>
                  <strong className="text-white tabular-nums">{publicPct.toFixed(2)}%</strong>
                </div>
              </div>
            </div>

            <div className="lg:col-span-8 bg-[#0C0E14] border border-white/[0.06] rounded-xl p-5 space-y-4">
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-1 text-xs">
                <span className="font-semibold text-white">Capital Structure Ownership Distribution</span>
                {sh?.institutional_float_pct != null && (
                  <span className="font-mono text-slate-400">
                    Institutional Float Held: <strong className="text-slate-200">{sh.institutional_float_pct.toFixed(2)}%</strong>
                  </span>
                )}
              </div>

              <div className="h-4 w-full rounded-lg overflow-hidden flex bg-white/[0.05]">
                <div
                  className="bg-sky-400 h-full"
                  style={{ width: `${promotersPct}%` }}
                  title={`Promoters / Insiders: ${promotersPct.toFixed(2)}%`}
                />
                <div
                  className="bg-amber-400 h-full"
                  style={{ width: `${instPct}%` }}
                  title={`Institutions (FII/DII): ${instPct.toFixed(2)}%`}
                />
                <div
                  className="bg-slate-500 h-full"
                  style={{ width: `${publicPct}%` }}
                  title={`Public / Retail: ${publicPct.toFixed(2)}%`}
                />
              </div>

              {/* Insider Summary Pills */}
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 pt-1">
                <div className="bg-[#11141B] border border-white/[0.06] rounded-lg px-3.5 py-2.5">
                  <span className="text-[10px] font-mono uppercase text-slate-400 block">
                    Insider Shares Purchased
                  </span>
                  <span className="text-sm font-bold font-mono text-emerald-400 tabular-nums">
                    {(insiderSum?.total_shares_bought || 0).toLocaleString()}
                  </span>
                  <span className="text-[10px] font-mono text-slate-500 ml-1.5">
                    ({insiderSum?.purchases_count || 0} tx)
                  </span>
                </div>
                <div className="bg-[#11141B] border border-white/[0.06] rounded-lg px-3.5 py-2.5">
                  <span className="text-[10px] font-mono uppercase text-slate-400 block">
                    Insider Shares Sold
                  </span>
                  <span className="text-sm font-bold font-mono text-rose-400 tabular-nums">
                    {(insiderSum?.total_shares_sold || 0).toLocaleString()}
                  </span>
                  <span className="text-[10px] font-mono text-slate-500 ml-1.5">
                    ({insiderSum?.sales_count || 0} tx)
                  </span>
                </div>
                <div className="bg-[#11141B] border border-white/[0.06] rounded-lg px-3.5 py-2.5 flex items-center justify-between">
                  <div>
                    <span className="text-[10px] font-mono uppercase text-slate-400 block">
                      Net Insider Signal
                    </span>
                    <span className="text-xs font-mono text-slate-300 tabular-nums">
                      Net: {(insiderSum?.net_shares || 0) >= 0 ? '+' : ''}
                      {(insiderSum?.net_shares || 0).toLocaleString()} sh
                    </span>
                  </div>
                  <span
                    className={`px-2.5 py-1 rounded-full text-[11px] font-mono font-bold border ${netSignalClass}`}
                  >
                    {netSignal}
                  </span>
                </div>
              </div>
            </div>
          </div>

          {/* Insider Buying & Selling Activity Table */}
          <div className="space-y-3">
            <h3 className="text-xs font-mono uppercase tracking-wider text-slate-300 font-semibold flex items-center gap-2">
              <Users className="h-3.5 w-3.5 text-sky-400" />
              <span>Recent Insider Buying & Selling Disclosures</span>
            </h3>

            {sortedInsiderTxs.length === 0 ? (
              <div className="bg-[#0C0E14] border border-white/[0.06] rounded-xl p-5 flex items-center gap-3 text-xs text-slate-400">
                <Info className="h-4 w-4 text-sky-400 flex-shrink-0" />
                <span>
                  {ownData.data_note ||
                    'Recent exchange insider filings not available via Yahoo Finance for this ticker'}
                </span>
              </div>
            ) : (
              <div className="overflow-x-auto bg-[#0C0E14] border border-white/[0.06] rounded-xl">
                <table className="w-full text-xs text-left">
                  <thead>
                    <tr className="border-b border-white/[0.06] text-slate-400 text-[11px] font-mono uppercase">
                      <th className="py-2.5 px-3 font-semibold">Insider / Entity</th>
                      <th className="py-2.5 px-3 font-semibold">Role</th>
                      <th className="py-2.5 px-3 font-semibold">Type</th>
                      <th
                        onClick={() => handleSortTx('shares')}
                        className="py-2.5 px-3 text-right font-semibold cursor-pointer hover:text-white select-none"
                      >
                        <span className="inline-flex items-center gap-1">
                          Shares <ArrowUpDown className="h-3 w-3" />
                        </span>
                      </th>
                      <th
                        onClick={() => handleSortTx('value_cr')}
                        className="py-2.5 px-3 text-right font-semibold cursor-pointer hover:text-white select-none"
                      >
                        <span className="inline-flex items-center gap-1">
                          Value ({unitLabel}) <ArrowUpDown className="h-3 w-3" />
                        </span>
                      </th>
                      <th
                        onClick={() => handleSortTx('date')}
                        className="py-2.5 px-3 text-right font-semibold cursor-pointer hover:text-white select-none"
                      >
                        <span className="inline-flex items-center gap-1">
                          Date <ArrowUpDown className="h-3 w-3" />
                        </span>
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-white/[0.04] font-mono tabular-nums">
                    {sortedInsiderTxs.map((tx, idx) => {
                      const isBuy = tx.transaction_type === 'Purchase';
                      const isSale = tx.transaction_type === 'Sale';
                      const badgeCls = isBuy
                        ? 'bg-emerald-500/15 text-emerald-400 border-emerald-500/30'
                        : isSale
                        ? 'bg-rose-500/15 text-rose-400 border-rose-500/30'
                        : 'bg-white/[0.05] text-slate-300 border-white/[0.1]';
                      return (
                        <tr key={idx} className="hover:bg-white/[0.02] transition-colors">
                          <td className="py-2.5 px-3 font-sans font-medium text-slate-200 max-w-[240px] truncate">
                            {tx.insider_name}
                          </td>
                          <td className="py-2.5 px-3 font-sans text-slate-400">{tx.role}</td>
                          <td className="py-2.5 px-3">
                            <span className={`px-2 py-0.5 rounded text-[10px] font-bold border ${badgeCls}`}>
                              {tx.transaction_type}
                            </span>
                          </td>
                          <td className="py-2.5 px-3 text-right text-slate-200">
                            {tx.shares != null ? tx.shares.toLocaleString() : '—'}
                          </td>
                          <td className="py-2.5 px-3 text-right text-slate-200">
                            {tx.value_cr != null ? tx.value_cr.toFixed(2) : '—'}
                          </td>
                          <td className="py-2.5 px-3 text-right text-slate-400">
                            {tx.date || '—'}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {/* Top Institutional & Mutual Fund Holders Table */}
          <div className="space-y-3">
            <h3 className="text-xs font-mono uppercase tracking-wider text-slate-300 font-semibold flex items-center gap-2">
              <Building2 className="h-3.5 w-3.5 text-amber-400" />
              <span>Top Institutional & Mutual Fund Holders</span>
            </h3>

            {ownData.top_institutional_holders.length === 0 ? (
              <div className="bg-[#0C0E14] border border-white/[0.06] rounded-xl p-5 flex items-center gap-3 text-xs text-slate-400">
                <Info className="h-4 w-4 text-amber-400 flex-shrink-0" />
                <span>
                  Detailed institutional & mutual fund holder breakdowns are not itemized via Yahoo Finance for this ticker (aggregate institutional stake:{' '}
                  <strong className="text-slate-200">{instPct.toFixed(2)}%</strong>).
                </span>
              </div>
            ) : (
              <div className="overflow-x-auto bg-[#0C0E14] border border-white/[0.06] rounded-xl">
                <table className="w-full text-xs text-left">
                  <thead>
                    <tr className="border-b border-white/[0.06] text-slate-400 text-[11px] font-mono uppercase">
                      <th className="py-2.5 px-3 font-semibold">Holder Name</th>
                      <th className="py-2.5 px-3 font-semibold">Type</th>
                      <th className="py-2.5 px-3 text-right font-semibold">% Stake</th>
                      <th className="py-2.5 px-3 text-right font-semibold">Shares</th>
                      <th className="py-2.5 px-3 text-right font-semibold">Value ({unitLabel})</th>
                      <th className="py-2.5 px-3 text-right font-semibold">Report Date</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-white/[0.04] font-mono tabular-nums">
                    {ownData.top_institutional_holders.map((holder, idx) => (
                      <tr key={idx} className="hover:bg-white/[0.02] transition-colors">
                        <td className="py-2.5 px-3 font-sans font-medium text-slate-200">
                          {holder.holder_name}
                        </td>
                        <td className="py-2.5 px-3">
                          <span className="px-2 py-0.5 rounded text-[10px] bg-white/[0.04] text-slate-300 border border-white/[0.08]">
                            {holder.holder_type}
                          </span>
                        </td>
                        <td className="py-2.5 px-3 text-right text-sky-400 font-semibold">
                          {holder.pct_out != null ? `${holder.pct_out.toFixed(2)}%` : '—'}
                        </td>
                        <td className="py-2.5 px-3 text-right text-slate-200">
                          {holder.shares != null ? holder.shares.toLocaleString() : '—'}
                        </td>
                        <td className="py-2.5 px-3 text-right text-slate-200">
                          {holder.value_cr != null ? holder.value_cr.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : '—'}
                        </td>
                        <td className="py-2.5 px-3 text-right text-slate-400">
                          {holder.date_reported || '—'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
};
