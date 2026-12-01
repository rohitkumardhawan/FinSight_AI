import { NextResponse } from 'next/server';
import { sql } from '@/lib/db';

export const dynamic = 'force-dynamic';

const BACKEND_BASE = (process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000')
  .replace(/\/api\/?$/, '')
  .replace(/\/$/, '');

export async function GET() {
  const start = Date.now();
  if (process.env.DATABASE_URL) {
    try {
      const rows = await sql`
        SELECT 
          NOW() as current_time, 
          current_database() as database,
          current_user as user,
          version() as version
      `;
      const latency = Date.now() - start;

      return NextResponse.json({
        status: 'connected',
        service: 'Neon Lakebase Postgres',
        branch: process.env.NEON_BRANCH || 'production',
        branch_id: process.env.NEON_BRANCH_ID || 'br-gentle-hat-beg2xire',
        database: rows[0].database,
        latency_ms: latency,
        postgres_version: String(rows[0].version).split(',')[0],
        server_time: rows[0].current_time,
      });
    } catch {
      // Fall through to backend health proxy when direct serverless SQL env is unreachable
    }
  }

  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 5000);
    const res = await fetch(`${BACKEND_BASE}/health`, {
      cache: 'no-store',
      signal: controller.signal,
    }).finally(() => clearTimeout(timer));

    if (res.ok) {
      const data = await res.json().catch(() => ({}));
      return NextResponse.json({
        status: data.database === 'connected' ? 'connected' : 'standby',
        service: 'Neon Lakebase Postgres (via API)',
        branch: process.env.NEON_BRANCH || 'production',
        latency_ms: Date.now() - start,
        database: 'neondb',
      });
    }
  } catch {
    // Graceful degraded JSON instead of uncaught 500
  }

  return NextResponse.json({
    status: 'standby',
    service: 'Neon Lakebase Postgres',
    branch: process.env.NEON_BRANCH || 'production',
    latency_ms: Date.now() - start,
  });
}
