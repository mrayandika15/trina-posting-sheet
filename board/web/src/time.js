// All dates on the board are KST calendar days ("2026-11-25"), whatever the viewer's clock says.
const KST_MS = 9 * 3600e3;

export const kstToday = () => new Date(Date.now() + KST_MS).toISOString().slice(0, 10);

export const addDays = (iso, n) => {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
};

const fmt = (iso, opts) => new Intl.DateTimeFormat('en-GB', { timeZone: 'UTC', ...opts }).format(new Date(`${iso}T00:00:00Z`));

export const dayLong = (iso) => fmt(iso, { weekday: 'long', day: 'numeric', month: 'long' });
export const dayShort = (iso) => fmt(iso, { weekday: 'short', day: 'numeric', month: 'short' });
export const weekday = (iso) => fmt(iso, { weekday: 'short' });
export const dayNum = (iso) => fmt(iso, { day: 'numeric', month: 'short' });

export const relDay = (iso, today) => {
  if (iso === today) return 'Today';
  if (iso === addDays(today, 1)) return 'Tomorrow';
  return weekday(iso);
};

export const ago = (isoTs) => {
  const s = Math.max(0, (Date.now() - new Date(isoTs).getTime()) / 1000);
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
};

// Monday of the week that holds this KST day ("2026-11-25" -> "2026-11-23").
export const mondayOf = (iso) => {
  const d = new Date(`${iso}T00:00:00Z`);
  return addDays(iso, -((d.getUTCDay() + 6) % 7));
};
