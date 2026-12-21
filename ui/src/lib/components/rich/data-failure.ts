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
