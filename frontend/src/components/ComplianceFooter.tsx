'use client';

import React from 'react';
import { ShieldAlert } from 'lucide-react';

export const SEBI_COMPLIANCE_TEXT =
  'FinSight AI is a quantitative research software platform for informational and analytical workflows only. It is not a SEBI-registered Research Analyst (RA) or Investment Adviser (IA), and nothing herein constitutes investment advice or a solicitation to buy or sell securities.';

interface ComplianceFooterProps {
  compact?: boolean;
  className?: string;
}

export const ComplianceFooter: React.FC<ComplianceFooterProps> = ({
  compact = false,
  className = '',
}) => {
  return (
    <footer
      data-testid="sebi-compliance-footer"
      className={`border-t border-navy-800/90 bg-navy-950/90 text-slate-400 ${
        compact ? 'px-4 py-2.5 text-[11px]' : 'px-4 sm:px-6 py-3.5 text-xs'
      } ${className}`}
    >
      <div className="max-w-7xl mx-auto flex items-start gap-2.5 leading-relaxed">
        <ShieldAlert className="h-4 w-4 text-amber-400/90 shrink-0 mt-0.5" />
        <p className="text-slate-400">
          <span className="font-semibold text-slate-300">Regulatory &amp; SEBI Notice:</span>{' '}
          {SEBI_COMPLIANCE_TEXT}
        </p>
      </div>
    </footer>
  );
};
