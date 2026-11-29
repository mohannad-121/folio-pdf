/** Reorder the form's calculated fields (/AcroForm /CO), saved through POST /api/scripting/calc-order. */
import { ArrowDown, ArrowUp, ListOrdered } from 'lucide-react'
import { useState } from 'react'
import { Button, Dialog } from '../../../components/ui'
import { useT } from '../../../lib/i18n'

export default function CalcOrderEditor({ open, initial, onClose, onSave }: { open: boolean; initial: string[]; onClose: () => void; onSave: (order: string[]) => Promise<void> }) {
  const t = useT()
  const [order, setOrder] = useState(initial)
  const [busy, setBusy] = useState(false)
  const move = (i: number, d: -1 | 1) => {
    const j = i + d
    if (j < 0 || j >= order.length) return
    const next = order.slice()
    ;[next[i], next[j]] = [next[j], next[i]]
    setOrder(next)
  }
  return (
    <Dialog open={open} onClose={onClose} title={t('scripting.calcOrderEditor.calculationOrder')} description={t('scripting.calcOrderEditor.calculatedFieldsRunTopTo')}>
      {order.length === 0 ? (
        <p className="py-6 text-center text-sm text-muted">{t('scripting.calcOrderEditor.noFieldHasACalculate')}</p>
      ) : (
        <ol className="space-y-1" aria-label={t('scripting.calcOrderEditor.calculatedFieldsInOrder')}>
          {order.map((name, i) => (
            <li key={name} className="flex items-center gap-2 rounded-lg border border-border bg-surface px-2 py-1.5">
              <span className="w-6 text-right text-xs text-muted tabular-nums">{i + 1}</span>
              <code className="min-w-0 flex-1 truncate text-sm text-fg">{name}</code>
              <Button size="xs" variant="ghost" aria-label={t('scripting.calcOrderEditor.moveNameUp', { name })} disabled={i === 0} onClick={() => move(i, -1)}>
                <ArrowUp />
              </Button>
              <Button size="xs" variant="ghost" aria-label={t('scripting.calcOrderEditor.moveNameDown', { name })} disabled={i === order.length - 1} onClick={() => move(i, 1)}>
                <ArrowDown />
              </Button>
            </li>
          ))}
        </ol>
      )}
      <div className="mt-4 flex justify-end gap-2">
        <Button variant="secondary" onClick={onClose}>
          {t('common.cancel')}
        </Button>
        <Button
          leftIcon={<ListOrdered />}
          loading={busy}
          disabled={order.length === 0}
          onClick={async () => {
            setBusy(true)
            try {
              await onSave(order)
            } finally {
              setBusy(false)
            }
          }}
        >
          {t('scripting.calcOrderEditor.saveOrder')}
        </Button>
      </div>
    </Dialog>
  )
}
