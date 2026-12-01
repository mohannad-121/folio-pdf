import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App'
import LangRouter from './components/LangRouter'
import AppErrorBoundary, { reloadForNewBuild } from './components/AppErrorBoundary'

// A code chunk failed to load: the site was redeployed while this tab was open. Reload once to
// pick up the new build instead of leaving a broken page.
window.addEventListener('vite:preloadError', (e) => {
  if (reloadForNewBuild()) e.preventDefault()
})

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <LangRouter>
      <AppErrorBoundary>
        <App />
      </AppErrorBoundary>
    </LangRouter>
  </StrictMode>,
)
