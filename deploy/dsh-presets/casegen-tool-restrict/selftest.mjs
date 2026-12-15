import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { ALLOWED_TOOL_NAMES, apply, inject, name } from './casegen-tool-restrict-entry.mjs'
import { CHAT_SCOPE_FILE } from './chat-scope.mjs'

assert.equal(name, 'casegen-tool-restrict')
assert.deepEqual(inject, ['tools', 'agents', 'agentPresets'])

const presetByContext = new WeakMap()

function makeAgent(id, presetId, cwd = undefined) {
  const calls = {
    restrict: [],
    guard: [],
    resultListeners: [],
    installedEffects: [],
    disposedEffects: [],
    restrictDisposed: 0,
    guardDisposed: 0,
    resultDisposed: 0,
  }

  const agent = {
    id,
    session: cwd ? { header: { cwd } } : undefined,
    ctx: {
      tools: {
        restrict(filter) {
          calls.restrict.push(filter)
          let active = true
          return () => {
            if (!active) return
            active = false
            calls.restrictDisposed += 1
          }
        },
        guard(fn) {
          calls.guard.push(fn)
          let active = true
          return () => {
            if (!active) return
            active = false
            calls.guardDisposed += 1
          }
        },
      },
      on(event, fn) {
        if (event === 'tools/result') {
          calls.resultListeners.push(fn)
          let active = true
          return () => {
            if (!active) return
            active = false
            calls.resultDisposed += 1
          }
        }
        return () => {}
      },
      effect(fn, label) {
        const cleanup = fn()
        calls.installedEffects.push(label)
        let active = true
        return () => {
          if (!active) return
          active = false
          if (typeof cleanup === 'function') cleanup()
          calls.disposedEffects.push(label)
        }
      },
    },
    calls,
  }

  presetByContext.set(agent.ctx, presetId)
  return agent
}

const listeners = new Map()
const pluginEffects = []
let teamTryCalls = 0
const originalTeamTryMembership = function tryMembership(agent) {
  teamTryCalls += 1
  return agent?.id?.startsWith('casegen') ? { team: agent.id } : { team: 'other' }
}
const existingCasegen = makeAgent('agent-casegen-existing', 'casegen-testcase')
const existingOther = makeAgent('agent-other-existing', 'other-preset')

const ctx = {
  agents: {
    list() {
      return [existingCasegen, existingOther]
    },
  },
  agentPresets: {
    composedPreset(agentCtx) {
      return presetByContext.get(agentCtx)
    },
  },
  get(name) {
    return name === 'agentTeams' ? this.agentTeams : undefined
  },
  agentTeams: {
    tryMembership: originalTeamTryMembership,
  },
  on(event, listener) {
    const entries = listeners.get(event) ?? []
    entries.push(listener)
    listeners.set(event, entries)
    return () => {}
  },
  effect(fn, label) {
    const cleanup = fn()
    pluginEffects.push({ label, cleanup })
    return () => {
      if (typeof cleanup === 'function') cleanup()
    }
  },
}

apply(ctx)

assert.equal('tools' in ctx, false, '插件 apply 不得在全局 ctx 上注册 tools.restrict/guard')
assert.equal(existingCasegen.calls.restrict.length, 1, 'casegen-testcase 的已存在 agent 应安装 restrict')
assert.deepEqual(existingCasegen.calls.restrict[0], { allow: [...ALLOWED_TOOL_NAMES] })
assert.equal(existingCasegen.calls.guard.length, 1, 'casegen-testcase 的已存在 agent 应安装 guard')
assert.equal(existingOther.calls.restrict.length, 0, '其它 preset 的已存在 agent 不得安装 restrict')
assert.equal(existingOther.calls.guard.length, 0, '其它 preset 的已存在 agent 不得安装 guard')
assert.deepEqual(existingOther.calls.installedEffects, [], '其它 preset 不得产生 agent effect')
assert.equal(listeners.get('agent/created')?.length, 1, '应监听 agent/created')
assert.equal(listeners.get('agent/disposed')?.length, 1, '应监听 agent/disposed')
assert.equal(pluginEffects.length, 1, '插件应注册一个自身 effect 用于卸载清理')
assert.equal(pluginEffects[0].label, 'casegen-tool-restrict.plugin')

