import { afterEach, expect, it, vi } from 'vitest';
import { prepareOnSelection } from './native-selection';

afterEach(() => { document.body.replaceChildren(); document.getSelection()?.removeAllRanges(); });

function select(node: Node) {
  const range = document.createRange(); range.selectNodeContents(node);
  const selection = document.getSelection()!; selection.removeAllRanges(); selection.addRange(range);
  document.dispatchEvent(new Event('selectionchange'));
}

it('loads comments for a selection made with touch handles, which send no pointer event', () => {
  document.body.innerHTML = '<p id="inside">Synthetic finding</p><p id="outside">Other text</p>';
  const root = document.getElementById('inside')!, prepare = vi.fn();
  const action = prepareOnSelection(root, { bound: false, prepare });

  select(document.getElementById('outside')!);
  expect(prepare).not.toHaveBeenCalled();
  select(root);
  expect(prepare).toHaveBeenCalledTimes(1);
  action.destroy();
});
