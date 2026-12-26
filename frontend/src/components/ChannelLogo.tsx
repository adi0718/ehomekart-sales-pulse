import React from 'react';
import type { ChannelKey } from './OrderProcessingTab';

interface ChannelLogoProps {
  channel: ChannelKey;
  size?: 'sm' | 'md';
}

export const ChannelLogo: React.FC<ChannelLogoProps> = ({ channel, size = 'md' }) => {
  const iconBox = size === 'sm' ? 'w-7 h-7' : 'w-9 h-9';

  if (channel === 'flex') {
    return (
      <div className="inline-flex items-center gap-2 select-none" aria-label="Amazon Flex">
        <div
          className={`${iconBox} rounded-lg bg-white border border-black/10 shadow-2xs flex items-center justify-center shrink-0`}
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
        <div className="flex flex-col leading-none">
          <span className="text-[13px] font-bold text-fg tracking-tight">Amazon Flex</span>
          <span className="text-[10px] font-extrabold lowercase tracking-wide text-[#00A8E1] mt-0.5">
            flex
          </span>
        </div>
      </div>
    );
  }

  if (channel === 'df') {
    return (
      <div className="inline-flex items-center gap-2 select-none" aria-label="Amazon DF">
        <div
          className={`${iconBox} rounded-lg bg-white border border-black/10 shadow-2xs flex items-center justify-center shrink-0`}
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
        <div className="flex flex-col leading-none">
          <span className="text-[13px] font-bold text-fg tracking-tight">Amazon DF</span>
          <span className="inline-flex items-center w-fit px-1.5 py-0.5 mt-0.5 rounded bg-warning-soft text-warning border border-warning/30 text-[10px] font-black tracking-wider">
            DF
          </span>
        </div>
      </div>
    );
  }

  if (channel === 'fc') {
    return (
      <div className="inline-flex items-center gap-2 select-none" aria-label="FirstCry (FC)">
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
        <div className="flex flex-col leading-none">
          <span className="text-[13px] font-bold text-fg tracking-tight">FirstCry (FC)</span>
          <span className="text-[10px] font-bold uppercase tracking-wide text-[#D81B60] dark:text-[#F472B6] mt-0.5">
            firstcry
          </span>
        </div>
      </div>
    );
  }

  // flipkart
  return (
    <div className="inline-flex items-center gap-2 select-none" aria-label="Flipkart">
      <div
        className={`${iconBox} rounded-lg bg-[#FFE500] border border-black/10 shadow-2xs flex items-center justify-center shrink-0`}
      >
        <svg viewBox="0 0 36 36" className="w-[86%] h-[86%]" fill="none" aria-hidden="true">
          {/* Shopping bag handle */}
          <path
            d="M12.5 11.5C12.5 7.9 14.9 6 18 6C21.1 6 23.5 7.9 23.5 11.5"
            stroke="#2874F0"
            strokeWidth="2.2"
            strokeLinecap="round"
          />
          {/* Bag body highlight */}
          <rect x="7" y="11" width="22" height="19" rx="3.2" fill="#F8D900" stroke="#E5C200" strokeWidth="0.8" />
          {/* Blue f emblem */}
          <path
            d="M21.2 15.2H19.4C18.3 15.2 17.8 15.8 17.8 16.9V18.4H20.9L20.4 21.1H17.8V28H14.9V21.1H12.9V18.4H14.9V16.6C14.9 14.0 16.5 12.6 19.1 12.6H21.2V15.2Z"
            fill="#2874F0"
          />
        </svg>
      </div>
      <div className="flex flex-col leading-none">
        <span className="text-[13px] font-bold text-fg tracking-tight">Flipkart</span>
        <span className="text-[10px] font-bold uppercase tracking-wide text-[#2874F0] dark:text-[#60A5FA] mt-0.5">
          flipkart
        </span>
      </div>
    </div>
  );
};
