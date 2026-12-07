import assert from 'node:assert/strict'
import test from 'node:test'
import {
  BIGAS_PUBLIC_REPO_URL,
  buildXIntentUrl,
  buildXShareTweetText,
  findGithubPrUrl,
  isShareablePrMessage,
  shareIntentLinkUrl,
  shareTaskTitle,
} from './chatShareX.js'

function assistant(overrides = {}) {
  return {
    role: 'assistant',
    content: 'Opened https://github.com/mckort/bigas/pull/42',
    metadata: {},
    ...overrides,
  }
}

test('isShareablePrMessage is true for settled assistant with PR in content', () => {
  assert.equal(isShareablePrMessage(assistant()), true)
})

test('isShareablePrMessage uses metadata.pr_url', () => {
  assert.equal(
    isShareablePrMessage(
      assistant({
        content: 'Done.',
        metadata: { pr_url: 'https://github.com/mckort/bigas/pull/7' },
      }),
    ),
    true,
  )
})

test('isShareablePrMessage rejects user, in-progress, pipeline, email, handoff, pending proposal', () => {
  assert.equal(isShareablePrMessage({ ...assistant(), role: 'user' }), false)
  assert.equal(
    isShareablePrMessage(assistant({ metadata: { status: 'in_progress' } })),
    false,
  )
  assert.equal(isShareablePrMessage(assistant({ metadata: { status: 'failed' } })), false)
  assert.equal(isShareablePrMessage(assistant({ metadata: { status: 'error' } })), false)
  assert.equal(isShareablePrMessage(assistant({ metadata: { status: 'rejected' } })), false)
  assert.equal(isShareablePrMessage(assistant({ metadata: { status: 'cancelled' } })), false)
  assert.equal(isShareablePrMessage(assistant({ metadata: { status: 'canceled' } })), false)
  assert.equal(isShareablePrMessage(assistant({ status: 'failed', metadata: {} })), false)
  assert.equal(isShareablePrMessage(assistant({ metadata: { pipeline: true } })), false)
  assert.equal(
    isShareablePrMessage(assistant({ metadata: { source: 'email' } })),
    false,
  )
  assert.equal(
    isShareablePrMessage(assistant({ metadata: { type: 'handoff' } })),
    false,
  )
  assert.equal(
    isShareablePrMessage(
      assistant({
        metadata: { type: 'action_proposal', status: 'pending' },
      }),
    ),
    false,
  )
  assert.equal(
    isShareablePrMessage(assistant({ metadata: { type: 'action_proposal' } })),
    false,
  )
  assert.equal(
    isShareablePrMessage(
      assistant({
        metadata: { type: 'action_proposal', status: 'rejected' },
      }),
    ),
    false,
  )
  assert.equal(
    isShareablePrMessage(
      assistant({
        metadata: { type: 'action_proposal', status: 'approved' },
      }),
    ),
    true,
  )
  assert.equal(isShareablePrMessage(assistant({ content: 'No PR here.' })), false)
})

test('shareIntentLinkUrl uses public bigas PR only', () => {
  assert.equal(
    shareIntentLinkUrl('https://github.com/mckort/bigas/pull/123'),
    'https://github.com/mckort/bigas/pull/123',
  )
  assert.equal(
    shareIntentLinkUrl('https://www.github.com/mckort/bigas/pull/123'),
    'https://www.github.com/mckort/bigas/pull/123',
  )
  assert.equal(
    shareIntentLinkUrl('https://github.com/customer/private/pull/4'),
    BIGAS_PUBLIC_REPO_URL,
  )
  assert.equal(
    shareIntentLinkUrl('https://www.github.com/customer/private/pull/4'),
    BIGAS_PUBLIC_REPO_URL,
  )
  assert.equal(shareIntentLinkUrl(null), BIGAS_PUBLIC_REPO_URL)
})

test('buildXIntentUrl encodes text and url with @bigasmyaiteam', () => {
  const url = buildXIntentUrl(
    assistant({
      content: 'Shipped **BIG-273**: fancy "quotes" & more\nhttps://github.com/mckort/bigas/pull/99',
    }),
  )
  assert.ok(url.startsWith('https://x.com/intent/tweet?'))
  const parsed = new URL(url)
  assert.ok(parsed.searchParams.get('text').includes('@bigasmyaiteam'))
  assert.ok(parsed.searchParams.get('text').includes('BIG-273'))
  assert.equal(
    parsed.searchParams.get('url'),
    'https://github.com/mckort/bigas/pull/99',
  )
})

test('shareTaskTitle strips markdown and truncates', () => {
  assert.equal(shareTaskTitle('**Hello** world'), 'Hello world')
  assert.equal(shareTaskTitle('fix_user_auth'), 'fix_user_auth')
  assert.equal(shareTaskTitle('_italic_ and __bold__'), 'italic and bold')
  assert.equal(shareTaskTitle('- Some task'), 'Some task')
  assert.equal(shareTaskTitle('1. Numbered task'), 'Numbered task')
  const long = 'a'.repeat(100)
  assert.equal(shareTaskTitle(long).length, 90)
})

test('shareTaskTitle skips URL lines and strips private PR links', () => {
  assert.equal(
    shareTaskTitle(
      'https://github.com/customer-org/private-repo/pull/12\nShip the auth fix',
    ),
    'Ship the auth fix',
  )
  assert.equal(
    shareTaskTitle('Opened https://github.com/customer-org/private-repo/pull/12'),
    'Opened',
  )
  assert.equal(shareTaskTitle('https://example.com/only'), 'my latest update')
  const text = buildXShareTweetText({
    content: 'Opened https://github.com/customer-org/private-repo/pull/12',
  })
  assert.equal(text.includes('customer-org'), false)
  assert.equal(text.includes('private-repo'), false)
  assert.equal(text.includes('pull/12'), false)
})

test('findGithubPrUrl normalizes trailing slash', () => {
  assert.equal(
    findGithubPrUrl(
      assistant({
        metadata: { pr_url: 'https://github.com/mckort/bigas/pull/1/' },
      }),
    ),
    'https://github.com/mckort/bigas/pull/1',
  )
})

test('buildXShareTweetText follows template', () => {
  const text = buildXShareTweetText(assistant({ content: 'My task' }))
  assert.equal(
    text,
    'Just shipped with my virtual AI team on @bigasmyaiteam: "My task"! 🚀',
  )
})