// Optional areas and enabled modules from GET /api/auth/config (see bigas/features.py).
let features = { marketing: true, objectives: true, outreach: true }
let modules = null

export function setFeatures(next) {
  if (next && typeof next === 'object') features = { ...features, ...next }
}

export function setModules(next) {
  if (Array.isArray(next)) modules = [...next]
  else if (next == null) modules = null
}

export function moduleEnabled(name) {
  if (!modules) return true
  return modules.includes(name)
}

export function featureEnabled(name) {
  return features[name] !== false
}