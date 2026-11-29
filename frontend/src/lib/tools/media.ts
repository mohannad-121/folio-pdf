/**
 * Rich media feature module: Acrobat's "Rich Media" tools (add video / sound, streaming media,
 * multimedia listing, extraction, playback settings, posters and removal).
 * Backend: backend/app/tools/media.py (prefix /api/media).
 *
 * AM PDF Editor's viewer plays embedded and linked video and audio in place (MediaLayer.tsx, fed by
 * GET /api/media/{file_id}/stream/{xref}) with the trim points, chapters and control skin set here.
 * Its Media panel also has "Insert video or sound": draw the region on the page, then pick the file.
 */
import type { OptionField, ToolDef } from '../tools'

const MEDIA_ACCEPT = '.mp4,.m4v,.mov,.webm,.mp3,.m4a,.wav'
const IMAGE_ACCEPT = '.png,.jpg,.jpeg,.webp,.gif,.bmp,.tif,.tiff'

const PLACEMENT: OptionField[] = [
  { type: 'number', key: 'page', label: 'Page', min: 1, step: 1, default: 1 },
  {
    type: 'text',
    key: 'rect',
    label: 'Position (x0, y0, x1, y1)',
    placeholder: '72, 100, 392, 280',
    help: 'Points from the top-left of the page as shown. Leave empty to centre it.',
  },
  { type: 'text', key: 'title', label: 'Title', placeholder: 'Product demo', help: 'Shown on the poster and as the annotation tooltip.' },
]

const POSTER: OptionField[] = [
  {
    type: 'select',
    key: 'poster',
    label: 'Poster',
    default: 'auto',
    options: [
      { value: 'auto', label: 'Automatic (video frame or play button)' },
      { value: 'auto-placeholder', label: 'Play-button placeholder' },
      { value: 'frame', label: 'Frame from the video' },
      { value: 'none', label: 'Plain black with play icon' },
    ],
    help: 'Video frames need ffmpeg on the server; otherwise a placeholder is drawn.',
  },
  { type: 'file', key: 'poster_image_file_id', label: 'Poster image (optional)', accept: IMAGE_ACCEPT, help: 'Overrides the poster choice above.' },
  { type: 'number', key: 'poster_time_s', label: 'Frame time (seconds)', min: 0, step: 0.5, default: 1 },
]

const ACTIVATION: OptionField = {
  type: 'select',
  key: 'activation',
  label: 'Start playing',
  default: 'click',
  options: [
    { value: 'click', label: 'When clicked' },
    { value: 'page-open', label: 'When the page opens' },
    { value: 'page-visible', label: 'When the page is visible' },
  ],
}

const DEACTIVATION: OptionField = {
  type: 'select',
  key: 'deactivation',
  label: 'Stop playing',
  default: 'page-close',
  options: [
    { value: 'page-close', label: 'When the page closes' },
    { value: 'page-invisible', label: 'When the page is not visible' },
    { value: 'click', label: 'Only when the user stops it' },
  ],
}

const PLAYBACK: OptionField[] = [
  ACTIVATION,
  DEACTIVATION,
  { type: 'number', key: 'volume', label: 'Volume (%)', min: 0, max: 100, step: 5, default: 100 },
  { type: 'number', key: 'window_width', label: 'Floating window width (pt)', min: 64, max: 4096, step: 10, default: 640 },
  { type: 'number', key: 'window_height', label: 'Floating window height (pt)', min: 64, max: 4096, step: 10, default: 360 },
  { type: 'checkbox', key: 'controls', label: 'Show playback controls', default: true },
  { type: 'checkbox', key: 'autoplay', label: 'Play as soon as it is activated', default: false },
  { type: 'checkbox', key: 'loop', label: 'Loop', default: false },
  { type: 'checkbox', key: 'floating_window', label: 'Play in a floating window', default: false },
  {
    type: 'checkbox',
    key: 'fallback',
    label: 'Add legacy Screen fallback',
    default: false,
    help: 'Also adds a PDF 1.5 Screen annotation with a Rendition action for older players.',
  },
]

