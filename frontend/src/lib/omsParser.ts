import JSZip from 'jszip';
import Papa from 'papaparse';
import type { OmsOrder, SkuCatalogItem } from '../types';
import { getPlaceholderThumb } from './formatters';

export const SEEDED_SKUS: Record<string, SkuCatalogItem> = {
  PG_6216: {
    product_sku_code: 'PG_6216',
    display_name: 'Funride Kids Folding Elephant Slide with Basketball Hoop',
    category_name: 'SLIDE',
    image_url: 'https://placehold.co/96x96/eef2ff/4f46e5?text=PG_6216',
    unit_cogs: 1450,
    updated_at: new Date().toISOString(),
  },
  PG_206: {
    product_sku_code: 'PG_206',
    display_name: 'Funride Garden Swing for Toddlers, Outdoor/Indoor',
    category_name: 'SWING',
    image_url: 'https://placehold.co/96x96/ecfdf5/059669?text=PG_206',
    unit_cogs: 890,
    updated_at: new Date().toISOString(),
  },
  'FR-RUSH_Yellow': {
    product_sku_code: 'FR-RUSH_Yellow',
    display_name: 'Funride Rush Kids Kick Scooter, Yellow',
    category_name: 'SCOOTER',
    image_url: 'https://placehold.co/96x96/fefce8/ca8a04?text=RUSH_Y',
    unit_cogs: 780,
    updated_at: new Date().toISOString(),
  },
  'FR-RUSH_Black': {
    product_sku_code: 'FR-RUSH_Black',
    display_name: 'Funride Rush Kids Kick Scooter, Black',
    category_name: 'SCOOTER',
    image_url: 'https://placehold.co/96x96/f1f5f9/334155?text=RUSH_B',
    unit_cogs: 780,
    updated_at: new Date().toISOString(),
  },
  'FR-LEHAR_Pink': {
    product_sku_code: 'FR-LEHAR_Pink',
    display_name: 'Funride Lehar Musical Baby Swing, Pink',
    category_name: 'SWING',
    image_url: 'https://placehold.co/96x96/fdf2f8/db2777?text=LEHAR_P',
    unit_cogs: 420,
    updated_at: new Date().toISOString(),
  },
  PG_602: {
    product_sku_code: 'PG_602',
    display_name: 'Funride Utility Attachment Basket / Small Rider Toy',
    category_name: 'MISC',
    image_url: 'https://placehold.co/96x96/fff7ed/ea580c?text=PG_602',
    unit_cogs: 260,
    updated_at: new Date().toISOString(),
  },
};

