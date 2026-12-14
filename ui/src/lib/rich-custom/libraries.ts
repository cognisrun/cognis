/**
 * Platform libraries a custom block may declare. The frame has no network, so the
 * viewer fetches each pinned file from Cognis's own origin, verifies its SRI hash,
 * and passes the code into the frame. `libraries.test.ts` catches changes to the
 * pinned bytes, including when a library is updated or regenerated.
 */
import pins from '../../../../cognis/rendering/assets/custom-library-pins.json';
import chartUrl from '../../../node_modules/chart.js/dist/chart.umd.min.js?url';
import d3Url from '../../../node_modules/d3/dist/d3.min.js?url';
import threeUrl from './vendor/three.global.min.txt?url&no-inline';

export const CUSTOM_LIBRARIES = {
  // Chart.js 4: canvas charts, exposed as `Chart`. Already the Rich chart renderer.
  chartjs: { url: chartUrl, integrity: pins.chartjs.integrity },
  // d3 7: scales, shapes and layouts for bespoke SVG views, exposed as `d3`.
  d3: { url: d3Url, integrity: pins.d3.integrity },
  // The Apple startup HTML contains even lazy modules. Fetch the hashed file from
  // the selected server instead: WKWebView cannot fetch it across to cognisbundle:.
  three: {
    url: __COGNIS_APPLE_BUNDLE__
      ? `/_app/immutable/assets/${threeUrl.slice(threeUrl.lastIndexOf('/') + 1)}`
      : threeUrl,
    integrity: pins.three.integrity,
  },
} as const;
export type CustomLibrary = keyof typeof CUSTOM_LIBRARIES;

const loaded = new Map<CustomLibrary, Promise<string>>();

/** Load each declared library once per page, rejecting bytes that do not match the pin. */
export function loadCustomLibrary(name: CustomLibrary): Promise<string> {
  let code = loaded.get(name);
  if (!code) {
    const { url, integrity } = CUSTOM_LIBRARIES[name];
    code = fetch(url, { integrity, credentials: 'omit', referrerPolicy: 'no-referrer' }).then(response => {
      if (!response.ok) throw new Error(`The ${name} library could not be loaded.`);
      return response.text();
    });
    code.catch(() => loaded.delete(name));
    loaded.set(name, code);
  }
  return code;
}
