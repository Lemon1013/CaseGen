import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { createGuard, apply, ALLOWED_TOOL_NAMES } from '../casegen-review/review-tool-restrict.mjs'

const temporary = fs.mkdtempSync(path.join(os.tmpdir(), 'casegen-review-'))
try {
  const root = path.join(temporary, 'run')
  fs.mkdirSync(root)
  fs.writeFileSync(path.join(root, 'draft.md'), 'test')
  fs.writeFileSync(path.join(temporary, 'private.txt'), 'private')
  const agent = { session: { header: { cwd: root } } }
  const guard = createGuard(agent)
  const check = (name, args) => guard({ name, arguments: args, agent })
  assert.equal(check('read', { file_path: 'draft.md' }), undefined)
  assert.equal(check('read', { file_path: path.join(root, 'draft.md') }), undefined)
  assert.equal(check('glob', { pattern: '**/*.md' }), undefined)
  assert.equal(check('grep', { pattern: 'test', include: '*.md' }), undefined)
  assert.ok(check('read', { file_path: '../private.txt' }))
  assert.ok(check('read', { file_path: path.join(temporary, 'private.txt') }))
  assert.ok(check('read', { file_path: 'missing' }))
  assert.ok(check('glob', { pattern: '../*' }))
  assert.ok(check('glob', { pattern: '{/etc/passwd,*}' }))
  assert.ok(check('grep', { pattern: 'x', include: '/etc/*' }))
  for (const tool of ['shell', 'write', 'edit', 'run_code', 'skill', 'mcp_search', 'agent_spawn']) {
    assert.ok(check(tool, {}))
  }
  assert.ok(guard({ name: 'read', arguments: { file_path: 'draft.md' }, agent: {} }))
  assert.ok(guard({ name: 'read', arguments: { file_path: 'draft.md' } }))
  fs.symlinkSync(path.join(temporary, 'private.txt'), path.join(root, 'escape'))
  assert.ok(check('read', { file_path: 'escape' }))
  assert.ok(check('glob', { pattern: '*' }))
  assert.ok(check('grep', { pattern: 'private' }))

  const callbacks = new Map()
  const cleanups = []
  const effects = []
  const installs = []
  const makeAgent = preset => ({ preset, session: agent.session, ctx: {
    tools: {
      restrict(filter) { installs.push(filter.allow); return () => cleanups.push('restrict') },
      guard(fn) { assert.equal(typeof fn, 'function'); return () => cleanups.push('guard') },
    },
    effect(fn) { return fn() },
  } })
  const reviewer = makeAgent('casegen-review')
  const chat = makeAgent('casegen-testcase')
  apply({
    agents: { list: () => [reviewer, chat] },
    agentPresets: { composedPreset: ctx => ctx === reviewer.ctx ? reviewer.preset : chat.preset },
    on: (event, handler) => callbacks.set(event, handler),
    effect: fn => effects.push(fn()),
  })
  assert.equal(installs.length, 1)
  assert.deepEqual(installs[0], [...ALLOWED_TOOL_NAMES])
  callbacks.get('agent/created')({ agent: reviewer })
  assert.equal(installs.length, 1)
  callbacks.get('agent/disposed')({ agent: reviewer })
  assert.deepEqual(cleanups, ['guard', 'restrict'])
  for (const dispose of effects) dispose()
  console.log('Review guard selftest passed: paths, symlinks, tools, preset isolation, disposal.')
} finally {
  fs.rmSync(temporary, { recursive: true, force: true })
}
