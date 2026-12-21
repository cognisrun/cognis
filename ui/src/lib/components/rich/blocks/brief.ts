// Pre-0.3.4 editions retain their original decision in the ledger.
export function splitConditions(value: unknown, facts: unknown) {
  const decision = String(value ?? '');
  const suffix = facts ? null : decision.match(/ · (-?\d+(?:\.\d+)?) °C · (\d+(?:\.\d+)?) mm((?: · [A-Z0-9^./=_-]+ -?\d+(?:\.\d+)?)*)$/);
  if (!suffix) return { decision, facts };
  const quotes = suffix[3].split(' · ').slice(1).map(pair => {
    const [symbol, price] = pair.split(' ');
    return [symbol, { value: Number(price) }];
  });
  return {
    decision: decision.slice(0, suffix.index),
    facts: JSON.stringify({weather:{celsius:Number(suffix[1]), rain_mm:Number(suffix[2])}, ...Object.fromEntries(quotes)}),
  };
}

export function taskTime(row: Record<string, unknown>, cs: boolean) {
  if (row.age != null && row.glyph === 'hourglass') {
    const n = Math.max(0, Number(row.age));
    return cs ? `${n} ${n===1?'den':n>=2 && n<=4?'dny':'dní'}` : `${n} day${n===1?'':'s'}`;
  }
  if (!row.stamp) return '';
  const stamp = String(row.stamp);
  const [year,month,day] = stamp.slice(0,10).split('-');
  const date = cs ? `${Number(day)}. ${Number(month)}.` : `${month}/${day}`;
  const label = row.delta === 0 ? (cs?'Dnes':'Today') : row.delta === 1 ? (cs?'Zítra':'Tomorrow')
    : Number(row.delta)>7 ? `${date} ${year}` : date;
  // A date-only or local-midnight stamp is a whole day, as on the item due chips.
  const time = stamp.slice(11,16);
  return time && time !== '00:00' ? `${label} · ${time}` : label;
}
