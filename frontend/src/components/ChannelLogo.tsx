import React from 'react';

export type NormalizedChannel = 'flex' | 'df' | 'flipkart' | 'fc' | 'other';

export function normalizeChannelLogoKey(raw: string | null | undefined): NormalizedChannel {
  const s = String(raw || '').trim().toLowerCase();
  if (s.includes('flex') || s === 'amzsc' || s.includes('sellerflex')) return 'flex';
  if (s === 'df' || s.includes('direct') || s.includes('amazon df') || s === 'amazon_df') return 'df';
  if (s.includes('flipkart') || s === 'fk') return 'flipkart';
  if (s.includes('firstcry') || s === 'fc') return 'fc';
  return 'other';
}

interface ChannelLogoProps {
  channel: string | null | undefined;
  showLabel?: boolean;
  size?: 'xs' | 'sm';
  className?: string;
}

export const ChannelLogo: React.FC<ChannelLogoProps> = ({
  channel,
  showLabel = true,
  size = 'xs',
  className = '',
}) => {
  const key = normalizeChannelLogoKey(channel);
  const iconCls = size === 'sm' ? 'w-5 h-5' : 'w-4 h-4';
  const textCls = size === 'sm' ? 'text-[11px]' : 'text-[10.5px]';

  if (key === 'flex') {
    const padCls = size === 'sm' ? 'px-1.5 py-0.5 text-[10.5px]' : 'px-1.5 py-[1px] text-[9.5px]';
    return (
      <span
        className={`inline-flex items-center justify-center rounded-[5px] font-extrabold lowercase tracking-tight leading-none whitespace-nowrap shrink-0 border ${padCls} ${className}`}
        style={{
          backgroundColor: '#FFFFFF',
          color: '#000000',
          borderColor: '#CBD5E1',
        }}
        title="Amazon Flex"
      >
        flex
      </span>
    );
  }

  if (key === 'df') {
    const padCls = size === 'sm' ? 'px-1.5 py-0.5 text-[10.5px]' : 'px-1.5 py-[1px] text-[9.5px]';
    return (
      <span
        className={`inline-flex items-center justify-center rounded-[5px] font-extrabold uppercase tracking-tight leading-none whitespace-nowrap shrink-0 border ${padCls} ${className}`}
        style={{
          backgroundColor: '#000000',
          color: '#FFFFFF',
          borderColor: '#374151',
        }}
        title="Amazon Direct Fulfillment (DF)"
      >
        DF
      </span>
    );
  }

  if (key === 'flipkart') {
    return (
      <span
        className={`inline-flex items-center gap-1 font-bold tracking-tight whitespace-nowrap ${textCls} ${className}`}
        title="Flipkart"
      >
        <svg viewBox="0 0 24 24" className={`${iconCls} shrink-0`} aria-hidden="true">
          <rect width="24" height="24" rx="5.5" fill="#FFE500" />
          <path d="M14.8 6.5H12.9C11.1 6.5 10.2 7.5 10.2 9.2V11H8.4V13.4H10.2V19H12.8V13.4H14.9L15.3 11H12.8V9.5C12.8 8.9 13.1 8.6 13.7 8.6H15.1L14.8 6.5Z" fill="#2874F0" />
        </svg>
        {showLabel && <span style={{ color: '#2874F0' }}>FK</span>}
      </span>
    );
  }

  if (key === 'fc') {
    return (
      <span
        className={`inline-flex items-center gap-1 font-bold tracking-tight whitespace-nowrap ${textCls} ${className}`}
        title="FirstCry"
      >
        <svg viewBox="0 0 24 24" className={`${iconCls} shrink-0`} aria-hidden="true">
          <rect width="24" height="24" rx="5.5" fill="#F97316" />
          <text x="12" y="15.2" textAnchor="middle" fill="#FFFFFF" fontSize="9.8" fontWeight="800" fontFamily="system-ui,sans-serif">
            fc
          </text>
        </svg>
        {showLabel && <span style={{ color: '#EA580C' }}>FC</span>}
      </span>
    );
  }

  return (
    <span
      className={`inline-flex items-center px-1.5 py-0.5 rounded border font-semibold uppercase ${textCls} ${className}`}
      style={{ borderColor: 'var(--border-card)', color: 'var(--text-secondary)' }}
    >
      {String(channel || 'OTHER')}
    </span>
  );
};
