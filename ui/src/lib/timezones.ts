/** The browser's IANA timezone, used as the default for new schedules and package configurations. */
export const localTimezone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';

/** Common IANA timezones for a select, with the browser's own first. */
export const timezoneOptions = [
  localTimezone,
  'UTC',
  'Europe/London',
  'Europe/Berlin',
  'Europe/Paris',
  'Europe/Prague',
  'Europe/Moscow',
  'America/New_York',
  'America/Chicago',
  'America/Denver',
  'America/Los_Angeles',
  'America/Sao_Paulo',
  'Asia/Tokyo',
  'Asia/Shanghai',
  'Asia/Kolkata',
  'Asia/Dubai',
  'Australia/Sydney',
  'Pacific/Auckland'
].filter((tz, i, arr) => arr.indexOf(tz) === i);