/** Trim, chapters and the control skin (Acrobat's "Show Advanced Options" in Insert Video). */
const ADVANCED: OptionField[] = [
  { type: 'number', key: 'trim_start', label: 'Start at (seconds)', min: 0, step: 0.5, default: 0, help: 'Trim: playback starts here.' },
  { type: 'number', key: 'trim_end', label: 'Stop at (seconds)', min: 0, step: 0.5, help: 'Trim: playback stops here. Leave empty (or 0) to play to the end.' },
  {
    type: 'textarea',
    key: 'chapters',
    label: 'Chapters',
    placeholder: '0:00 Introduction\n1:30 Results -> page 4\n3:05 Sign up -> https://example.com',
    help: 'One per line: time (seconds, m:ss or h:mm:ss), title, and optionally "-> page N" or "-> web address" to run when the chapter starts. Shown as markers on the seek bar.',
  },
  { type: 'color', key: 'skin_color', label: 'Control bar colour', default: '#111827' },
  { type: 'number', key: 'skin_opacity', label: 'Control bar opacity', min: 0.1, max: 1, step: 0.05, default: 1 },
  { type: 'checkbox', key: 'skin_autohide', label: 'Hide the controls while playing', default: false },
]

const XREF: OptionField = {
  type: 'text',
  key: 'xref',
  label: 'Media xref',
  placeholder: '12',
  help: 'The xref number shown by List Multimedia.',
}

/** Select with an empty "keep" choice: an empty value is not sent, so the current setting stays. */
const keep = (key: string, label: string, options: { value: string; label: string }[]): OptionField => ({
  type: 'select',
  key,
  label,
  default: '',
  options: [{ value: '', label: 'Keep current' }, ...options],
})

const ON_OFF = [
  { value: 'on', label: 'On' },
  { value: 'off', label: 'Off' },
]

