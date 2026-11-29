// Locators only. No prompt, criteria, cards, token or pending payload is stored.
export type AIOperationLocator = { key: string; expectedVersion: number; createdAt: number }
export type AIContinuation = { sessionId: string; resultRef?: string; operation?: AIOperationLocator }
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const prefix = '112233:ai-continuation:v1:'
const departureKey = '112233:ai-continuation-page-left:v1'
const discardedKey = (identity: string) => `112233:ai-discarded-session:v1:${identity}`
export const continuationKey = (identity: string) => `${prefix}${identity}`

function decodeContinuation(raw: string | null): AIContinuation | null {
  try {
    if (!raw || raw.length > 512) return null
    const value = JSON.parse(raw)
    if (!value || typeof value !== 'object' || Array.isArray(value) ||
      Object.keys(value).some(key => !['sessionId', 'resultRef', 'operation'].includes(key)) ||
      typeof value.sessionId !== 'string' || !uuid.test(value.sessionId) ||
      (value.resultRef !== undefined && (typeof value.resultRef !== 'string' || !uuid.test(value.resultRef)))) return null
    if (value.operation !== undefined) {
      const op = value.operation
      if (!op || typeof op !== 'object' || Array.isArray(op) ||
        Object.keys(op).sort().join(',') !== 'createdAt,expectedVersion,key' ||
        typeof op.key !== 'string' || !uuid.test(op.key) ||
        !Number.isSafeInteger(op.expectedVersion) || op.expectedVersion < 0 || op.expectedVersion > 2147483647 ||
        !Number.isSafeInteger(op.createdAt) || op.createdAt > Date.now() || Date.now() - op.createdAt > 86400000) return null
    }
    return value
  } catch { return null }
}

function discardContinuations() {
  const keys = Object.keys(sessionStorage).filter(key => key.startsWith(prefix))
  for (const key of keys) {
    const saved = decodeContinuation(sessionStorage.getItem(key))
    sessionStorage.removeItem(key)
    // Keep only the session ID so the next search can release its server slot.
    if (saved) sessionStorage.setItem(discardedKey(key.slice(prefix.length)), saved.sessionId)
  }
}

let generation = 0
let active = true
const listeners = new Set<() => void>()
export const aiConversationGeneration = () => generation
export function subscribeToAIConversation(listener: () => void) {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

if (typeof window !== 'undefined') {
  try {
    const [timing] = performance.getEntriesByType('navigation') as PerformanceNavigationTiming[]
    const navigation = window.navigation?.activation?.navigationType
    const reloading = timing?.type === 'reload' || navigation === 'reload'
    const returning = timing?.type === 'back_forward' || navigation === 'traverse'
    // An ordinary reload can still reconcile the exact pending operation.
    if (!reloading && (returning || sessionStorage.getItem(departureKey))) {
      discardContinuations()
    }
    sessionStorage.removeItem(departureKey)
  } catch { /* Storage is optional. */ }

  window.addEventListener('pagehide', () => {
    active = false
    try { sessionStorage.setItem(departureKey, '1') } catch { /* Storage is optional. */ }
  })
  window.addEventListener('pageshow', event => {
    if (!event.persisted) return
    try {
      discardContinuations()
      sessionStorage.removeItem(departureKey)
    } catch { /* The in-memory dialog is still reset when storage is unavailable. */ }
    generation += 1
    active = true
    listeners.forEach(listener => listener())
  })
}

export function readAIContinuation(identity: string): AIContinuation | null {
  try { return active ? decodeContinuation(sessionStorage.getItem(continuationKey(identity))) : null } catch { return null }
}

export function readDiscardedAISession(identity: string): string | null {
  try {
    const sessionId = sessionStorage.getItem(discardedKey(identity))
    return active && sessionId && uuid.test(sessionId) ? sessionId : null
  } catch { return null }
}

export function forgetDiscardedAISession(identity: string, sessionId: string, ownerGeneration: number) {
  if (!active || ownerGeneration !== generation) return
  try {
    const key = discardedKey(identity)
    if (sessionStorage.getItem(key) === sessionId) sessionStorage.removeItem(key)
  } catch { /* Storage is optional. */ }
}

export function storeAIContinuation(identity: string, value: AIContinuation | null, ownerGeneration: number) {
  if (!active || ownerGeneration !== generation) return
  try {
    if (value) sessionStorage.setItem(continuationKey(identity), JSON.stringify(value))
    else sessionStorage.removeItem(continuationKey(identity))
  } catch { /* Storage is optional; the server remains authoritative. */ }
}
