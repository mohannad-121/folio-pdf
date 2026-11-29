/** Icons of the form designer's field kinds and the drag-and-drop type of the palette. */
import { Calendar, CheckSquare, ChevronDownSquare, CircleDot, Image as ImageIcon, List, MousePointerClick, PenLine, QrCode, Signature, TextCursorInput, Type } from 'lucide-react'
import type { ReactNode } from 'react'
import type { DesignKind } from '../types'

export const KIND_ICONS: Record<DesignKind | 'unknown', ReactNode> = {
  text: <Type size={12} />,
  multiline: <TextCursorInput size={12} />,
  checkbox: <CheckSquare size={12} />,
  radio: <CircleDot size={12} />,
  combobox: <ChevronDownSquare size={12} />,
  listbox: <List size={12} />,
  date: <Calendar size={12} />,
  signature: <Signature size={12} />,
  initials: <PenLine size={12} />,
  button: <MousePointerClick size={12} />,
  image: <ImageIcon size={12} />,
  barcode: <QrCode size={12} />,
  unknown: <Type size={12} />,
}

export const FIELD_DND_TYPE = 'application/x-folio-field'