export const TOOLS: ToolDef[] = [
  {
    id: 'embed-media',
    name: 'Add Video or Sound',
    description: 'Embed an MP4, MOV, WebM, MP3, M4A or WAV file on a page as rich media with a poster and playback settings.',
    category: 'edit',
    icon: 'Clapperboard',
    input: { kind: 'pdf' },
    endpoint: '/api/media/embed',
    options: [
      { type: 'file', key: 'media_file_id', label: 'Video or audio file', accept: MEDIA_ACCEPT, help: 'MP4, M4V, MOV, WebM, MP3, M4A or WAV.' },
      {
        type: 'select',
        key: 'kind',
        label: 'Media type',
        default: 'auto',
        options: [
          { value: 'auto', label: 'Detect from the file' },
          { value: 'video', label: 'Video' },
          { value: 'audio', label: 'Audio only' },
        ],
      },
      ...PLACEMENT,
      ...POSTER,
      ...PLAYBACK,
      ...ADVANCED,
      { type: 'checkbox', key: 'allow_unverified', label: 'Embed even if the file header is not recognised', default: false },
    ],
  },
  {
    id: 'link-media',
    name: 'Add Streaming Media',
    description: 'Place video or audio that streams from a web address, so the PDF stays small.',
    category: 'edit',
    icon: 'Link2',
    input: { kind: 'pdf' },
    endpoint: '/api/media/link',
    options: [
      { type: 'text', key: 'url', label: 'Media URL', placeholder: 'https://example.com/talk.mp4', help: 'http(s), rtmp or rtsp address of the media file or stream.' },
      {
        type: 'select',
        key: 'kind',
        label: 'Media type',
        default: 'auto',
        options: [
          { value: 'auto', label: 'Detect from the URL' },
          { value: 'video', label: 'Video' },
          { value: 'audio', label: 'Audio' },
        ],
      },
      { type: 'text', key: 'mime', label: 'MIME type (optional)', placeholder: 'video/mp4' },
      ...PLACEMENT,
      {
        type: 'select',
        key: 'poster',
        label: 'Poster',
        default: 'auto-placeholder',
        options: [
          { value: 'auto-placeholder', label: 'Play-button placeholder' },
          { value: 'none', label: 'Plain black with play icon' },
        ],
      },
      { type: 'file', key: 'poster_image_file_id', label: 'Poster image (optional)', accept: IMAGE_ACCEPT },
      ...PLAYBACK,
      ...ADVANCED,
    ],
  },
  {
    id: 'list-media',
    name: 'List Multimedia',
    description: 'See every video, sound, RichMedia and Screen annotation in a PDF with its file, size, type and playback settings.',
    category: 'edit',
    icon: 'ListVideo',
    input: { kind: 'pdf' },
    endpoint: '/api/media/list',
  },
  {
    id: 'extract-media',
    name: 'Extract Media File',
    description: 'Save the video or audio file embedded in a media annotation, byte for byte.',
    category: 'edit',
    icon: 'FileOutput',
    input: { kind: 'pdf' },
    endpoint: '/api/media/extract',
    options: [XREF, { type: 'text', key: 'asset', label: 'Asset name (optional)', placeholder: 'clip.mp4', help: 'Only needed when one annotation carries several files.' }],
  },
  {
    id: 'media-settings',
    name: 'Media Playback Settings',
    description: 'Change when embedded video or sound starts and stops, its controls, looping, volume, window, trim points, chapters and control bar.',
    category: 'edit',
    icon: 'SlidersHorizontal',
    input: { kind: 'pdf' },
    endpoint: '/api/media/settings',
    options: [
      XREF,
      keep('activation', 'Start playing', [
        { value: 'click', label: 'When clicked' },
        { value: 'page-open', label: 'When the page opens' },
        { value: 'page-visible', label: 'When the page is visible' },
      ]),
      keep('deactivation', 'Stop playing', [
        { value: 'page-close', label: 'When the page closes' },
        { value: 'page-invisible', label: 'When the page is not visible' },
        { value: 'click', label: 'Only when the user stops it' },
      ]),
      keep('controls', 'Playback controls', ON_OFF),
      keep('autoplay', 'Autoplay', ON_OFF),
      keep('loop', 'Loop', ON_OFF),
      keep('floating_window', 'Floating window', ON_OFF),
      { type: 'number', key: 'volume', label: 'Volume (%)', min: 0, max: 100, step: 5, help: 'Leave empty to keep the current volume.' },
      { type: 'number', key: 'window_width', label: 'Window width (pt)', min: 64, max: 4096, step: 10 },
      { type: 'number', key: 'window_height', label: 'Window height (pt)', min: 64, max: 4096, step: 10 },
      { type: 'number', key: 'trim_start', label: 'Start at (seconds)', min: 0, step: 0.5, help: 'Leave empty to keep the current start.' },
      { type: 'number', key: 'trim_end', label: 'Stop at (seconds)', min: 0, step: 0.5, help: '0 plays to the end; leave empty to keep the current end.' },
      {
        type: 'textarea',
        key: 'chapters',
        label: 'Chapters (replace)',
        placeholder: '0:00 Introduction\n1:30 Results -> page 4',
        help: 'Leave empty to keep the current chapters. One per line: time, title, optional "-> page N" or "-> web address".',
      },
      { type: 'text', key: 'skin_color', label: 'Control bar colour', placeholder: '#111827', help: 'A #rrggbb colour; leave empty to keep the current one.' },
      { type: 'number', key: 'skin_opacity', label: 'Control bar opacity', min: 0.1, max: 1, step: 0.05 },
      keep('skin_autohide', 'Hide the controls while playing', ON_OFF),
      { type: 'text', key: 'title', label: 'New title (optional)' },
    ],
  },
  {
    id: 'media-poster',
    name: 'Change Media Poster',
    description: 'Replace the poster image shown for a video or sound before it plays.',
    category: 'edit',
    icon: 'ImagePlay',
    input: { kind: 'pdf' },
    endpoint: '/api/media/poster',
    options: [
      XREF,
      { type: 'file', key: 'image_file_id', label: 'Poster image', accept: IMAGE_ACCEPT, help: 'Or leave empty and pick a generated poster below.' },
      {
        type: 'select',
        key: 'poster',
        label: 'Generated poster',
        default: 'auto-placeholder',
        options: [
          { value: 'auto-placeholder', label: 'Play-button placeholder' },
          { value: 'frame', label: 'Frame from the video (needs ffmpeg)' },
          { value: 'none', label: 'Plain black with play icon' },
        ],
      },
      { type: 'number', key: 'poster_time_s', label: 'Frame time (seconds)', min: 0, step: 0.5, default: 1 },
    ],
  },
  {
    id: 'remove-media',
    name: 'Remove Multimedia',
    description: 'Delete video and sound annotations, and the media files they embed, leaving the rest of the PDF untouched.',
    category: 'edit',
    icon: 'VideoOff',
    input: { kind: 'pdf' },
    endpoint: '/api/media/remove',
    options: [
      {
        type: 'text',
        key: 'xrefs',
        label: 'Media xrefs',
        placeholder: '12, 15',
        help: 'From List Multimedia. Leave empty and tick "Remove all" to strip every media item.',
      },
      { type: 'checkbox', key: 'remove_all', label: 'Remove all multimedia', default: false },
      { type: 'checkbox', key: 'include_fallback', label: 'Also remove paired fallback annotations', default: true },
    ],
  },
]

export const TOOL_ORDER: string[] = ['embed-media', 'link-media', 'list-media', 'media-settings', 'media-poster', 'extract-media', 'remove-media']
