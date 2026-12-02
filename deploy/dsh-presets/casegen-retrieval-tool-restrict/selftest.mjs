import assert from 'node:assert/strict'
import {
  ALLOWED_TOOL_NAMES,
  DEFAULT_SERVER_NAME,
  apply,
  buildAllowedToolNames,
  createGuard,
} from '../casegen-retrieval/retrieval-tool-restrict.mjs'

const VALID_PROJECT_ID = '01a9c36b-492e-4906-81a6-b54f917a2455'
const SEARCH_TOOL = `mcp__${DEFAULT_SERVER_NAME}__wiki_search`
const READ_TOOL = `mcp__${DEFAULT_SERVER_NAME}__wiki_read_evidence`
const LIST_TOOL = `mcp__${DEFAULT_SERVER_NAME}__wiki_list_projects`

assert.deepEqual([...ALLOWED_TOOL_NAMES].sort(), [READ_TOOL, SEARCH_TOOL])
assert.deepEqual(
  [...buildAllowedToolNames('custom-wiki')].sort(),
  ['mcp__custom-wiki__wiki_read_evidence', 'mcp__custom-wiki__wiki_search'],
)

const agent = { id: 'retrieval-agent-1' }
const guard = createGuard(agent, { maxToolCalls: 3 })
const check = (name, args, caller = agent) => guard({ name, arguments: args, agent: caller })

// Valid search & read calls pass up to the maxToolCalls cap.
assert.equal(
  check(SEARCH_TOOL, {
    projectId: VALID_PROJECT_ID,
    query: '收盘价计算规则与无成交处理',
    coreObjects: ['收盘价'],
    scopeTerms: ['集合竞价'],
    requestedAttribute: '计算规则',
    limit: 10,
  }),
  undefined,
)
assert.equal(
  check(READ_TOOL, {
    projectId: VALID_PROJECT_ID,
    chunkId: 42,
    offset: 0,
    maxChars: 12000,
  }),
  undefined,
)

// Disallowed tools (including wiki_list_projects, fs, shell, other MCPs) are rejected and do not consume budget.
for (const blocked of [
  LIST_TOOL,
  'read',
  'write',
  'edit',
  'glob',
  'grep',
  'shell',
  'run_code',
  'skill',
  'agent_spawn',
  'mcp__other__wiki_search',
]) {
  assert.ok(check(blocked, { projectId: VALID_PROJECT_ID, query: 'test' }), `expected ${blocked} blocked`)
}

// Wrong agent ownership or malformed arguments are rejected.
assert.ok(check(SEARCH_TOOL, { projectId: VALID_PROJECT_ID, query: 'ok' }, { id: 'other' }))
assert.ok(check(SEARCH_TOOL, null))
assert.ok(check(SEARCH_TOOL, []))
assert.ok(check(SEARCH_TOOL, { projectId: 'not-a-uuid', query: 'ok' }))
assert.ok(check(SEARCH_TOOL, { projectId: VALID_PROJECT_ID, query: '   ' }))
assert.ok(check(SEARCH_TOOL, { projectId: VALID_PROJECT_ID, query: 'ok', limit: 25 }))
assert.ok(check(SEARCH_TOOL, { projectId: VALID_PROJECT_ID, query: 'ok', extraField: true }))
assert.ok(check(READ_TOOL, { projectId: VALID_PROJECT_ID, chunkId: 0 }))
assert.ok(check(READ_TOOL, { projectId: VALID_PROJECT_ID, chunkId: '42' }))
assert.ok(check(READ_TOOL, { projectId: VALID_PROJECT_ID, chunkId: 12, maxChars: 500 }))
assert.ok(check(READ_TOOL, { projectId: VALID_PROJECT_ID, chunkId: 12, offset: -1 }))

// Third valid call succeeds; fourth exceeds maxToolCalls=3.
assert.equal(check(SEARCH_TOOL, { projectId: VALID_PROJECT_ID, query: '撤单规则' }), undefined)
assert.match(
  check(SEARCH_TOOL, { projectId: VALID_PROJECT_ID, query: '第四次调用应被拦截' }),
  /上限/,
)

// Preset isolation and lifecycle disposal.
const callbacks = new Map()
const cleanups = []
const effects = []
const installs = []
const makeAgent = (preset) => ({
  preset,
  ctx: {
    tools: {
      restrict(filter) {
        installs.push(filter.allow)
        return () => cleanups.push('restrict')
      },
      guard(fn) {
        assert.equal(typeof fn, 'function')
        return () => cleanups.push('guard')
      },
    },
    effect(fn) {
      return fn()
    },
  },
})

const retriever = makeAgent('casegen-retrieval')
const reviewer = makeAgent('casegen-review')
const chat = makeAgent('casegen-testcase')
const presetMap = new Map([
  [retriever.ctx, retriever.preset],
  [reviewer.ctx, reviewer.preset],
  [chat.ctx, chat.preset],
])

apply(
  {
    agents: { list: () => [retriever, reviewer, chat] },
    agentPresets: { composedPreset: (ctx) => presetMap.get(ctx) },
    on: (event, handler) => callbacks.set(event, handler),
    effect: (fn) => effects.push(fn()),
  },
  { serverName: DEFAULT_SERVER_NAME, maxToolCalls: 12 },
)

assert.equal(installs.length, 1)
// An agent without a trusted CaseGen scope must expose no retrieval tools.
assert.deepEqual([...installs[0]], [])
callbacks.get('agent/created')({ agent: retriever })
assert.equal(installs.length, 1)
callbacks.get('agent/disposed')({ agent: retriever })
assert.deepEqual(cleanups, ['guard', 'restrict'])
for (const dispose of effects) dispose()

console.log('Retrieval guard selftest passed: allowlist, args, call budget, preset isolation, disposal.')
