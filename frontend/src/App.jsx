import { useState } from 'react'
import Landing from './pages/Landing'
import Dashboard from './pages/Dashboard'
import BatchDetail from './pages/BatchDetail'

export default function App() {
  // `#dashboard` and `#batch/<id>` open a page directly (demos, bookmarks).
  const [view, setView] = useState(() => {
    const hash = window.location.hash
    if (hash.startsWith('#batch/')) return { page: 'batch', batchId: decodeURIComponent(hash.slice(7)) }
    return { page: hash === '#dashboard' ? 'dashboard' : 'landing', batchId: null }
  })

  // Keep the hash in step so a reload stays on the page you are looking at.
  const go = (next, hash) => {
    window.history.replaceState(null, '', hash || window.location.pathname)
    setView(next)
  }
  const goToDashboard = () => go({ page: 'dashboard', batchId: null }, '#dashboard')
  const goToBatch = (id) => go({ page: 'batch', batchId: id }, `#batch/${encodeURIComponent(id)}`)
  const goToLanding = () => go({ page: 'landing', batchId: null })

  if (view.page === 'landing') return <Landing onEnter={goToDashboard} />
  if (view.page === 'batch' && view.batchId) return <BatchDetail batchId={view.batchId} onBack={goToDashboard} />
  return <Dashboard onViewBatch={goToBatch} onHome={goToLanding} />
}