// agentTeams.tryMembership 包装：casegen agent 不可见 Team membership，其它 agent 保持原行为。
assert.notEqual(ctx.agentTeams.tryMembership, originalTeamTryMembership)
assert.equal(ctx.agentTeams.tryMembership(existingCasegen), undefined)
assert.deepEqual(ctx.agentTeams.tryMembership(existingOther), { team: 'other' })
assert.equal(teamTryCalls, 1, '只有其它 preset 的 tryMembership 会落到原方法')

const guard = existingCasegen.calls.guard[0]
for (const toolName of ['read', 'read_image', 'glob', 'grep', 'todo_write', 'skill']) {
  assert.equal(guard({ name: toolName }), undefined, toolName + ' 应放行')
}
for (const toolName of ['bash', 'write', 'edit', 'terminal_open', 'subagent', 'mcp__snowluma__qq_send_message']) {
  const reason = guard({ name: toolName })
  assert.equal(typeof reason, 'string', toolName + ' 应被拒绝')
  assert.match(reason, /不在 CaseGen 测试用例生产白名单内/)
}
assert.equal(guard(undefined), '工具名无效，已拒绝')
assert.equal(guard({ name: '' }), '工具名无效，已拒绝')

const createdCasegen = makeAgent('agent-casegen-created', 'casegen-testcase')
const createdOther = makeAgent('agent-other-created', 'other-preset')
for (const listener of listeners.get('agent/created')) {
  listener({ agent: createdCasegen })
  listener({ agent: createdOther })
}
assert.equal(createdCasegen.calls.restrict.length, 1, 'agent/created 的 casegen agent 应安装 restrict')
assert.deepEqual(createdCasegen.calls.restrict[0], { allow: [...ALLOWED_TOOL_NAMES] })
assert.equal(createdCasegen.calls.guard.length, 1, 'agent/created 的 casegen agent 应安装 guard')
assert.deepEqual(createdCasegen.calls.installedEffects, ['casegen-tool-restrict.agent'])
assert.equal(createdOther.calls.restrict.length, 0, 'agent/created 的其它 preset agent 不得安装 restrict')
assert.equal(createdOther.calls.guard.length, 0, 'agent/created 的其它 preset agent 不得安装 guard')
assert.deepEqual(createdOther.calls.installedEffects, [])

// 重复 announcement 不应重复安装。
for (const listener of listeners.get('agent/created')) {
  listener({ agent: createdCasegen })
  listener({ agent: createdOther })
}
assert.equal(createdCasegen.calls.restrict.length, 1)
assert.equal(createdCasegen.calls.guard.length, 1)
assert.equal(createdOther.calls.restrict.length, 0)
assert.equal(createdOther.calls.guard.length, 0)

for (const listener of listeners.get('agent/disposed')) {
  listener({ agent: createdCasegen })
  listener({ agent: createdOther })
}
assert.equal(createdCasegen.calls.restrictDisposed, 1, 'casegen agent dispose 应解除 restrict')
assert.equal(createdCasegen.calls.guardDisposed, 1, 'casegen agent dispose 应解除 guard')
assert.deepEqual(createdCasegen.calls.disposedEffects, ['casegen-tool-restrict.agent'])
assert.deepEqual(createdOther.calls.disposedEffects, [])

