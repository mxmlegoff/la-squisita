// Fonction Vercel : reçoit une demande de devis du site et l'envoie par SMS
// au gérant via l'API « Notifications par SMS » de Free Mobile.
// Variables à définir dans Vercel (Settings > Environment Variables) :
//   FREE_SMS_USER : identifiant Free Mobile (8 chiffres)
//   FREE_SMS_PASS : clé d'identification fournie par Free

const clean = (v, max) => String(v ?? '').replace(/[\u0000-\u0009\u000B-\u001F]/g, '').trim().slice(0, max);

module.exports = async (req, res) => {
  if (req.method !== 'POST') return res.status(405).json({ ok: false, error: 'method' });

  const { FREE_SMS_USER: user, FREE_SMS_PASS: pass } = process.env;
  if (!user || !pass) return res.status(500).json({ ok: false, error: 'config' });

  let b = req.body || {};
  if (typeof b === 'string') { try { b = JSON.parse(b); } catch { b = {}; } }

  // Piège à robots : champ caché qu'un humain ne remplit jamais
  if (b.site) return res.status(200).json({ ok: true });

  const f = {
    type: clean(b.type, 40), date: clean(b.date, 40), nb: clean(b.nb, 6),
    lieu: clean(b.lieu, 60), nom: clean(b.nom, 60), tel: clean(b.tel, 25),
    msg: clean(b.msg, 600)
  };
  if (!f.nom || !/^[+0-9 .()-]{8,25}$/.test(f.tel)) return res.status(400).json({ ok: false, error: 'champs' });

  const msg = [
    'Nouvelle demande de devis (site)',
    `${f.nom} - ${f.tel}`,
    `Événement : ${f.type || '?'}`,
    `Date : ${f.date || 'à définir'}`,
    `Invités : ${f.nb || '?'}`,
    `Commune : ${f.lieu || '?'}`,
    f.msg && `Précisions : ${f.msg}`
  ].filter(Boolean).join('\n');

  const url = 'https://smsapi.free-mobile.fr/sendmsg?' + new URLSearchParams({ user, pass, msg });
  try {
    const r = await fetch(url);
    // Free répond 200 si envoyé ; 400 paramètre manquant, 402 trop de SMS, 403 option inactive ou mauvais identifiants, 500 erreur Free
    if (r.status === 200) return res.status(200).json({ ok: true });
    return res.status(502).json({ ok: false, error: 'free-' + r.status });
  } catch (e) {
    return res.status(502).json({ ok: false, error: 'reseau' });
  }
};
