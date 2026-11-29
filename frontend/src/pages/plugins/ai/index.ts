/** Public surface of the AI plugin for other features (the viewer mounts AssistantPanel). */
export { default as AssistantPanel, PlanPreview } from './AssistantPanel'
export type { AssistantPanelProps } from './AssistantPanel'
export * as aiClient from './aiClient'
export type { Citation, ChatAnswer, PlanStep, AiStatus } from './aiClient'
export { RewriteBox } from './WritingTab'
export { useAiStatus } from './ui'
