/**
 * What a reader learns about a block whose data did not evaluate. Only the status and the
 * server's error code reach the viewer, never the evaluator's diagnostic.
 */
export function dataFailureText(status: unknown, error: unknown, czech: boolean): string {
  if (status === 'unavailable') return czech ? 'Zdroj dat není dostupný.' : 'Source unavailable.';
  if (error === 'evaluation_memory_limit') {
    return czech ? 'Data jsou na zobrazení příliš velká.' : 'This data is too large to show here.';
  }
  if (error === 'evaluation_timeout') return czech ? 'Načítání dat trvalo příliš dlouho.' : 'Loading the data took too long.';
  return czech ? 'Data se nepodařilo načíst.' : 'Data evaluation failed.';
}

/**
 * The note over a block that still shows its last good data: how old the data is and why nothing
 * newer is shown. The error can be any server code or client error text, so it is never printed;
 * the Details panel names it.
 */
export function staleDataText(error: unknown, sourceTime: unknown, czech: boolean, timeZone?: string): string {
  const time = typeof sourceTime === 'string' ? new Date(sourceTime) : null;
  const from = time && !Number.isNaN(time.getTime())
    ? new Intl.DateTimeFormat(czech ? 'cs' : 'en', { day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit', timeZone }).format(time)
    : null;
  const slow = error === 'evaluation_timeout';
  if (czech) {
    return `${from ? `Starší data: ${from}.` : 'Starší data.'} ${slow ? 'Načítání novějších trvalo příliš dlouho.' : 'Novější se nepodařilo načíst.'}`;
  }
  return `Showing earlier data${from ? ` from ${from}` : ''}. ${slow ? 'Loading newer data took too long.' : 'Newer data could not be loaded.'}`;
}
