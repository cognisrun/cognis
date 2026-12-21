import File from 'lucide-svelte/icons/file';
import FileArchive from 'lucide-svelte/icons/file-archive';
import FileBraces from 'lucide-svelte/icons/file-braces';
import FileCode from 'lucide-svelte/icons/file-code';
import FileImage from 'lucide-svelte/icons/file-image';
import FileMusic from 'lucide-svelte/icons/file-music';
import FileSpreadsheet from 'lucide-svelte/icons/file-spreadsheet';
import FileText from 'lucide-svelte/icons/file-text';
import FileType from 'lucide-svelte/icons/file-type';
import Film from 'lucide-svelte/icons/film';
import Globe from 'lucide-svelte/icons/globe';
import Newspaper from 'lucide-svelte/icons/newspaper';
import Presentation from 'lucide-svelte/icons/presentation';
import type { FileKind } from '$lib/library';

/** The icon of each kind of file, wherever a file or document shows without its own icon. */
export const fileKindIcons = {
  rich: Newspaper, markdown: FileText, text: FileText, pdf: FileType, image: FileImage, spreadsheet: FileSpreadsheet,
  json: FileBraces, code: FileCode, html: Globe, archive: FileArchive, audio: FileMusic, video: Film,
  presentation: Presentation, generic: File,
} satisfies Record<FileKind, unknown>;
