export default (globalThis as typeof globalThis & { katex?: typeof import('katex').default }).katex;
