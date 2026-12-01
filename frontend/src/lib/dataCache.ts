'use client';

interface CacheEntry<T> {
  data: T;
  expiresAt: number;
}

const memoryCache = new Map<string, CacheEntry<any>>();
const inFlightRequests = new Map<string, Promise<any>>();

const DEFAULT_TTL_MS = 5 * 60 * 1000; // 5 minutes
const DEFAULT_TIMEOUT_MS = 20000;   // 20 seconds

export interface CachedFetchOptions {
  ttlMs?: number;
  forceRefresh?: boolean;
  timeoutMs?: number;
  fetchInit?: RequestInit;
}

/**
 * Reads a non-expired value synchronously from the client memory cache.
 * Allows components to skip loading skeletons on instant tab switches.
 */
export function peekCachedJson<T>(key: string): T | null {
  const entry = memoryCache.get(key);
  if (!entry) return null;
  if (Date.now() > entry.expiresAt) {
    memoryCache.delete(key);
    return null;
  }
  return entry.data as T;
}

/**
 * Invalidates cached responses matching a symbol (or clears all if omitted).
 */
export function invalidateCompanyCache(symbol?: string): void {
  if (!symbol) {
    memoryCache.clear();
    return;
  }
  const encoded = encodeURIComponent(symbol.trim()).toUpperCase();
  const upper = symbol.trim().toUpperCase();
  for (const key of Array.from(memoryCache.keys())) {
    const kUpper = key.toUpperCase();
    if (kUpper.includes(encoded) || kUpper.includes(upper)) {
      memoryCache.delete(key);
    }
  }
}

/**
 * Deduplicated, timeout-guarded JSON fetch with client-side TTL caching.
 * Concurrent callers for the same key share one network request.
 */
export async function cachedFetchJson<T>(
  url: string,
  options: CachedFetchOptions = {}
): Promise<T> {
  const {
    ttlMs = DEFAULT_TTL_MS,
    forceRefresh = false,
    timeoutMs = DEFAULT_TIMEOUT_MS,
    fetchInit,
  } = options;

  const cacheKey = url;

  if (!forceRefresh) {
    const hit = peekCachedJson<T>(cacheKey);
    if (hit !== null) {
      return hit;
    }
    const existingFlight = inFlightRequests.get(cacheKey);
    if (existingFlight) {
      return existingFlight as Promise<T>;
    }
  } else {
    memoryCache.delete(cacheKey);
  }

  const requestPromise = (async () => {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const res = await fetch(url, {
        ...fetchInit,
        signal: controller.signal,
      });
      if (!res.ok) {
        const errJson = await res.json().catch(() => ({}));
        throw new Error(errJson.detail || `Server returned ${res.status} (${res.statusText})`);
      }
      const data = (await res.json()) as T;
      memoryCache.set(cacheKey, {
        data,
        expiresAt: Date.now() + ttlMs,
      });
      return data;
    } catch (err: any) {
      if (err?.name === 'AbortError') {
        throw new Error(`Request timed out after ${Math.round(timeoutMs / 1000)}s. Click retry to reconnect.`);
      }
      throw err;
    } finally {
      clearTimeout(timer);
      inFlightRequests.delete(cacheKey);
    }
  })();

  inFlightRequests.set(cacheKey, requestPromise);
  return requestPromise;
}
