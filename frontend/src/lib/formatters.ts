export function formatINR(amount: number, showDecimals = false): string {
  const safe = Number.isFinite(amount) ? amount : 0;
  const neg = safe < 0;
  const abs = Math.abs(safe);
  const formatted = new Intl.NumberFormat('en-IN', {
    minimumFractionDigits: showDecimals ? 2 : 0,
    maximumFractionDigits: showDecimals ? 2 : 0,
  }).format(abs);
  return `${neg ? '-' : ''}₹${formatted}`;
}

export function formatRelativeTime(isoString: string | null): string {
  if (!isoString) return 'Not synced yet';
  const diffMs = Date.now() - new Date(isoString).getTime();
  if (Number.isNaN(diffMs) || diffMs < 0) return 'Synced just now';
  const mins = Math.floor(diffMs / 60000);
  if (mins < 1) return 'Synced just now';
  if (mins === 1) return 'Synced 1 min ago';
  if (mins < 60) return `Synced ${mins} mins ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs === 1) return 'Synced 1 hr ago';
  if (hrs < 24) return `Synced ${hrs} hrs ago`;
  const days = Math.floor(hrs / 24);
  return `Synced ${days}d ago`;
}

export function getNextSyncLabel(now = new Date()): string {
  // Matches .github/workflows/oms_sync.yml UTC cron schedule:
  // - 30,35,40,45,50,55 3 * * * & */5 4-19 * * * (9:00 AM - 1:00 AM IST: every 5m)
  // - 0 20,22,0,2 * * * (1:00 AM - 9:00 AM IST: every 2h)
  const candidate = new Date(now);
  candidate.setUTCSeconds(0, 0);
  candidate.setUTCMinutes(candidate.getUTCMinutes() + 1);

  for (let i = 0; i < 180; i++) {
    const h = candidate.getUTCHours();
    const m = candidate.getUTCMinutes();
    const isDay = (h >= 4 && h <= 18 && m % 10 === 0) || (h === 3 && m >= 30 && m % 10 === 0) || (h === 19 && m <= 30 && m % 10 === 0);
    const isNight = (h === 20 || h === 22 || h === 0 || h === 2) && m === 0;
    if (isDay || isNight) {
      const diffMins = Math.max(1, Math.round((candidate.getTime() - now.getTime()) / 60000));
      const istTime = candidate.toLocaleTimeString('en-IN', {
        timeZone: 'Asia/Kolkata',
        hour: 'numeric',
        minute: '2-digit',
        hour12: true,
      });
      return `Next ${istTime} (in ${diffMins}m)`;
    }
    candidate.setUTCMinutes(candidate.getUTCMinutes() + 1);
  }
  return 'Next in ~10m';
}

export function isCancelledOrReturned(status: string | null | undefined): boolean {
  const s = (status || '').trim().toLowerCase();
  return (
    s.includes('cancel') ||
    s.includes('return') ||
    s.includes('rto') ||
    s.includes('undelivered') ||
    s === 'rejected'
  );
}

export function shortChannelLabel(channelName: string): string {
  const raw = (channelName || 'Unknown').trim();
  const cleaned = raw.replace(/^ARK TRADERS\s*-\s*/i, '');
  if (/amazon direct fulfillment/i.test(cleaned)) return 'Amazon DF';
  if (/amazon flex/i.test(cleaned)) return 'Amazon Flex';
  return cleaned;
}

export function channelBadgeCode(channelName: string): { code: string; colorClass: string } {
  const lower = (channelName || '').toLowerCase();
  if (lower.includes('direct fulfillment')) {
    return { code: 'AMZ-DF', colorClass: 'bg-amber-50 text-amber-700 border-amber-200' };
  }
  if (lower.includes('amazon flex')) {
    return { code: 'AMZ-FX', colorClass: 'bg-orange-50 text-orange-700 border-orange-200' };
  }
  if (lower.includes('amazon')) {
    return { code: 'AMZ', colorClass: 'bg-amber-50 text-amber-700 border-amber-200' };
  }
  if (lower.includes('flipkart')) {
    return { code: 'FK', colorClass: 'bg-sky-50 text-sky-700 border-sky-200' };
  }
  if (lower.includes('firstcry')) {
    return { code: 'FC', colorClass: 'bg-rose-50 text-rose-700 border-rose-200' };
  }
  if (lower.includes('meesho')) {
    return { code: 'MSH', colorClass: 'bg-purple-50 text-purple-700 border-purple-200' };
  }
  if (lower.includes('shopify')) {
    return { code: 'SHO', colorClass: 'bg-emerald-50 text-emerald-700 border-emerald-200' };
  }
  return {
    code: shortChannelLabel(channelName).slice(0, 6).toUpperCase(),
    colorClass: 'bg-slate-100 text-slate-700 border-slate-200',
  };
}

export function getChannelColor(channelName: string): string {
  const lower = (channelName || '').toLowerCase();
  if (lower.includes('direct fulfillment')) return '#F59E0B';
  if (lower.includes('amazon flex')) return '#F97316';
  if (lower.includes('amazon')) return '#F59E0B';
  if (lower.includes('flipkart')) return '#2563EB';
  if (lower.includes('firstcry')) return '#EC4899';
  if (lower.includes('meesho')) return '#8B5CF6';
  if (lower.includes('shopify')) return '#10B981';
  return '#64748B';
}

export function normalizePaymentType(orderType: string | null | undefined): 'COD' | 'Prepaid' {
  return (orderType || '').trim().toUpperCase() === 'COD' ? 'COD' : 'Prepaid';
}

export function getPlaceholderThumb(sku: string): string {
  const label = encodeURIComponent((sku || 'SKU').slice(0, 10));
  return `https://placehold.co/96x96/eef2ff/4f46e5?text=${label}`;
}
