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
  size?: 'xs' | 'sm' | 'md';
  showLabel?: boolean;
  className?: string;
}

export const ChannelLogo: React.FC<ChannelLogoProps> = ({
  channel,
  size = 'md',
  showLabel = true,
  className = '',
}) => {
  const key = normalizeChannelLogoKey(channel);
  const iconBox =
    size === 'xs'
      ? 'w-5 h-5 rounded-md'
      : size === 'sm'
      ? 'w-7 h-7 rounded-lg'
      : 'w-9 h-9 rounded-lg';

  if (key === 'flex') {
    if (size === 'xs') {
      return (
        <span
          className={`inline-flex items-center justify-center rounded-[5px] font-extrabold lowercase tracking-tight leading-none whitespace-nowrap shrink-0 border px-1.5 py-[1px] text-[10px] ${className}`}
          style={{ backgroundColor: '#FFFFFF', color: '#000000', borderColor: '#CBD5E1' }}
          title="Amazon Flex"
        >
          flex
        </span>
      );
    }
    return (
      <div className={`inline-flex items-center gap-2 select-none ${className}`} aria-label="Amazon Flex">
        <div
          className={`${iconBox} bg-white border border-black/10 shadow-2xs flex items-center justify-center shrink-0`}
        >
          <svg viewBox="0 0 36 36" className="w-[82%] h-[82%]" fill="none" aria-hidden="true">
            <text
              x="18"
              y="22"
              textAnchor="middle"
              fill="#111111"
              fontFamily="system-ui, -apple-system, sans-serif"
              fontWeight="800"
              fontSize="24"
            >
              a
            </text>
            <path
              d="M8.5 25.8C13.6 30.1 22.2 30.2 27.6 26.2"
              stroke="#FF9900"
              strokeWidth="2.4"
              strokeLinecap="round"
            />
            <path
              d="M25.2 25.3L28.4 25.9L27.1 28.9"
              stroke="#FF9900"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
        </div>
        {showLabel && (
          <div className="flex flex-col leading-none">
            <span className="text-[13px] font-bold text-fg tracking-tight">Amazon Flex</span>
            <span className="text-[10px] font-extrabold lowercase tracking-wide text-[#00A8E1] mt-0.5">
              flex
            </span>
          </div>
        )}
      </div>
    );
  }

  if (key === 'df') {
    if (size === 'xs') {
      return (
        <span
          className={`inline-flex items-center justify-center rounded-[5px] font-extrabold uppercase tracking-tight leading-none whitespace-nowrap shrink-0 border px-1.5 py-[1px] text-[10px] ${className}`}
          style={{ backgroundColor: '#000000', color: '#FFFFFF', borderColor: '#374151' }}
          title="Amazon Direct Fulfillment (DF)"
        >
          DF
        </span>
      );
    }
    return (
      <div className={`inline-flex items-center gap-2 select-none ${className}`} aria-label="Amazon DF">
        <div
          className={`${iconBox} bg-white border border-black/10 shadow-2xs flex items-center justify-center shrink-0`}
        >
          <svg viewBox="0 0 36 36" className="w-[82%] h-[82%]" fill="none" aria-hidden="true">
            <text
              x="18"
              y="22"
              textAnchor="middle"
              fill="#111111"
              fontFamily="system-ui, -apple-system, sans-serif"
              fontWeight="800"
              fontSize="24"
            >
              a
            </text>
            <path
              d="M8.5 25.8C13.6 30.1 22.2 30.2 27.6 26.2"
              stroke="#FF9900"
              strokeWidth="2.4"
              strokeLinecap="round"
            />
            <path
              d="M25.2 25.3L28.4 25.9L27.1 28.9"
              stroke="#FF9900"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
        </div>
        {showLabel && (
          <div className="flex flex-col leading-none">
            <span className="text-[13px] font-bold text-fg tracking-tight">Amazon DF</span>
            <span className="inline-flex items-center w-fit px-1.5 py-0.5 mt-0.5 rounded bg-warning-soft text-warning border border-warning/30 text-[10px] font-black tracking-wider">
              DF
            </span>
          </div>
        )}
      </div>
    );
  }

  if (key === 'fc') {
    return (
      <div className={`inline-flex items-center gap-2 select-none ${className}`} aria-label="FirstCry (FC)">
        <div
          className={`${iconBox} rounded-xl bg-gradient-to-br from-[#EC2C84] to-[#C2185B] shadow-2xs flex items-center justify-center shrink-0`}
        >
          <svg viewBox="0 0 36 36" className="w-[84%] h-[84%]" fill="none" aria-hidden="true">
            <text
              x="18"
              y="24"
              textAnchor="middle"
              fill="#FFFFFF"
              fontFamily="system-ui, -apple-system, sans-serif"
              fontWeight="800"
              fontSize="18"
              letterSpacing="-0.5"
            >
              fc
            </text>
          </svg>
        </div>
        {showLabel && (
          size === 'xs' ? (
            <span className="text-[11px] font-bold tracking-tight text-[#D81B60]">FC</span>
          ) : (
            <div className="flex flex-col leading-none">
              <span className="text-[13px] font-bold text-fg tracking-tight">FirstCry (FC)</span>
              <span className="text-[10px] font-bold uppercase tracking-wide text-[#D81B60] mt-0.5">
                firstcry
              </span>
            </div>
          )
        )}
      </div>
    );
  }

  if (key === 'flipkart') {
    return (
      <div className={`inline-flex items-center gap-2 select-none ${className}`} aria-label="Flipkart">
        <div
          className={`${iconBox} bg-[#FFE500] border border-black/10 shadow-2xs flex items-center justify-center shrink-0`}
        >
          <svg viewBox="0 0 36 36" className="w-[86%] h-[86%]" fill="none" aria-hidden="true">
            <path
              d="M12.5 11.5C12.5 7.9 14.9 6 18 6C21.1 6 23.5 7.9 23.5 11.5"
              stroke="#2874F0"
              strokeWidth="2.2"
              strokeLinecap="round"
            />
            <rect x="7" y="11" width="22" height="19" rx="3.2" fill="#F8D900" stroke="#E5C200" strokeWidth="0.8" />
            <path
              d="M21.2 15.2H19.4C18.3 15.2 17.8 15.8 17.8 16.9V18.4H20.9L20.4 21.1H17.8V28H14.9V21.1H12.9V18.4H14.9V16.6C14.9 14.0 16.5 12.6 19.1 12.6H21.2V15.2Z"
              fill="#2874F0"
            />
          </svg>
        </div>
        {showLabel && (
          size === 'xs' ? (
            <span className="text-[11px] font-bold tracking-tight text-[#2874F0]">FK</span>
          ) : (
            <div className="flex flex-col leading-none">
              <span className="text-[13px] font-bold text-fg tracking-tight">Flipkart</span>
              <span className="text-[10px] font-bold uppercase tracking-wide text-[#2874F0] mt-0.5">
                flipkart
              </span>
            </div>
          )
        )}
      </div>
    );
  }

  return (
    <span
      className={`inline-flex items-center px-1.5 py-0.5 rounded border border-line text-fg-2 font-semibold uppercase text-[10.5px] ${className}`}
    >
      {String(channel || 'OTHER')}
    </span>
  );
};
