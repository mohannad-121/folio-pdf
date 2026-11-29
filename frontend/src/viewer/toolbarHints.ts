/**
 * One-line tooltip descriptions for the viewer's toolbar controls, keyed by the control's entry
 * key (Toolbar.tsx). English fallbacks of `tbh.<key>`; the i18n phase adds translations.
 */
import { translate, type MessageKey } from '../lib/i18n'

export const TOOLBAR_HINTS: Record<string, string> = {
  get sidebar() { return translate('viewer.toolbarHints.showOrHideTheTools') },
  get select() { return translate('viewer.toolbarHints.selectTextCommentsAndObjects') },
  get hand() { return translate('viewer.toolbarHints.dragToScrollThePage') },
  get 'markup-highlight'() { return translate('viewer.toolbarHints.selectTextToHighlightIt') },
  get 'markup-underline'() { return translate('viewer.toolbarHints.selectTextToUnderlineIt') },
  get 'markup-strikeout'() { return translate('viewer.toolbarHints.selectTextToStrikeIt') },
  get 'markup-squiggly'() { return translate('viewer.toolbarHints.selectTextToAddA') },
  get draw() { return translate('viewer.toolbarHints.drawFreehandWithAPen') },
  get eraser() { return translate('viewer.toolbarHints.eraseStrokesYouDrewAnd') },
  get 'shape-rect'() { return translate('viewer.toolbarHints.dragToDrawARectangle') },
  get 'shape-ellipse'() { return translate('viewer.toolbarHints.dragToDrawAnEllipse') },
  get 'shape-line'() { return translate('viewer.toolbarHints.dragToDrawAStraight') },
  get 'shape-arrow'() { return translate('viewer.toolbarHints.dragToDrawAnArrow') },
  get text() { return translate('viewer.toolbarHints.clickOnThePageTo') },
  get 'edit-text'() { return translate('viewer.toolbarHints.clickExistingTextToRetype') },
  get 'edit-object'() { return translate('viewer.toolbarHints.selectLinesShapesAndFills') },
  get note() { return translate('viewer.toolbarHints.clickToPinASticky') },
  get comment() { return translate('viewer.toolbarHints.commentToolsCalloutsTextBoxes') },
  get measure() { return translate('viewer.toolbarHints.measureDistancesPerimetersAndAreas') },
  get snapshot() { return translate('viewer.toolbarHints.dragARectangleToCopy') },
  get image() { return translate('viewer.toolbarHints.insertAPictureFromYour') },
  get link() { return translate('viewer.toolbarHints.dragARectangleToMake') },
  get redact() { return translate('viewer.toolbarHints.markContentToBlackOut') },
  get sign() { return translate('viewer.toolbarHints.addYourSignatureInitialsOr') },
  get stamp() { return translate('viewer.toolbarHints.stampThePageWithApproved') },
  get forms() { return translate('viewer.toolbarHints.fillInTheFormFields') },
  get prepare() { return translate('viewer.toolbarHints.designAFillableFormAdd') },
  get certify() { return translate('viewer.toolbarHints.signOrCertifyWithA') },
  get organize() { return translate('viewer.toolbarHints.rearrangeRotateInsertAndDelete') },
  get present() { return translate('viewer.toolbarHints.showTheDocumentFullScreen') },
  get reflow() { return translate('viewer.toolbarHints.readTheTextAsOne') },
  get bookmark() { return translate('viewer.toolbarHints.bookmarkTheCurrentPage') },
  get view() { return translate('viewer.toolbarHints.pageLayoutRulersGridColours') },
  get undo() { return translate('viewer.toolbarHints.undoTheLastChange') },
  get redo() { return translate('viewer.toolbarHints.redoTheChangeYouUndid') },
  get search() { return translate('viewer.toolbarHints.findWordsInTheDocument') },
  get readaloud() { return translate('viewer.toolbarHints.haveTheDocumentReadOut') },
  get info() { return translate('viewer.toolbarHints.documentPropertiesTitleAuthorFonts') },
  get 'open-url'() { return translate('viewer.toolbarHints.openAPdfFromA') },
  get print() { return translate('viewer.toolbarHints.printTheDocumentOrSave') },
  get download() { return translate('viewer.toolbarHints.downloadTheSavedDocument') },
  get props() { return translate('viewer.toolbarHints.showOrHideTheProperties') },
  get ai() { return translate('viewer.toolbarHints.askTheAiAssistantAbout') },
  get share() { return translate('viewer.toolbarHints.shareALinkRequestSignatures') },
  get library() { return translate('viewer.toolbarHints.saveToOrOpenFrom') },
  get cloud() { return translate('viewer.toolbarHints.openFromOrSaveTo') },
  get more() { return translate('viewer.toolbarHints.toolsThatAreNotOn') },
  get customize() { return translate('viewer.toolbarHints.chooseWhichToolsTheToolbar') },
  get help() { return translate('viewer.toolbarHints.keyboardShortcutsWhatIsNew') },
  get save() { return translate('viewer.toolbarHints.saveYourChangesAsA') },
}

/** The translated hint for `key` (English when the locale has none). */
export function toolbarHint(key: string): string | undefined {
  const en = TOOLBAR_HINTS[key]
  if (!en) return undefined
  const id = `tbh.${key}` as MessageKey
  const s = translate(id)
  return s && s !== id ? s : en
}
