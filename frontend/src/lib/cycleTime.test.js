import { cycleTimeLabel, formatHours, hoursBetween } from './cycleTime.js'

describe('formatHours', () => {
  test('formats minutes, hours, and days', () => {
    expect(formatHours(0.5)).toBe('30m')
    expect(formatHours(2.4)).toBe('2.4h')
    expect(formatHours(50)).toBe('2d 2h')
  })
})

describe('cycleTimeLabel', () => {
  test('shows elapsed while in progress', () => {
    const label = cycleTimeLabel(
      { in_progress_at: '2026-11-11T10:00:00.000Z' },
      { nowIso: '2026-11-11T12:00:00.000Z' },
    )
    expect(label).toBe('In progress 2h')
  })

  test('shows PR and merge durations from stamps', () => {
    const label = cycleTimeLabel({
      in_progress_at: '2026-11-11T08:00:00.000Z',
      pr_created_at: '2026-11-11T10:00:00.000Z',
      pr_merged_at: '2026-11-11T14:00:00.000Z',
    })
    expect(label).toBe('PR 2h · done 6h')
  })
})

describe('hoursBetween', () => {
  test('returns null for inverted range', () => {
    expect(hoursBetween('2026-11-11T12:00:00Z', '2026-11-11T10:00:00Z')).toBeNull()
  })
})
