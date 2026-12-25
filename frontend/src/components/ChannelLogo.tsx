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
    return (
      <span
        className={`inline-flex items-center gap-1 font-bold tracking-tight whitespace-nowrap ${textCls} ${className}`}
        title="Amazon Flex"
      >
        <svg viewBox="0 0 24 24" className={`${iconCls} shrink-0`} aria-hidden="true">
          <rect width="24" height="24" rx="5.5" fill="#131921" />
          <text x="12" y="13.2" textAnchor="middle" fill="#FFFFFF" fontSize="9.5" fontWeight="800" fontFamily="system-ui,sans-serif">
            a
          </text>
          <path d="M5.5 16.5C8.8 19.2 14.8 19.4 18.2 16.8" stroke="#FF9900" strokeWidth="1.9" strokeLinecap="round" fill="none" />
          <path d="M16.9 16.1L18.8 16.7L18.1 18.6" stroke="#FF9900" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" fill="none" />
        </svg>
        {showLabel && <span style={{ color: '#FF9900' }}>FLEX</span>}
      </span>
    );
  }

  if (key === 'df') {
    return (
      <span
        className={`inline-flex items-center gap-1 font-bold tracking-tight whitespace-nowrap ${textCls} ${className}`}
        title="Amazon Direct Fulfillment (DF)"
      >
        <svg viewBox="0 0 24 24" className={`${iconCls} shrink-0`} aria-hidden="true">
          <rect width="24" height="24" rx="5.5" fill="#232F3E" />
          <text x="12" y="12.8" textAnchor="middle" fill="#FFFFFF" fontSize="8.2" fontWeight="800" fontFamily="system-ui,sans-serif">
            DF
          </text>
          <path d="M5.5 16.6C8.8 19.1 14.8 19.2 18.2 16.8" stroke="#FF9900" strokeWidth="1.8" strokeLinecap="round" fill="none" />
        </svg>
        {showLabel && <span style={{ color: 'var(--text-primary)' }}>DF</span>}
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
