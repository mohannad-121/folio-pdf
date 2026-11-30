/**
 * Right rail of the workspace: the only place that toggles the common document panels (pages,
 * comments, bookmarks and outline, attachments, layers, search) and Properties. Zoom, fit, rotate
 * and the page layout live in the status bar; the rare panels open from All tools.
 */
import { Bookmark, Images, Layers, MessageSquare, PanelRight, Paperclip, Search } from 'lucide-react'
import type { ReactNode } from 'react'
import { useShortcuts, effectiveKeys, formatCombo, type CommandId } from '../shortcuts'
import { useViewer } from '../store'
import type { SidebarTab } from '../types'
import { IconButton } from '../components/ui'
import { useW } from './text'
import { translate } from '../../lib/i18n'

const I = 17

interface PanelBtn {
  tab: SidebarTab
  key: string
  label: string
  desc: string
  icon: ReactNode
  cmd?: CommandId
}

const PANELS: PanelBtn[] = [
  { tab: 'thumbnails', key: 'pages', get label() { return translate('common.pages') }, get desc() { return translate('viewer.workspace.rightRail.pageThumbnailsJumpReorderRotate') }, icon: <Images size={I} />, cmd: 'sidebar' },
  { tab: 'annotations', key: 'comments', get label() { return translate('common.comments') }, get desc() { return translate('viewer.workspace.rightRail.allCommentsAndMarkupsWith') }, icon: <MessageSquare size={I} /> },
  { tab: 'bookmarks', key: 'bookmarks', get label() { return translate('common.bookmarks') }, get desc() { return translate('viewer.workspace.rightRail.jumpToBookmarkedPlacesAdd') }, icon: <Bookmark size={I} /> },
  { tab: 'attachments', key: 'attachments', get label() { return translate('common.attachments') }, get desc() { return translate('viewer.workspace.rightRail.filesEmbeddedInThisPdf') }, icon: <Paperclip size={I} /> },
  { tab: 'layers', key: 'layers', get label() { return translate('viewer.workspace.rightRail.layers') }, get desc() { return translate('viewer.workspace.rightRail.showOrHideTheLayers') }, icon: <Layers size={I} /> },
  { tab: 'search', key: 'search', get label() { return translate('common.search') }, get desc() { return translate('viewer.workspace.rightRail.findWordsInTheDocument') }, icon: <Search size={I} />, cmd: 'find' },
]

export default function RightRail() {
  const w = useW()
  const open = useViewer((s) => s.sidebarOpen)
  const tab = useViewer((s) => s.sidebarTab)
  const propsOpen = useViewer((s) => s.propsOpen)
  const overrides = useShortcuts((s) => s.overrides)
  const v = useViewer.getState
  const keyOf = (c?: CommandId) => {
    const k = c ? effectiveKeys(c, overrides)[0] : undefined
    return k ? formatCombo(k) : undefined
  }
  const toggle = (t: SidebarTab) => {
    const s = v()
    if (s.sidebarOpen && (s.sidebarTab === t || (t === 'bookmarks' && s.sidebarTab === 'outline'))) s.setSidebar(false)
    else {
      s.setSidebar(true, t)
      if (t === 'search') requestAnimationFrame(() => document.querySelector<HTMLInputElement>('[data-search-input]')?.focus())
    }
  }
  return (
    <div role="toolbar" aria-orientation="vertical" aria-label={w('ws.railPanels', 'Panels')} className="v-rail flex w-11 shrink-0 flex-col items-center gap-1 overflow-y-auto border-s border-neutral-200 bg-white py-2 [scrollbar-width:none] dark:border-neutral-800 dark:bg-neutral-950">
      {PANELS.map((p) => (
        <IconButton key={p.key} label={w(`ws.rail.${p.key}`, p.label)} desc={w(`ws.railDesc.${p.key}`, p.desc)} shortcut={keyOf(p.cmd)} tipSide="left" active={open && (tab === p.tab || (p.tab === 'bookmarks' && tab === 'outline'))} onClick={() => toggle(p.tab)}>
          {p.icon}
        </IconButton>
      ))}
      <IconButton label={w('ws.rail.props', 'Properties')} desc={w('ws.railDesc.props', 'Properties of the selected item or the document.')} tipSide="left" active={propsOpen} onClick={() => v().setPropsOpen(!propsOpen)}>
        <PanelRight size={I} />
      </IconButton>
    </div>
  )
}
