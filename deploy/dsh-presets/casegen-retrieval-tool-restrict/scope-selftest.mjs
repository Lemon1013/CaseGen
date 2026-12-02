import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { createScopeController, loadScope, SCOPE_FILE, LEDGER_FILE } from '../casegen-retrieval/retrieval-scope.mjs'
import { apply } from '../casegen-retrieval/retrieval-tool-restrict.mjs'

const kb = '11111111-1111-4111-8111-111111111111'
const otherKb = '22222222-2222-4222-8222-222222222222'
const doc = '33333333-3333-4333-8333-333333333333'
const chunk = '44444444-4444-4444-8444-444444444444'
const root = fs.mkdtempSync(path.join(os.tmpdir(), 'casegen-scope-'))
try {
  function setup(name, id = kb, budget = 24) {
    const cwd = path.join(root, name)
    fs.mkdirSync(cwd)
    const agent = { session: { header: { cwd } } }
    const scope = { version: 1, run_id: name, max_tool_calls: budget, sources: [
      { provider_type: 'weknora', mcp_server_name: 'weknora', external_project_id: id },
    ] }
    fs.writeFileSync(path.join(cwd, SCOPE_FILE), JSON.stringify(scope))
    const loaded = loadScope(agent)
    assert.ok(loaded)
    return { agent, controller: createScopeController(agent, loaded), cwd }
  }
  const first = setup('first')
  const call = (tool, args, agent = first.agent) => ({ name: `mcp__weknora__${tool}`, agent, arguments: Object.freeze(args) })
  for (const ids of [undefined, [], ['交易规则'], [otherKb], [kb, otherKb]]) {
    assert.match(first.controller.guard(call('search_knowledge', { query: '收盘价', knowledge_base_ids: ids })), /绑定|范围/)
  }
  assert.ok(first.controller.guard(call('list_knowledge_bases', {})))
  assert.ok(first.controller.guard(call('ask', { question: '读取其他库' })))
  assert.ok(first.controller.guard(call('read_document', { knowledge_id: doc })))
  assert.ok(first.controller.guard(call('search_knowledge', { query: 'x', knowledge_base_ids: [kb] }, {})))
  const search = call('search_knowledge', { query: '收盘价', knowledge_base_ids: [kb] })
  assert.equal(first.controller.guard(search), undefined)
  const result = { value: { structuredContent: { results: [{ knowledge_base_id: kb, knowledge_id: doc, chunk_id: chunk, content: '规则原文' }] } } }
  // An unapproved result cannot authorize a guessed document.
  first.controller.observe(call('search_knowledge', search.arguments), result)
  assert.ok(first.controller.guard(call('read_document', { knowledge_id: doc })))
  first.controller.observe(search, result)
  const read = call('read_document', { knowledge_id: doc, offset: 0, limit: 2 })
  assert.equal(first.controller.guard(read), undefined)
  first.controller.observe(read, { value: { structuredContent: {
    knowledge_base_id: kb, knowledge_id: doc, chunks: [{ chunk_id: chunk, knowledge_id: doc, content: '已验证正文' }],
  } } })
  const ledger = JSON.parse(fs.readFileSync(path.join(first.cwd, LEDGER_FILE), 'utf8'))
  assert.equal(ledger.run_id, 'first')
  assert.equal(ledger.records.length, 2)
  assert.equal(ledger.records[1].evidence[0].content, '已验证正文')

  const second = setup('second', otherKb)
  assert.ok(second.controller.guard(call('read_document', { knowledge_id: doc }, second.agent)))
  // Search and read share the same 24-call cap; invalid attempts consumed none.
  for (let i = 2; i < 24; i++) assert.equal(first.controller.guard(call('read_document', { knowledge_id: doc })), undefined)
  assert.match(first.controller.guard(call('search_knowledge', { query: '第25次', knowledge_base_ids: [kb] })), /上限（24）/)

  const third = setup('third')
  const thirdSearch = call('search_knowledge', { query: '规则', knowledge_base_ids: [kb] }, third.agent)
  assert.equal(third.controller.guard(thirdSearch), undefined)
  third.controller.observe(thirdSearch, { value: { structuredContent: { results: [
    { knowledge_base_id: otherKb, knowledge_id: doc, chunk_id: chunk, content: '越界结果' },
  ] } } })
  assert.match(third.controller.guard(call('search_knowledge', { query: '再次查询', knowledge_base_ids: [kb] }, third.agent)), /账本不可用/)
  assert.equal(JSON.parse(fs.readFileSync(path.join(third.cwd, LEDGER_FILE))).records.length, 0)

  assert.equal(loadScope({ session: { header: { cwd: root } } }), null)
  const linked = path.join(root, 'linked')
  fs.mkdirSync(linked)
  fs.symlinkSync(path.join(first.cwd, SCOPE_FILE), path.join(linked, SCOPE_FILE))
  assert.equal(loadScope({ session: { header: { cwd: linked } } }), null)

  // Exercise the same scoped tools.guard / tools.result wiring used by DSH.
  const installedCwd = path.join(root, 'installed')
  fs.mkdirSync(installedCwd)
  fs.writeFileSync(path.join(installedCwd, SCOPE_FILE), JSON.stringify({
    version: 1, run_id: 'installed', max_tool_calls: 24,
    sources: [{ provider_type: 'weknora', mcp_server_name: 'weknora', external_project_id: kb }],
  }))
  let installedGuard, resultObserver, exposedTools
  const installedAgent = {
    session: { header: { cwd: installedCwd } },
    ctx: {
      effect: fn => fn(),
      on(event, handler) { assert.equal(event, 'tools/result'); resultObserver = handler; return () => {} },
      tools: {
        restrict(filter) { exposedTools = filter.allow; return () => {} },
        guard(fn) { installedGuard = fn; return () => {} },
      },
    },
  }
  apply({ agents: { list: () => [installedAgent] }, agentPresets: { composedPreset: () => 'casegen-retrieval' },
    on: () => {}, effect: fn => fn() })
  assert.deepEqual(exposedTools, ['mcp__weknora__search_knowledge', 'mcp__weknora__read_document'])
  const installedSearch = call('search_knowledge', { query: '规则', knowledge_base_ids: [kb] }, installedAgent)
  assert.equal(installedGuard(installedSearch), undefined)
  resultObserver(installedSearch, result)
  assert.equal(installedGuard(call('read_document', { knowledge_id: doc }, installedAgent)), undefined)
  assert.equal(JSON.parse(fs.readFileSync(path.join(installedCwd, LEDGER_FILE))).records.length, 1)
  console.log('Scope guard selftest passed: pre-dispatch scope, document ownership, 24-call cap, isolation, canonical ledger, symlinks.')
} finally {
  fs.rmSync(root, { recursive: true, force: true })
}