// 插件卸载应清理仍在的 casegen agent 级注册，且不碰其它 preset。
pluginEffects[0].cleanup()
assert.equal(existingCasegen.calls.restrictDisposed, 1, '插件卸载应解除已有 casegen agent 的 restrict')
assert.equal(existingCasegen.calls.guardDisposed, 1, '插件卸载应解除已有 casegen agent 的 guard')
assert.deepEqual(existingCasegen.calls.disposedEffects, ['casegen-tool-restrict.agent'])
assert.deepEqual(existingOther.calls.disposedEffects, [])
assert.equal(ctx.agentTeams.tryMembership, originalTeamTryMembership, '插件卸载应恢复 agentTeams.tryMembership')

// team service 异常（getter 抛错 / 方法不可写）只能跳过 team 抑制，不能影响插件加载。
function makeMinimalContext(agentTeamsFactory) {
  const agent = makeAgent('agent-casegen-minimal', 'casegen-testcase')
  const localEffects = []
  const localListeners = new Map()
  const localCtx = {
    agents: { list() { return [agent] } },
    agentPresets: { composedPreset(agentCtx) { return presetByContext.get(agentCtx) } },
    get(name) {
      return name === 'agentTeams' ? this.agentTeams : undefined
    },
    on(event, listener) {
      const entries = localListeners.get(event) ?? []
      entries.push(listener)
      localListeners.set(event, entries)
      return () => {}
    },
    effect(fn, label) {
      const cleanup = fn()
      localEffects.push({ label, cleanup })
      return () => { if (typeof cleanup === 'function') cleanup() }
    },
  }
  if (agentTeamsFactory !== undefined) localCtx.agentTeams = agentTeamsFactory()
  return { agent, ctx: localCtx }
}

const getterThrow = makeMinimalContext()
Object.defineProperty(getterThrow.ctx, 'agentTeams', {
  configurable: true,
  get() { throw new Error('agentTeams unavailable') },
})
assert.doesNotThrow(() => apply(getterThrow.ctx), 'agentTeams getter 抛错时 apply 不应失败')
assert.equal(getterThrow.agent.calls.restrict.length, 1, 'team 服务异常时 restrict 仍应安装')
assert.equal(getterThrow.agent.calls.guard.length, 1, 'team 服务异常时 guard 仍应安装')

const frozenTeam = makeMinimalContext(() => Object.freeze({ tryMembership() { return { team: 'x' } } }))
assert.doesNotThrow(() => apply(frozenTeam.ctx), 'agentTeams.tryMembership 不可写时 apply 不应失败')
assert.equal(frozenTeam.agent.calls.restrict.length, 1, 'team 方法不可写时 restrict 仍应安装')
assert.equal(frozenTeam.agent.calls.guard.length, 1, 'team 方法不可写时 guard 仍应安装')

assert.deepEqual([...ALLOWED_TOOL_NAMES].sort(), ['glob', 'grep', 'read', 'read_image', 'skill', 'todo_write'])