function stripBacktick(val: unknown): string {
  if (val === null || val === undefined) return '';
  return String(val).trim().replace(/^`+/, '').trim();
}

function toNumber(val: unknown): number {
  if (val === null || val === undefined || val === '') return 0;
  const n = Number(String(val).replace(/,/g, '').trim());
  return Number.isFinite(n) ? n : 0;
}

function parseOmsDate(val: unknown): string | null {
  const s = String(val ?? '').trim();
  if (!s || s === '-' || s.toLowerCase() === 'nan') return null;
  // OMSGuru exports timestamps in IST like "December 01, 2026 12:09:54 AM"
  const parsed = new Date(`${s} GMT+0530`);
  if (!Number.isNaN(parsed.getTime())) {
    return parsed.toISOString();
  }
  const fallback = new Date(s);
  return Number.isNaN(fallback.getTime()) ? null : fallback.toISOString();
}

export async function parseOmsFile(fileOrBlob: Blob | File, fileName = 'upload.csv'): Promise<{
  orders: OmsOrder[];
  skuCatalog: Record<string, SkuCatalogItem>;
}> {
  let csvText = '';

  if (fileName.toLowerCase().endsWith('.zip')) {
    const zip = await JSZip.loadAsync(fileOrBlob);
    const csvEntryName = Object.keys(zip.files).find((name) =>
      name.toLowerCase().endsWith('.csv')
    );
    if (!csvEntryName) {
      throw new Error('No .csv file found inside the uploaded .zip archive.');
    }
    csvText = await zip.files[csvEntryName].async('string');
  } else {
    csvText = await fileOrBlob.text();
  }

  // Strip UTF-8 BOM if present
  if (csvText.charCodeAt(0) === 0xfeff) {
    csvText = csvText.slice(1);
  }

  const parsed = Papa.parse<Record<string, string>>(csvText, {
    header: true,
    skipEmptyLines: true,
  });

  const nowIso = new Date().toISOString();
  const orders: OmsOrder[] = [];
  const skuCatalog: Record<string, SkuCatalogItem> = { ...SEEDED_SKUS };

  for (const row of parsed.data) {
    const subOrderId = stripBacktick(row['Channel Sub Order Id']);
    if (!subOrderId) continue;

    const skuCode = String(row['Product Sku Code'] || '').trim() || 'UNKNOWN_SKU';
    const productName = String(row['Product Name'] || '').trim() || skuCode;
    const categoryName = String(row['Category Name'] || '').trim() || 'MISC';

    const order: OmsOrder = {
      channel_sub_order_id: subOrderId,
      channel_order_id: stripBacktick(row['Channel Order Id']),
      invoice_id: String(row['Invoice ID'] || '').trim(),
      invoice_number: String(row['Invoice Number'] || '').trim(),
      order_date: parseOmsDate(row['Order Date']),
      invoice_date: parseOmsDate(row['Invoice Date']),
      sla_date: parseOmsDate(row['Sla Date']),
      shipment_date: parseOmsDate(row['Shipment Date']),
      delivery_date: parseOmsDate(row['Delivery Date']),
      return_date: parseOmsDate(row['Return Date']),
      return_delivered_date: parseOmsDate(row['Return Delivered Date']),
      channel_id: String(row['Channel Id'] || '').trim(),
      channel_name: String(row['Channel Name'] || '').trim() || 'Unknown Channel',
      warehouse_name: String(row['Warehouse Name'] || '').trim(),
      order_status: String(row['Order Status'] || '').trim() || 'Pending',
      order_type: String(row['Order Type'] || '').trim() || 'PrePaid',
      category_name: categoryName,
      product_sku_code: skuCode,
      product_name: productName,
      listing_sku_code: String(row['Listing Sku Code'] || '').trim(),
      qty: Math.round(toNumber(row['Qty'])),
      selling_price_per_item: toNumber(row['Selling Price Per Item']),
      shipping_charge_per_item: toNumber(row['Shipping Charge Per Item']),
      promo_discount: toNumber(row['Promo Discount']),
      total: toNumber(row['Total']),
      cod_collectible: toNumber(row['COD Collectible']),
      tax_rate: toNumber(row['Tax Rate']),
      cgst_amount: toNumber(row['Cgst Amount']),
      sgst_amount: toNumber(row['Sgst Amount']),
      igst_amount: toNumber(row['Igst Amount']),
      tax_due: toNumber(row['Tax Due']),
      tax_refund: toNumber(row['Tax Refund']),
      cost_of_goods: toNumber(row['Cost of Goods']),
      total_channel_fees: toNumber(row['Total Channel Fees']),
      settlement_amount: toNumber(row['Settlement Amount']),
      expected_payment: toNumber(row['Expected Payment']),
      net_profit: toNumber(row['Net Profit']),
      payment_received: toNumber(row['Payment Received']),
      shipping_company: String(row['Shipping Company'] || '').trim(),
      shipment_tracker: stripBacktick(row['Shipment Tracker']),
      return_tracking_id: stripBacktick(row['Return Tracking Id']),
      return_reason: String(row['Return Reason'] || '').trim(),
      return_sub_reason: String(row['Return Sub Reason'] || '').trim(),
      buyer_name: String(row['Buyer Name'] || '').trim(),
      buyer_city: String(row['Buyer City'] || '').trim(),
      buyer_state: String(row['Buyer State'] || '').trim(),
      buyer_pin_code: String(row['Buyer Pin Code'] || '').trim(),
      synced_at: nowIso,
    };

    orders.push(order);

    if (!skuCatalog[skuCode]) {
      skuCatalog[skuCode] = {
        product_sku_code: skuCode,
        display_name: productName,
        category_name: categoryName,
        image_url: getPlaceholderThumb(skuCode),
        unit_cogs: 0,
        updated_at: nowIso,
      };
    }
  }

  return { orders, skuCatalog };
}
