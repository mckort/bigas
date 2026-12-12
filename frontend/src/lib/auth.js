import { initializeApp } from 'firebase/app'
import {
  getAuth,
  signInWithEmailAndPassword,
  signInWithPopup,
  GoogleAuthProvider,
  onAuthStateChanged,
} from 'firebase/auth'
import { setToken, setCsrfToken } from './api'
import { clearCockpitCache } from './cockpitCache'
import { configureProductAnalytics } from './productAnalytics'
import { setFeatures, setModules } from './features'

let auth = null
let authMode = 'dev'

async function refreshLocalSession() {
  const res = await fetch('/api/auth/session', { credentials: 'include' })
  if (!res.ok) return null
  const data = await res.json()
  if (data.csrf_token) setCsrfToken(data.csrf_token)
  return data.email ? { email: data.email } : null
}

export async function initAuth() {
  const res = await fetch('/api/auth/config')
  const config = await res.json()
  authMode = config.auth_mode || 'dev'
  setFeatures(config.features)
  setModules(config.modules)

  if (authMode === 'firebase' && config.firebase?.apiKey) {
    const app = initializeApp(config.firebase)
    auth = getAuth(app)
  }
  if (authMode === 'local') {
    const session = await refreshLocalSession()
    if (session && !localStorage.getItem('bigas_chat_token')) {
      // Cookie session without bearer in storage — api calls use the cookie.
      setToken('')
    }
  }
  const measurementId =
    config.analytics?.measurementId || config.analytics?.measurement_id || ''
  configureProductAnalytics({ measurementId })
  return { authMode, auth, config }
}

export function subscribeAuth(callback) {
  if (authMode === 'local') {
    let cancelled = false
    refreshLocalSession()
      .then((session) => {
        if (cancelled) return
        if (session) {
          callback(session)
          return
        }
        const token = localStorage.getItem('bigas_chat_token')
        callback(token ? { email: 'signed-in' } : null)
      })
      .catch(() => {
        if (!cancelled) callback(null)
      })
    return () => {
      cancelled = true
    }
  }
  if (authMode !== 'firebase' || !auth) {
    const token = localStorage.getItem('bigas_chat_token')
    callback(token ? { email: 'dev@bigas.local' } : null)
    return () => {}
  }
  return onAuthStateChanged(auth, async (user) => {
    if (user) {
      const token = await user.getIdToken()
      setToken(token)
      callback(user)
    } else {
      setToken('')
      callback(null)
    }
  })
}

export async function loginEmail(email, password) {
  if (authMode === 'dev') {
    setToken(password || 'bigas-dev-token')
    return { email: email || 'dev@bigas.local' }
  }
  if (authMode === 'local') {
    const res = await fetch('/api/auth/login', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, password }),
    })
    const data = await res.json().catch(() => ({}))
    if (res.status === 429) {
      throw new Error(data.error || 'Too many login attempts. Try again later.')
    }
    if (!res.ok) {
      throw new Error(data.error || 'Invalid email or password')
    }
    if (data.session_token) setToken(data.session_token)
    if (data.csrf_token) setCsrfToken(data.csrf_token)
    return { email: data.user?.email || email }
  }
  if (!auth) throw new Error('Firebase auth not configured')
  const cred = await signInWithEmailAndPassword(auth, email, password)
  const token = await cred.user.getIdToken()
  setToken(token)
  return cred.user
}

export async function loginGoogle() {
  if (authMode === 'dev') {
    setToken('bigas-dev-token')
    return { email: 'dev@bigas.local' }
  }
  if (authMode === 'local') {
    throw new Error('Google sign-in is not available in local auth mode.')
  }
  if (!auth) throw new Error('Firebase auth not configured')
  const provider = new GoogleAuthProvider()
  const cred = await signInWithPopup(auth, provider)
  const token = await cred.user.getIdToken()
  setToken(token)
  return cred.user
}

export async function logout() {
  clearCockpitCache()
  setCsrfToken('')
  if (authMode === 'local') {
    try {
      await fetch('/api/auth/logout', {
        method: 'POST',
        credentials: 'include',
        headers: {
          'Content-Type': 'application/json',
          ...(localStorage.getItem('bigas_chat_token')
            ? { Authorization: `Bearer ${localStorage.getItem('bigas_chat_token')}` }
            : {}),
        },
      })
    } catch {
      // ignore
    }
  }
  setToken('')
  if (auth) auth.signOut()
}

export function isDevMode() {
  return authMode === 'dev'
}

export function isLocalMode() {
  return authMode === 'local'
}

/** Signed-in Firebase user, when the app user prop is still the login placeholder. */
export function currentAuthIdentity() {
  const current = auth?.currentUser
  if (!current) return null
  return { uid: current.uid || '', email: current.email || '' }
}