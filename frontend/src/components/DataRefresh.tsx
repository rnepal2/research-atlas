import { useEffect, useState } from 'react'
import { formatDate } from '../lib/format'
import { pinnedSnapshot } from '../lib/researchScope'

type DateState = { key: string; date: string; sample?: string; annual?: string; retained?: number }

export function DataRefresh({ fallback, path }: { fallback: string; path: string }) {
  const focused = ['/', '/explore', '/trending', '/connections', '/people', '/networks', '/about'].includes(path)
  const snapshot = pinnedSnapshot(location.search)
  const key = focused ? snapshot || 'latest' : 'profiles'
  const [observed, setObserved] = useState<DateState>({ key: '', date: '' })
  useEffect(() => {
    if (!focused) return
    const controller = new AbortController()
    const get = (file: string) => fetch(`${import.meta.env.BASE_URL}research/${file}`, {
      cache: 'no-store',
      signal: controller.signal,
    })
    async function load() {
      let response = await get(snapshot ? `snapshots/${snapshot}/manifest.json` : 'research-manifest.json')
      // Match useResearch when an old shared snapshot has expired.
      if (!response.ok && snapshot) response = await get('research-manifest.json')
      if (!response.ok) throw new Error('Date unavailable')
      const manifest = await response.json()
      const actual = path === '/trending' ? manifest.annualObservedAt : manifest.paperSampleObservedAt
      const date = actual || manifest.processedAt
      if (!controller.signal.aborted && Number.isFinite(Date.parse(date)))
        setObserved({ key, date, sample: manifest.paperSampleObservedAt,
          annual: manifest.annualObservedAt, retained: manifest.historicalRetainedWorks })
    }
    void load().catch(() => {
      if (!controller.signal.aborted) setObserved({ key, date: '' })
    })
    return () => controller.abort()
  }, [focused, snapshot, key, path])
  const date = focused ? (observed.key === key ? observed.date : '') : fallback
  const explanation = !focused
    ? 'Topic profile refresh date.'
    : observed.sample && observed.annual
      ? `Recent paper sample observed ${formatDate(observed.sample)}; annual queries observed ${formatDate(observed.annual)}. ${observed.retained ?? 0} historical papers retain their earlier observation dates.`
      : 'Research snapshot build date. Individual records and annual queries retain their own observation dates.'
  return (
    <div className="workspace-dateline" title={explanation}>
      <span>Data Refresh</span>
      {date ? (
        <time dateTime={date}>{formatDate(date)}</time>
      ) : (
        <span>{observed.key === key ? 'Date unavailable' : 'Loading…'}</span>
      )}
    </div>
  )
}
