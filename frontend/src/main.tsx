import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App'
import LangRouter from './components/LangRouter'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <LangRouter>
      <App />
    </LangRouter>
  </StrictMode>,
)
