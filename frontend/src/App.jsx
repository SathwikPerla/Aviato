import { useState } from 'react'
import Landing from './pages/Landing'
import Dashboard from './pages/Dashboard'
import BatchDetail from './pages/BatchDetail'

export default function App() {
  const [view, setView] = useState({ page: 'landing', batchId: null })

  const goToDashboard = () => setView({ page: 'dashboard', batchId: null })
  const goToBatch = (id) => setView({ page: 'batch', batchId: id })
  const goToLanding = () => setView({ page: 'landing', batchId: null })

  if (view.page === 'landing') return <Landing onEnter={goToDashboard} />
  if (view.page === 'batch' && view.batchId) return <BatchDetail batchId={view.batchId} onBack={goToDashboard} />
  return <Dashboard onViewBatch={goToBatch} onHome={goToLanding} />
}
