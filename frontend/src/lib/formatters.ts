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
  // Matches local ops_worker.py IST cadence:
  // - Daytime (08:00 - 21:59 IST): OMSGuru every 30m (:00, :30)
  // - Nighttime (22:00 - 07:59 IST): every 2h (22:00, 00:00, 02:00, 04:00, 06:00 IST)
  const candidate = new Date(now);
  candidate.setUTCSeconds(0, 0);
  candidate.setUTCMinutes(candidate.getUTCMinutes() + 1);

  for (let i = 0; i < 130; i++) {
    const ist = new Date(candidate.getTime() + 5.5 * 3600 * 1000);
    const istHour = ist.getUTCHours();
    const istMin = ist.getUTCMinutes();
    const isDay = istHour >= 8 && istHour < 22 && istMin % 30 === 0;
    const isNight = (istHour >= 22 || istHour < 8) && istHour % 2 === 0 && istMin === 0;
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
  return 'Next in ~30m';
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
