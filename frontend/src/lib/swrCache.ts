/**
 * Lightweight stale-while-revalidate cache backed by an in-memory Map
 * mirrored to sessionStorage so tab switches render instantly without flashes.
 */

interface CacheEntry<T> {
  ts: number;
  data: T;
}

const MEM_CACHE = new Map<string, CacheEntry<unknown>>();
const STORAGE_PREFIX = 'ehk_swr_v1:';

export function readSwrCache<T>(key: string, maxAgeMs = 10 * 60 * 1000): T | null {
  const now = Date.now();
  const mem = MEM_CACHE.get(key) as CacheEntry<T> | undefined;
  if (mem) {
    if (now - mem.ts <= maxAgeMs) return mem.data;
    MEM_CACHE.delete(key);
  }
  try {
    if (typeof sessionStorage === 'undefined') return null;
    const raw = sessionStorage.getItem(STORAGE_PREFIX + key);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as CacheEntry<T>;
    if (!parsed || typeof parsed.ts !== 'number' || now - parsed.ts > maxAgeMs) {
      sessionStorage.removeItem(STORAGE_PREFIX + key);
      return null;
    }
    MEM_CACHE.set(key, parsed);
    return parsed.data;
  } catch {
    return null;
  }
}

export function writeSwrCache<T>(key: string, data: T): void {
  const entry: CacheEntry<T> = { ts: Date.now(), data };
  MEM_CACHE.set(key, entry);
  try {
    if (typeof sessionStorage === 'undefined') return;
    sessionStorage.setItem(STORAGE_PREFIX + key, JSON.stringify(entry));
  } catch {
    // ignore storage quota errors
  }
}

export function clearSwrCache(): void {
  MEM_CACHE.clear();
  try {
    if (typeof sessionStorage === 'undefined') return;
    const toRemove: string[] = [];
    for (let i = 0; i < sessionStorage.length; i++) {
      const k = sessionStorage.key(i);
      if (k && k.startsWith(STORAGE_PREFIX)) toRemove.push(k);
    }
    toRemove.forEach((k) => sessionStorage.removeItem(k));
  } catch {
    // ignore storage errors
  }
}
