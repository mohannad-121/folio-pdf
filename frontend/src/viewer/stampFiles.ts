/** Picture files placed as stamps (they share the image box of signatures; the UI names them "Stamp"). */
const ids = new Set<string>()

export const markStampFile = (fileId: string): void => void ids.add(fileId)
export const isStampFile = (fileId: string | undefined | null): boolean => !!fileId && ids.has(fileId)
