/**
 * AI plugin: the AI Assistant page, PDF Spaces and the public shared-answer page. Claims the AI tool cards (/tools/ai-*) so they
 * land on these pages instead of a generic form. Components are lazy-loaded; this module stays tiny.
 * The reusable chat panel for the viewer is exported from ./ai/index.ts (AssistantPanel, aiClient).
 */
import { lazy } from 'react'
import type { PluginNav, PluginRoute } from '../../lib/plugins'
import { translate } from '../../lib/i18n'

const assistant = { Component: lazy(() => import('./ai/AssistantPage')) }
const spaces = { Component: lazy(() => import('./ai/SpacesPage')) }

export const routes: PluginRoute[] = [
  { path: 'assistant', ...assistant },
  { path: 'tools/ai-assistant', ...assistant },
  { path: 'tools/ai-summary', ...assistant },
  { path: 'tools/ai-rewrite', ...assistant },
  { path: 'tools/ai-actions', ...assistant },
  { path: 'tools/ai-redact', ...assistant },
  { path: 'tools/ai-audio-overview', ...assistant },
  { path: 'tools/ai-slides', ...assistant },
  { path: 'spaces', ...spaces },
  { path: 'tools/pdf-spaces', ...spaces },
  { path: 'spaces/:id', Component: lazy(() => import('./ai/SpaceWorkspace')) },
  { path: 'spaces/join/:token', Component: lazy(() => import('./ai/JoinPage')), bare: true },
  // public, expiring snapshot of one answer (question, answer, cited quotes)
  { path: 'ai/shared/:token', Component: lazy(() => import('./ai/SharedAnswerPage')), bare: true },
]

export const nav: PluginNav[] = [{ to: '/assistant', get label() { return translate('ai.plugin.aiAssistant') } }]
