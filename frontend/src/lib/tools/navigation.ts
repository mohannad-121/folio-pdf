/**
 * Navigation tools: page labels (Acrobat "Number Pages"), named destinations and auto-linking.
 * Article threads are edited in the viewer (Articles panel) through /api/navigation/articles.
 * Backed by backend/app/tools/navigation.py (`/api/navigation/*`).
 */
import type { ToolDef } from '../tools'

export const TOOLS: ToolDef[] = [
  {
    id: 'page-labels',
    name: 'Page Labels',
    description: 'Number pages the way the viewer shows them: roman front matter, appendix letters, prefixes and restarts.',
    category: 'edit',
    icon: 'Hash',
    input: { kind: 'pdf' },
    endpoint: '/api/navigation/page-labels',
    options: [
      {
        type: 'select',
        key: 'mode',
        label: 'Mode',
        default: 'ranges',
        options: [
          { value: 'ranges', label: 'Custom ranges' },
          { value: 'roman-front-matter', label: 'Roman front matter, then 1, 2, 3 …' },
          { value: 'clear', label: 'Remove all page labels' },
        ],
      },
      {
        type: 'text',
        key: 'ranges',
        label: 'Ranges',
        placeholder: '1:r; 5:D:1; 20:A:Appendix-',
        help:
          'Custom ranges, separated by ";". Each is start:style[:first number][:prefix], e.g. "1:r" (i, ii, iii from page 1), ' +
          '"5:D:1" (1, 2, 3 restarting at page 5), "20:A:Appendix-" (Appendix-A, Appendix-B …). ' +
          'For a numeric prefix leave the first number empty: "1:D::2024-". The prefix is kept exactly, spaces included. ' +
          'Styles: D = 1 2 3, R = I II III, r = i ii iii, A = A B C, a = a b c, none = prefix only. The first range must start at page 1.',
      },
      {
        type: 'number',
        key: 'front_pages',
        label: 'Front-matter pages',
        min: 1,
        default: 2,
        help: 'Roman front matter mode: pages 1…N get i, ii, iii; the rest restart at 1.',
      },
    ],
  },
  {
    id: 'named-destinations',
    name: 'Named Destinations',
    description: 'Add, rename or remove named destinations that links and bookmarks can jump to, and find unused ones.',
    category: 'edit',
    icon: 'Anchor',
    input: { kind: 'pdf' },
    endpoint: '/api/navigation/destinations',
    options: [
      {
        type: 'select',
        key: 'action',
        label: 'Action',
        default: 'add',
        options: [
          { value: 'add', label: 'Add or update a destination' },
          { value: 'rename', label: 'Rename a destination' },
          { value: 'remove', label: 'Remove destinations' },
        ],
      },
      {
        type: 'text',
        key: 'name',
        label: 'Name',
        placeholder: 'chapter-2',
        help: 'The destination name (add/rename), or the name to remove.',
      },
      { type: 'number', key: 'page', label: 'Page', min: 1, step: 1, help: 'Add: the page the destination opens.' },
      {
        type: 'select',
        key: 'kind',
        label: 'View',
        default: 'Fit',
        options: [
          { value: 'Fit', label: 'Fit page' },
          { value: 'XYZ', label: 'Position and zoom (X, Y, Zoom)' },
          { value: 'FitH', label: 'Fit width at Y' },
          { value: 'FitV', label: 'Fit height at X' },
          { value: 'FitB', label: 'Fit visible content' },
        ],
      },
      { type: 'number', key: 'x', label: 'X (pt from left)', min: 0, step: 1 },
      { type: 'number', key: 'y', label: 'Y (pt from top)', min: 0, step: 1 },
      { type: 'number', key: 'zoom', label: 'Zoom', min: 0, step: 0.25, help: '1 = 100 %. 0 or empty keeps the current zoom.' },
      { type: 'text', key: 'new_name', label: 'New name', placeholder: 'intro', help: 'Rename: links and bookmarks using the old name are updated too.' },
      {
        type: 'text',
        key: 'names',
        label: 'Names to remove',
        placeholder: 'old-dest, draft-2',
        help: 'Remove: comma-separated. The result lists every remaining destination and which are unused.',
      },
    ],
  },
  {
    id: 'auto-link',
    name: 'Auto-link URLs',
    description: 'Detect web addresses and e-mail addresses in the text and make them clickable links.',
    category: 'edit',
    icon: 'Link',
    input: { kind: 'pdf' },
    endpoint: '/api/navigation/autolink',
    options: [
      { type: 'pages', key: 'pages', label: 'Pages', default: 'all' },
      { type: 'checkbox', key: 'urls', label: 'Link web addresses (http, https, ftp, www.)', default: true },
      { type: 'checkbox', key: 'emails', label: 'Link e-mail addresses (mailto:)', default: true },
      { type: 'checkbox', key: 'underline', label: 'Underline new links', default: false },
      { type: 'color', key: 'color', label: 'Underline colour', default: '#1a56db' },
      {
        type: 'select',
        key: 'highlight',
        label: 'Click highlight',
        default: 'invert',
        options: [
          { value: 'invert', label: 'Invert' },
          { value: 'outline', label: 'Outline' },
          { value: 'push', label: 'Push' },
          { value: 'none', label: 'None' },
        ],
      },
    ],
  },
]

export const TOOL_ORDER: string[] = ['page-labels', 'named-destinations', 'auto-link']
