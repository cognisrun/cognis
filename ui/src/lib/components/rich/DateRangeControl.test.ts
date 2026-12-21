import { fireEvent, render } from '@testing-library/svelte';
import { expect, it, vi } from 'vitest';
import DateRangeControl from './DateRangeControl.svelte';

it('steps in calendar days across a DST transition and restores the relative day', async () => {
  const onchange = vi.fn();
  const view = render(DateRangeControl, { props: {
    definition: { max_span_days: 1, default: 'today' }, preset: 'today',
    label: 'Reading date', dates: ['2026-03-29T00:00:00+01:00', '2026-03-30T00:00:00+02:00'], onchange,
  } });
  await fireEvent.click(view.getByRole('button', { name: /previous day|předchozí den/i }));
  await fireEvent.click(view.getByRole('button', { name: /next day|další den/i }));
  await fireEvent.change(view.getByLabelText('Reading date', { selector: 'input' }), { target: { value: '2028-02-29' } });
  await fireEvent.click(view.getByRole('button', { name: /today|dnes/i }));
  expect(onchange.mock.calls).toEqual([
    [['2026-03-28', '2026-03-29']], [['2026-03-30', '2026-03-31']],
    [['2028-02-29', '2028-03-01']], ['today'],
  ]);
});
