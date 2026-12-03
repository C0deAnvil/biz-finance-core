// Mirror services/production_units.py for receipt previews; the server verifies again.
export function weightPerUnit(unit) {
  const [first, second] = String(unit || '').toLowerCase().replace(/\s+/g, '').replaceAll('＝', '=').split('=')
  const mass = value => {
    const match = String(value || '').match(/^(\d+(?:\.\d+)?)?(kg|公斤|千克|t|吨|g|克)$/)
    if (!match) return null
    const weight = Number(match[1] || 1) * ({kg:1,公斤:1,千克:1,t:1000,吨:1000,g:.001,克:.001})[match[2]]
    return weight > 0 ? weight : null
  }
  return mass(first) || (/^1(瓶|袋|桶|包|箱|件|个)$/.test(first) ? mass(second) : null)
}
