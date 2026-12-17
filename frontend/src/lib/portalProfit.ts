import type { OmsOrder, SkuCatalogItem } from '../types';

export type PortalKey = 'FIRSTCRY' | 'FLIPKART' | 'AMAZON_DF' | 'AMAZON_FLEX';

export interface PortalProfitSheet {
  sheet: string;
  column: string;
  rows: number;
  bySku: Record<string, number>;
  byId: Record<string, number>;
  byFinal: Record<string, number>;
}

export interface PortalProfitsData {
  generatedAt: string;
  portals: Partial<Record<PortalKey, PortalProfitSheet>>;
}

export function detectPortalKey(channelName: string): PortalKey | null {
  const ch = (channelName || '').toLowerCase();
  if (ch.includes('amazon flex')) return 'AMAZON_FLEX';
  if (ch.includes('direct fulfillment') || ch.includes('amazon df') || ch.includes('rk world')) {
    return 'AMAZON_DF';
  }
  if (ch.includes('flipkart')) return 'FLIPKART';
  if (ch.includes('firstcry')) return 'FIRSTCRY';
  return null;
}

export function resolveOrderUnitProfit(
  order: OmsOrder,
  portalProfits: PortalProfitsData | null,
  skuCatalog: Record<string, SkuCatalogItem>
): { unitProfit: number; matchedSheet: boolean } {
  if ((order.total || 0) <= 0) {
    return { unitProfit: 0, matchedSheet: false };
  }
  const portalKey = detectPortalKey(order.channel_name || '');
  const sheet = portalKey ? portalProfits?.portals?.[portalKey] : undefined;

  if (sheet) {
    const rawSku = (order.channel_sku_raw || '').trim().toUpperCase();
    if (rawSku && sheet.bySku[rawSku] !== undefined) {
      return { unitProfit: sheet.bySku[rawSku], matchedSheet: true };
    }

    let lstId = (order.listing_sku_code || '').trim().toUpperCase();
    if (lstId) {
      if (sheet.byId[lstId] !== undefined) {
        return { unitProfit: sheet.byId[lstId], matchedSheet: true };
      }
      if (lstId.startsWith('LST') && lstId.length > 3) {
        const trimmed = lstId.slice(3);
        const matched = Object.keys(sheet.byId).find((k) => trimmed.startsWith(k));
        if (matched) {
          return { unitProfit: sheet.byId[matched], matchedSheet: true };
        }
      }
      if (sheet.bySku[lstId] !== undefined) {
        return { unitProfit: sheet.bySku[lstId], matchedSheet: true };
      }
    }

    const finalSku = (order.product_sku_code || '').trim().toUpperCase();
    if (finalSku && sheet.byFinal[finalSku] !== undefined) {
      return { unitProfit: sheet.byFinal[finalSku], matchedSheet: true };
    }
  }

  // Fallback estimate only if not found in portal's calculator sheet
  const skuKey = order.product_sku_code || '';
  const baseKey = skuKey.split(' | ')[0];
  const cat = skuCatalog[skuKey] || skuCatalog[baseKey];
  const qty = Math.max(order.qty || 1, 1);
  const perPieceCogs = cat?.unit_cogs || 0;
  const lineCogs =
    perPieceCogs > 0 ? perPieceCogs * qty * (order.pack_qty || 1) : order.cost_of_goods || 0;
  if (lineCogs > 0) {
    const lineTax = (order.igst_amount || 0) + (order.cgst_amount || 0) + (order.sgst_amount || 0);
    const totalLine = (order.total || 0) - lineCogs - lineTax - (order.total_channel_fees || 0);
    return { unitProfit: totalLine / qty, matchedSheet: false };
  }
  return { unitProfit: ((order.total || 0) / qty) * 0.22, matchedSheet: false };
}

export function resolveOrderLineProfit(
  order: OmsOrder,
  portalProfits: PortalProfitsData | null,
  skuCatalog: Record<string, SkuCatalogItem>
): { lineProfit: number; matchedSheet: boolean } {
  const { unitProfit, matchedSheet } = resolveOrderUnitProfit(order, portalProfits, skuCatalog);
  const qty = order.qty || 0;
  return { lineProfit: unitProfit * qty, matchedSheet };
}
