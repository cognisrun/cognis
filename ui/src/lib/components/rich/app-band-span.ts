/**
 * The band paints one gradient across its whole reader, wherever its own column sits (a contents sidebar beside it
 * moves it right), and a contents sidebar starts below it, level with the page's first block. Both need the band's
 * place in the reader, which CSS cannot know: rich-app-band.css reads it from these properties.
 */
export function bandSpan(band: HTMLElement): () => void {
  const host = band.closest<HTMLElement>('[data-app-band]')!;
  const body = band.closest<HTMLElement>('.rich-body') ?? band.parentElement!;
  const size = () => {
    const left = host.getBoundingClientRect().left + host.clientLeft;
    const own = band.getBoundingClientRect();
    band.style.setProperty('--app-band-offset', `${own.left - left}px`);
    band.style.setProperty('--app-band-span', `${host.clientWidth}px`);
    const below = own.bottom + parseFloat(getComputedStyle(band).marginBottom) - body.getBoundingClientRect().top;
    host.style.setProperty('--app-band-clear', `${Math.max(0, below)}px`);
  };
  const observer = new ResizeObserver(size);
  observer.observe(host);
  observer.observe(band);
  observer.observe(body);
  size();
  return () => {
    observer.disconnect();
    host.style.removeProperty('--app-band-clear');
  };
}
