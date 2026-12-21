/** Labels the item list writes itself, in the document's language. */
export type ItemLanguage = 'cs' | 'en';

const CS = {
  done: 'Hotovo', snooze: 'Odložit', edit: 'Upravit', decide: 'Rozhodnout', delegate: 'Delegovat',
  ask: 'Zeptat se agenta', open: 'Otevřít zdroj', drop: 'Zahodit', more: 'Další akce',
  undo: 'Vrátit', retry: 'Znovu', undone: 'Vráceno', failed: 'Nepodařilo se',
  hour: 'Za hodinu', evening: 'Dnes večer', eveningTomorrow: 'Zítra večer', morning: 'Zítra ráno', morningToday: 'Ráno',
  next_week: 'Příští týden', pick: 'Vybrat datum a čas…', snoozeTitle: (title: string) => `Odložit „${title}“`,
  snoozeAt: 'Odložit na', confirm: 'Potvrdit', cancel: 'Zrušit', close: 'Zavřít',
  capturePlaceholder: 'Přidat… třeba „Zavolat instalatérovi zítra v 9“', capturePlaceholderShort: 'Přidat… třeba „Zavolat zítra v 9“', captureHint: 'Enter přidá · Shift+Enter přidá a otevře detail · Esc zruší',
  removeWhen: 'Bez termínu', add: 'Přidat', overdue: 'po termínu', today: 'dnes', tomorrow: 'zítra', yesterday: 'včera',
  note: 'Poznámka', saveNote: 'Uložit poznámku', history: 'Historie', source: 'Zdroj', work: 'Práce', details: 'Podrobnosti',
  keys: [['j', 'k', 'pohyb'], ['x', 'hotovo'], ['s', 'odložit'], ['e', 'upravit'], ['a', 'agent'], ['↵', 'detail'], ['n', 'nová'], ['z', 'vrátit']] as string[][],
  empty: 'Nic tu není.', choose: 'Vyberte možnost', decidedNote: 'Rozhodnuto…', otherChoice: 'Jinak…', options: 'Možnosti',
  historyEmpty: 'Zatím jste tu nic neudělali.', loadMore: 'Načíst další', running: 'Probíhá', completed: 'Hotovo',
  cancelled: 'Zrušeno', undoGone: { undone: 'Už vráceno', changed: 'Položka se mezitím změnila', no_result: 'Nelze vrátit', other: 'Spustil někdo jiný', revised: 'Aplikace se mezitím změnila' },
  hide: 'Skrýt', workPending: 'Práce se připravuje',
  showAll: (count: number) => count >= 2 && count <= 4 ? `Zobrazit všechny ${count}` : `Zobrazit všech ${count}`,
  savedUnseen: 'Uloženo, ale seznam se nepodařilo obnovit. Načtěte stránku znovu.',
};

const EN: typeof CS = {
  done: 'Done', snooze: 'Snooze', edit: 'Edit', decide: 'Decide', delegate: 'Delegate',
  ask: 'Ask agent', open: 'Open source', drop: 'Drop', more: 'More actions',
  undo: 'Undo', retry: 'Retry', undone: 'Undone', failed: 'Failed',
  hour: 'In an hour', evening: 'This evening', eveningTomorrow: 'Tomorrow evening', morning: 'Tomorrow morning', morningToday: 'This morning',
  next_week: 'Next week', pick: 'Pick date and time…', snoozeTitle: (title: string) => `Snooze “${title}”`,
  snoozeAt: 'Snooze until', confirm: 'Confirm', cancel: 'Cancel', close: 'Close',
  capturePlaceholder: 'Add… e.g. “Call the plumber tomorrow at 9”', capturePlaceholderShort: 'Add… e.g. “Call Sam at 9”', captureHint: 'Enter adds · Shift+Enter adds and opens · Esc cancels',
  removeWhen: 'No date', add: 'Add', overdue: 'overdue', today: 'today', tomorrow: 'tomorrow', yesterday: 'yesterday',
  note: 'Note', saveNote: 'Save note', history: 'History', source: 'Source', work: 'Work', details: 'Details',
  keys: [['j', 'k', 'move'], ['x', 'done'], ['s', 'snooze'], ['e', 'edit'], ['a', 'agent'], ['↵', 'detail'], ['n', 'new'], ['z', 'undo']],
  empty: 'Nothing here.', choose: 'Choose an option', decidedNote: 'Decided…', otherChoice: 'Something else…', options: 'Options',
  historyEmpty: 'You have not done anything here yet.', loadMore: 'Load more', running: 'Running', completed: 'Done',
  cancelled: 'Cancelled', undoGone: { undone: 'Already undone', changed: 'The item changed since', no_result: 'Cannot be undone', other: 'Run by someone else', revised: 'The app changed since' },
  hide: 'Hide', workPending: 'Work is starting',
  showAll: (count: number) => `Show all ${count}`,
  savedUnseen: 'Saved, but the list could not be refreshed. Reload the page.',
};

export type ItemCopy = typeof CS;

export function itemCopy(language: ItemLanguage): ItemCopy {
  return language === 'cs' ? CS : EN;
}
