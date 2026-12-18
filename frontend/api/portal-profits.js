import { getSupabaseEnv, readBucketJson, verifyAuthorizedUser } from './_auth.js';

export default async function handler(req, res) {
  if (req.method === 'OPTIONS') return res.status(204).end();
  if (req.method !== 'GET') return res.status(405).json({ error: 'Method not allowed' });

  const { supabaseUrl, serviceKey } = getSupabaseEnv();
  if (!supabaseUrl || !serviceKey) {
    return res.status(503).json({ error: 'MISSING_VERCEL_ENV' });
  }

  const auth = await verifyAuthorizedUser(req, supabaseUrl, serviceKey);
  if (!auth.ok) {
    return res.status(auth.status).json({ error: auth.error });
  }
  if (!auth.isOwner) {
    return res.status(403).json({ error: 'Only the account owner can access profit data.' });
  }

  const data = await readBucketJson(supabaseUrl, serviceKey, 'portal_profits.json', null);
  if (!data) {
    return res.status(404).json({ error: 'portal_profits.json not yet synced.' });
  }

  return res.status(200).json(data);
}