// --- 项目外部知识库 MCP 范围守卫测试 ---
const tmpRoot = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'casegen-chat-scope-')))
try {
  const weknoraKbA = '11111111-1111-4111-8111-111111111111'
  const weknoraKbOther = '22222222-2222-4222-8222-222222222222'
  const djangoProjA = '33333333-3333-4333-8333-333333333333'
  const djangoProjOther = '44444444-4444-4444-8444-444444444444'
  const docIdA = '55555555-5555-4555-8555-555555555555'
  const docIdUnscoped = '66666666-6666-4666-8666-666666666666'
  const chunkIdA = '77777777-7777-4777-8777-777777777777'

  const scopePath = path.join(tmpRoot, CHAT_SCOPE_FILE)
  fs.writeFileSync(
    scopePath,
    JSON.stringify({
      version: 1,
      project_id: '1',
      max_tool_calls: 20,
      sources: [
        { provider_type: 'weknora', mcp_server_name: 'weknora', external_project_id: weknoraKbA },
        { provider_type: 'llm_wiki_django', mcp_server_name: 'casegen_wiki', external_project_id: djangoProjA },
      ],
    }),
    'utf8',
  )

  const scopedAgent = makeAgent('agent-scoped', 'casegen-testcase', tmpRoot)
  const scopedListeners = new Map()
  const scopedEffects = []
  const scopedCtx = {
    agents: { list: () => [scopedAgent] },
    agentPresets: { composedPreset: (agentCtx) => presetByContext.get(agentCtx) },
    get: () => undefined,
    on(event, fn) {
      const arr = scopedListeners.get(event) ?? []
      arr.push(fn)
      scopedListeners.set(event, arr)
      return () => {}
    },
    effect(fn, label) {
      const cleanup = fn()
      scopedEffects.push({ label, cleanup })
      return () => { if (typeof cleanup === 'function') cleanup() }
    },
  }
  apply(scopedCtx)

  const expectedTools = [
    ...ALLOWED_TOOL_NAMES,
    'mcp__weknora__search_knowledge',
    'mcp__weknora__read_document',
    'mcp__casegen_wiki__wiki_search',
    'mcp__casegen_wiki__wiki_read_evidence',
  ]
  assert.deepEqual(scopedAgent.calls.restrict[0], { allow: expectedTools })
  assert.equal(scopedAgent.calls.resultListeners.length, 1, '应注册 tools/result 观察器')

  const scopedGuard = scopedAgent.calls.guard[0]
  const scopedObserve = scopedAgent.calls.resultListeners[0]

  // 禁止通过基础 read 工具探测范围文件
  assert.match(
    scopedGuard({ name: 'read', agent: scopedAgent, arguments: { path: scopePath } }),
    /禁止访问系统范围配置文件/,
  )
  assert.equal(
    scopedGuard({ name: 'read', agent: scopedAgent, arguments: { path: path.join(tmpRoot, 'attachments/a.txt') } }),
    undefined,
  )

  // WeKnora 合法搜索放行；空范围、越界、未验证 read_document 被拒
  const validWeknoraExec = {
    name: 'mcp__weknora__search_knowledge',
    agent: scopedAgent,
    arguments: { query: '并发限流规则', knowledge_base_ids: [weknoraKbA], mode: 'hybrid', limit: 8 },
  }
  assert.equal(scopedGuard(validWeknoraExec), undefined, '合法 WeKnora 搜索应放行')
  assert.match(
    scopedGuard({ name: 'mcp__weknora__search_knowledge', agent: scopedAgent, arguments: { query: 'x', knowledge_base_ids: [] } }),
    /knowledge_base_ids/,
  )
  assert.match(
    scopedGuard({ name: 'mcp__weknora__search_knowledge', agent: scopedAgent, arguments: { query: 'x', knowledge_base_ids: [weknoraKbOther] } }),
    /knowledge_base_ids/,
  )
  assert.match(
    scopedGuard({ name: 'mcp__weknora__read_document', agent: scopedAgent, arguments: { knowledge_id: docIdA } }),
    /已返回的当前项目文档/,
  )

  // 越界结果不会被登记
  scopedObserve(validWeknoraExec, {
    isError: false,
    value: {
      structuredContent: {
        results: [{ knowledge_base_id: weknoraKbOther, knowledge_id: docIdUnscoped, chunk_id: chunkIdA }],
      },
    },
  })
  assert.match(
    scopedGuard({ name: 'mcp__weknora__read_document', agent: scopedAgent, arguments: { knowledge_id: docIdUnscoped } }),
    /已返回的当前项目文档/,
  )

  // 合法结果登记后，read_document 与 knowledge_ids 筛选放行
  scopedObserve(validWeknoraExec, {
    isError: false,
    value: {
      structuredContent: {
        results: [{ knowledge_base_id: weknoraKbA, knowledge_id: docIdA, chunk_id: chunkIdA }],
      },
    },
  })
  assert.equal(
    scopedGuard({ name: 'mcp__weknora__read_document', agent: scopedAgent, arguments: { knowledge_id: docIdA, limit: 10 } }),
    undefined,
  )
  assert.equal(
    scopedGuard({
      name: 'mcp__weknora__search_knowledge',
      agent: scopedAgent,
      arguments: { query: '补充', knowledge_base_ids: [weknoraKbA], knowledge_ids: [docIdA] },
    }),
    undefined,
  )

  // Django 合法调用放行；越界 projectId 与未绑定 MCP 服务被拒
  assert.equal(
    scopedGuard({ name: 'mcp__casegen_wiki__wiki_search', agent: scopedAgent, arguments: { projectId: djangoProjA, query: '撮合规则' } }),
    undefined,
  )
  assert.equal(
    scopedGuard({ name: 'mcp__casegen_wiki__wiki_read_evidence', agent: scopedAgent, arguments: { projectId: djangoProjA, chunkId: 42 } }),
    undefined,
  )
  assert.match(
    scopedGuard({ name: 'mcp__casegen_wiki__wiki_search', agent: scopedAgent, arguments: { projectId: djangoProjOther, query: '越界' } }),
    /不在当前项目绑定范围内/,
  )
  assert.match(
    scopedGuard({ name: 'mcp__other_server__search_knowledge', agent: scopedAgent, arguments: { query: 'x', knowledge_base_ids: [weknoraKbA] } }),
    /不在当前项目绑定的知识库白名单内/,
  )

  // 动态解绑：管理员清空 .casegen-chat-scope.json 后，已存活会话立即拒绝搜索与 read_document
  fs.writeFileSync(
    scopePath,
    JSON.stringify({ version: 1, project_id: '1', max_tool_calls: 20, sources: [] }),
    'utf8',
  )
  assert.match(
    scopedGuard({ name: 'mcp__weknora__search_knowledge', agent: scopedAgent, arguments: { query: 'x', knowledge_base_ids: [weknoraKbA] } }),
    /不在当前项目绑定的知识库白名单内/,
  )
  assert.match(
    scopedGuard({ name: 'mcp__weknora__read_document', agent: scopedAgent, arguments: { knowledge_id: docIdA } }),
    /不在当前项目绑定的知识库白名单内/,
  )
  assert.match(
    scopedGuard({ name: 'mcp__casegen_wiki__wiki_search', agent: scopedAgent, arguments: { projectId: djangoProjA, query: 'x' } }),
    /不在当前项目绑定的知识库白名单内/,
  )

  // dispose 时应释放 tools/result 监听
  for (const listener of scopedListeners.get('agent/disposed')) {
    listener({ agent: scopedAgent })
  }
  assert.equal(scopedAgent.calls.resultDisposed, 1, 'agent dispose 应清理 tools/result 观察器')

  // 符号链接与类型冲突必须 fail-closed（仅暴露基础 6 工具）
  const badDir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'casegen-chat-bad-')))
  try {
    fs.writeFileSync(
      path.join(badDir, CHAT_SCOPE_FILE),
      JSON.stringify({
        version: 1,
        sources: [
          { provider_type: 'weknora', mcp_server_name: 'dup', external_project_id: weknoraKbA },
          { provider_type: 'llm_wiki_django', mcp_server_name: 'dup', external_project_id: djangoProjA },
        ],
      }),
      'utf8',
    )
    const badAgent = makeAgent('agent-conflict', 'casegen-testcase', badDir)
    apply({
      agents: { list: () => [badAgent] },
      agentPresets: { composedPreset: (agentCtx) => presetByContext.get(agentCtx) },
      get: () => undefined,
      on: () => () => {},
      effect: (fn) => { fn(); return () => {} },
    })
    assert.deepEqual(badAgent.calls.restrict[0], { allow: [...ALLOWED_TOOL_NAMES] }, '冲突配置应 fail-closed')
  } finally {
    fs.rmSync(badDir, { recursive: true, force: true })
  }
} finally {
  fs.rmSync(tmpRoot, { recursive: true, force: true })
}

console.log('casegen-tool-restrict selftest: ok')
