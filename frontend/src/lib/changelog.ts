/**
 * "What's new": shown as a dismissible card on the home page and in the viewer's Help menu.
 * Newest release first. `id` must change for a release to show the card again after a user
 * dismissed the previous one. Entries stay in English (like tool names; see lib/i18n.ts).
 */
export interface ChangelogItem {
  title: string
  text: string
  /** Optional in-app link (route) to try it. */
  to?: string
}

export interface ChangelogRelease {
  id: string
  date: string
  title: string
  items: ChangelogItem[]
}

export const CHANGELOG: ChangelogRelease[] = [
  {
    id: '2026-11-acrobat-parity',
    date: '2026-11-28',
    title: 'A full PDF workstation',
    items: [
      { title: 'Tabs, bookmarks and presentation', text: 'Open several documents in tabs, keep personal bookmarks, present full screen with transitions, or read in a text-only reflow view.', to: '/view' },
      { title: 'Real text and image editing', text: 'Edit lines or whole paragraphs in place, find and replace, check spelling, and crop, rotate or replace images.', to: '/tools/edit' },
      { title: 'Your workspace, your way', text: 'Customize the viewer toolbar with presets, rebind every keyboard shortcut, and use AM PDF Editor in English, العربية, Español, Français, Deutsch or Português.' },
      { title: 'A proper print dialog', text: 'Page ranges, copies, paper and sizing, two-sided instructions, comment summaries, grayscale and print-as-image, or save the print-ready PDF.' },
      { title: 'Print production', text: 'Preflight, page boxes, printer marks, separations previews, posters and Bates numbering for professional output.' },
      { title: 'Review and compare', text: 'Comment threads and summaries, side-by-side comparison, layers, attachments and portfolios.' },
      { title: 'Forms, stamps and certificates', text: 'Advanced form fields and calculations, dynamic stamps, certificate signatures and validation.' },
      { title: 'Scan, create and standards', text: 'Scan to searchable PDF, create PDFs from scratch, accessibility fixes and PDF/A, PDF/UA and PDF/X checks.' },
      { title: 'Automate', text: 'Saved actions, document policies, scripting and a catalog to index your PDFs.' },
      { title: 'Desktop app', text: 'Open from URL, recent files, set AM PDF Editor as your default PDF app, and native print and presentation menus.' },
    ],
  },
]

export const LATEST_RELEASE = CHANGELOG[0]
