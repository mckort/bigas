import assert from 'node:assert/strict'
import test from 'node:test'
import { fromDatetimeLocalValue, toDatetimeLocalValue } from './datetimeLocal.js'

test('datetime-local round trip keeps the UTC instant', () => {
  const iso = '2026-03-30T14:00:00.000Z'
  const local = toDatetimeLocalValue(iso)
  const back = fromDatetimeLocalValue(local)
  assert.equal(new Date(back).getTime(), new Date(iso).getTime())
  const sliced = iso.slice(0, 16)
  if (new Date(iso).getTimezoneOffset() !== 0) {
    assert.notEqual(local, sliced)
  }
})

test('blank and invalid schedule values stay empty', () => {
  assert.equal(toDatetimeLocalValue(''), '')
  assert.equal(toDatetimeLocalValue('not-a-date'), '')
  assert.equal(fromDatetimeLocalValue(''), '')
})
