/**
 * Listing art: the colour an app's banner card and hero slide sit on. It is the app's own colour, so it stays the same
 * in every theme family and in light and dark; only the store chrome around it follows the theme.
 */

type Rgb = [number, number, number];

/** Deep tones of the manifest accent names; white text keeps at least 4.5:1 on each (store-art.test.ts). */
export const ACCENT_ART: Record<string, Rgb> = {
  blue: [31, 78, 140], sky: [29, 99, 145], cyan: [19, 106, 120], teal: [23, 106, 85], green: [47, 107, 74],
  lime: [75, 106, 23], amber: [148, 84, 11], orange: [168, 77, 11], yellow: [124, 98, 9], red: [163, 53, 44],
  rose: [161, 50, 79], pink: [156, 47, 104], violet: [91, 61, 153], purple: [106, 53, 147], indigo: [59, 74, 156],
  brown: [74, 46, 31], slate: [58, 70, 84],
};

export interface ArtTone {
  /** The background colour as a CSS value. */
  background: string;
  /** Which ink reads on it: white text, or near-black text. */
  ink: 'light' | 'dark';
}

/** The near-black ink, as the `--art-ink-dark` value in store-art.css. */
const DARK_INK: Rgb = [21, 24, 29];

function luminance([r, g, b]: Rgb): number {
  const channel = (value: number) => {
    const c = value / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
}

/** WCAG contrast ratio of two colours. */
export function contrastRatio(a: Rgb, b: Rgb): number {
  const [x, y] = [luminance(a), luminance(b)];
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
}

/** The ink of the two that reads better on `rgb`. */
export const inkFor = (rgb: Rgb): ArtTone['ink'] =>
  contrastRatio(rgb, [255, 255, 255]) >= contrastRatio(rgb, DARK_INK) ? 'light' : 'dark';

const css = ([r, g, b]: Rgb): string => `rgb(${r} ${g} ${b})`;

/** The art colour of a manifest accent name; a missing or unknown name (Cognis Store sends none) is slate. */
export function accentTone(accent: string | null | undefined): ArtTone {
  const name = accent?.toLowerCase();
  // The manifest accepts any string: only the palette's own names count (never `constructor` or `__proto__`).
  const rgb = name && Object.hasOwn(ACCENT_ART, name) ? ACCENT_ART[name] : ACCENT_ART.slate;
  return { background: css(rgb), ink: inkFor(rgb) };
}

/**
 * The colour along a loaded banner's left edge, which a hero slide extends behind its text so the banner has no seam.
 * Banners come from the store media route on this origin, so a canvas can read them. Null when it cannot.
 */
export function bannerEdgeTone(image: HTMLImageElement): ArtTone | null {
  if (!image.complete || !image.naturalWidth) return null;
  const canvas = document.createElement('canvas');
  canvas.width = 4;
  canvas.height = 16;
  const context = canvas.getContext('2d', { willReadFrequently: true });
  if (!context) return null;
  context.drawImage(image, 0, 0, Math.max(1, image.naturalWidth * 0.04), image.naturalHeight, 0, 0, 4, 16);
  let data: Uint8ClampedArray;
  try {
    ({ data } = context.getImageData(0, 0, 4, 16));
  } catch {
    // A tainted canvas: the banner did not come from this origin after all.
    return null;
  }
  const sum = [0, 0, 0];
  for (let index = 0; index < data.length; index += 4) {
    sum[0] += data[index];
    sum[1] += data[index + 1];
    sum[2] += data[index + 2];
  }
  const pixels = data.length / 4;
  const rgb = sum.map((value) => Math.round(value / pixels)) as Rgb;
  return { background: css(rgb), ink: inkFor(rgb) };
}
