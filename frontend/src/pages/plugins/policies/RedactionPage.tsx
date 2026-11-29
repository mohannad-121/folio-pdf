/** Redaction codes: the "Redact with codes" workspace and the code-set manager. */
import { useCallback, useEffect, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { SquareDashedMousePointer, Tags } from 'lucide-react'
import { useEntitlement } from '../../../lib/auth'
import UpgradeCard from '../../../components/UpgradeCard'
import { Segmented } from '../../../components/ui'
import CodeSetsPanel from './CodeSetsPanel'
import RedactWorkspace from './RedactWorkspace'
import { listCodeSets, type CodeSet } from './policiesApi'
import { Notice, PageHeader } from './shared'
import { accStyle, message } from './sharedUtils'

type Tab = 'redact' | 'sets'

const initialTab = (path: string): Tab => (path.endsWith('redaction-code-sets') ? 'sets' : 'redact')

export default function RedactionPage() {
  const location = useLocation()
  const [tab, setTab] = useState<Tab>(() => initialTab(location.pathname))
  const entitlement = useEntitlement(tab === 'sets' ? 'redaction-code-sets' : 'redaction-codes')
  const [sets, setSets] = useState<CodeSet[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [codeSetId, setCodeSetId] = useState('us-foia')

  // A tool card for the other section reuses this page: follow the path when it changes.
  const [path, setPath] = useState(location.pathname)
  if (path !== location.pathname) {
    setPath(location.pathname)
    setTab(initialTab(location.pathname))
  }

  const load = useCallback(
    () =>
      listCodeSets().then(
        (s) => {
          setSets(s)
          setError(null)
        },
        (e: unknown) => {
          setError(message(e))
          setSets((cur) => cur ?? [])
        },
      ),
    [],
  )
  useEffect(() => {
    void load()
  }, [load])
  const reload = load

  return (
    <div className="mx-auto max-w-7xl px-4 py-8" style={accStyle}>
      <PageHeader icon={<SquareDashedMousePointer size={30} aria-hidden="true" />} title="Redaction codes">
        Permanently remove names, numbers and areas, and label every box with the exemption that justifies it: U.S. FOIA, Privacy Act, UK FOIA, GDPR or your own codes. A redaction log records each box with its codes and reason.
      </PageHeader>

      <Segmented<Tab>
        className="mb-6"
        aria-label="Section"
        value={tab}
        onChange={setTab}
        options={[
          { value: 'redact', label: 'Redact with codes', icon: <SquareDashedMousePointer size={15} aria-hidden="true" /> },
          { value: 'sets', label: 'Code sets', icon: <Tags size={15} aria-hidden="true" /> },
        ]}
      />

      {!entitlement.allowed && <UpgradeCard tier={entitlement.requiredPlan} toolName={tab === 'sets' ? 'Custom redaction code sets' : 'Redaction with codes'} className="mb-6" />}
      {error && (
        <Notice tone="error" className="mb-6">
          Could not load code sets: {error}{' '}
          <button type="button" className="font-medium underline" onClick={() => void reload()}>
            Retry
          </button>
        </Notice>
      )}

      {/* The workspace stays mounted so switching tabs keeps the document and hits. */}
      <div hidden={tab !== 'redact'}>
        <RedactWorkspace sets={sets} codeSetId={codeSetId} onCodeSetChange={setCodeSetId} />
      </div>
      {tab === 'sets' && (
        <CodeSetsPanel
          sets={sets}
          reload={reload}
          onUse={(s) => {
            setCodeSetId(s.id)
            setTab('redact')
          }}
        />
      )}
    </div>
  )
}
