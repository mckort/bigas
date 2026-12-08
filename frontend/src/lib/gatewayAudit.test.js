import assert from 'node:assert/strict'
import test from 'node:test'
import { decisionBadgeClass, execStatusBadgeClass } from './gatewayAudit.js'

test('gatewayAudit decision badges', () => {
  assert.match(decisionBadgeClass('allowed'), /green/)
  assert.match(decisionBadgeClass('approved'), /green/)
  assert.match(decisionBadgeClass('denied'), /red/)
  assert.match(decisionBadgeClass('held'), /amber/)
})

test('gatewayAudit exec status badges', () => {
  assert.match(execStatusBadgeClass('success'), /green/)
  assert.match(execStatusBadgeClass('failure'), /red/)
  assert.match(execStatusBadgeClass('pending_approval'), /amber/)
})