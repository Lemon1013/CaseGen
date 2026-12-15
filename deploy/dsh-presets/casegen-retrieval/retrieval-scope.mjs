import fs from 'node:fs'
import path from 'node:path'

export const SCOPE_FILE = '.casegen-retrieval-scope.json'
export const LEDGER_FILE = '.casegen-retrieval-ledger.json'
const NAME = /^[A-Za-z0-9_-]{1,32}$/
const ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

// This file is written by CaseGen before session creation, never by the model.
// DSH and CaseGen must share the retrieval workspace filesystem.
export function loadScope(agent) {
  try {
    const cwd = agent.session?.header?.cwd
    if (!path.isAbsolute(cwd) || fs.realpathSync(cwd) !== cwd) return null
    const filename = path.join(cwd, SCOPE_FILE)
    if (!fs.lstatSync(filename).isFile() || fs.statSync(filename).size > 65536) return null
    const scope = JSON.parse(fs.readFileSync(filename, 'utf8'))
    if (scope.version !== 1 || !scope.run_id || !Array.isArray(scope.sources) || !scope.sources.length) return null
    if (!Number.isInteger(scope.max_tool_calls) || scope.max_tool_calls < 1 || scope.max_tool_calls > 24) return null
    if (scope.sources.some(s => !['weknora', 'llm_wiki_django'].includes(s.provider_type)
      || !NAME.test(s.mcp_server_name) || !ID.test(s.external_project_id))) return null
    return { ...scope, cwd }
  } catch {
    return null
  }
}

export function createScopeController(agent, scope) {
  const servers = new Map()
  for (const source of scope.sources) {
    const old = servers.get(source.mcp_server_name)
    if (old && old.provider !== source.provider_type) throw new Error('MCP 服务类型冲突')
    const server = old ?? { provider: source.provider_type, ids: new Set() }
    server.ids.add(source.external_project_id)
    servers.set(source.mcp_server_name, server)
  }
  const allowedTools = []
  for (const [name, server] of servers) {
    const tools = server.provider === 'weknora' ? ['search_knowledge', 'read_document'] : ['wiki_search', 'wiki_read_evidence']
    allowedTools.push(...tools.map(t => `mcp__${name}__${t}`))
  }
  const accepted = new WeakSet()
  const documents = new Map()
  const records = []
  let calls = 0
  let failed = false
  const target = path.join(scope.cwd, LEDGER_FILE)
  // Acknowledgement lets CaseGen reject stale deployments even for no-hit runs.
  try {
    const fd = fs.openSync(target, fs.constants.O_WRONLY | fs.constants.O_CREAT | fs.constants.O_EXCL | fs.constants.O_NOFOLLOW, 0o600)
    try { fs.writeFileSync(fd, JSON.stringify({ version: 1, run_id: scope.run_id, records: [] })) } finally { fs.closeSync(fd) }
  } catch {
    failed = true
  }

  function guard(exec) {
    if (exec.agent !== agent) return '检索工具调用归属不匹配'
    if (!allowedTools.includes(exec.name)) return '工具不在本任务的知识检索白名单内'
    if (failed) return '知识检索证据账本不可用'
    if (calls >= scope.max_tool_calls) return `知识检索工具调用次数已达到上限（${scope.max_tool_calls}）`
    const args = exec.arguments
    if (!args || typeof args !== 'object' || Array.isArray(args)) return '检索参数无效'
    const match = /^mcp__(.+)__(search_knowledge|read_document|wiki_search|wiki_read_evidence)$/.exec(exec.name)
    if (!match) return '知识检索工具无效'
    const [, serverName, tool] = match
    const server = servers.get(serverName)
    if (server.provider === 'weknora') {
      if (tool === 'search_knowledge') {
        // ToolRuntime freezes arguments before guard evaluation. Require explicit
        // IDs rather than mutating them or allowing an empty list to mean all.
        const ids = args.knowledge_base_ids
        if (!Array.isArray(ids) || !ids.length || ids.some(id => typeof id !== 'string' || !server.ids.has(id))) {
          return '搜索必须显式指定本任务绑定的 knowledge_base_ids，禁止空范围或跨库查询'
        }
        if (Object.keys(args).some(k => !['query', 'knowledge_base_ids', 'knowledge_ids', 'mode', 'limit'].includes(k))) return '搜索参数包含未允许字段'
        if (typeof args.query !== 'string' || !args.query.trim() || args.query.length > 2000) return '搜索词无效'
        if (args.mode !== undefined && !['hybrid', 'semantic', 'keyword'].includes(args.mode)) return '检索模式无效'
        if (args.knowledge_ids !== undefined && (!Array.isArray(args.knowledge_ids) || !args.knowledge_ids.length || args.knowledge_ids.length > 100
          || args.knowledge_ids.some(id => !documents.get(serverName + ':' + id) || !ids.includes(documents.get(serverName + ':' + id))))) return '文档筛选超出本任务已验证的文档范围'
        if (args.limit !== undefined && (!Number.isInteger(args.limit) || args.limit < 1 || args.limit > 30)) return '搜索条数必须为 1-30'
      } else {
        if (Object.keys(args).some(k => !['knowledge_id', 'offset', 'limit', 'query'].includes(k))) return '阅读参数包含未允许字段'
        if (!documents.has(serverName + ':' + args.knowledge_id)) return '只允许读取本任务受限搜索已返回的文档'
        if (args.offset !== undefined && (!Number.isInteger(args.offset) || args.offset < 0)) return '文档偏移无效'
        if (args.limit !== undefined && (!Number.isInteger(args.limit) || args.limit < 1 || args.limit > 100)) return '阅读条数必须为 1-100'
        if (args.query !== undefined && (typeof args.query !== 'string' || args.query.length > 2000)) return '文档查询无效'
      }
    } else if (!server.ids.has(args.projectId)) {
      return '知识库 projectId 不在本任务绑定范围内'
    }
    calls += 1
    accepted.add(exec)
    return undefined
  }

  // tools/result provides the canonical MCP value, unlike the SSE text-only
  // projection. Persist only structured, attributed evidence for the backend.
  function observe(exec, result) {
    if (!accepted.has(exec) || result.isError) return
    const match = /^mcp__(.+)__(search_knowledge|read_document)$/.exec(exec.name)
    if (!match) return
    try {
      const [, serverName, tool] = match
      const server = servers.get(serverName)
      const payload = result.value?.structuredContent
      if (!payload || typeof payload !== 'object') throw new Error('missing structured evidence')
      const requestedIds = new Set(exec.arguments.knowledge_base_ids ?? [])
      let rows
      if (tool === 'search_knowledge') {
        if (!Array.isArray(payload.results)) throw new Error('invalid search evidence')
        rows = payload.results.map(row => ({ ...row, kb_id: row.knowledge_base_id }))
        if (rows.some(r => !requestedIds.has(r.kb_id) || !server.ids.has(r.kb_id) || !ID.test(r.knowledge_id) || !ID.test(r.chunk_id))) throw new Error('unscoped search evidence')
      } else {
        const kb = documents.get(serverName + ':' + exec.arguments.knowledge_id)
        if (payload.knowledge_id !== exec.arguments.knowledge_id || payload.knowledge_base_id !== kb || !Array.isArray(payload.chunks)) throw new Error('unscoped document evidence')
        rows = payload.chunks.map(row => ({ ...row, kb_id: kb, knowledge_id: payload.knowledge_id, knowledge_title: payload.knowledge_title }))
        if (rows.some(r => !ID.test(r.chunk_id) || r.knowledge_id !== payload.knowledge_id)) throw new Error('invalid document chunks')
      }
      const evidence = rows.map(r => ({
        knowledge_base_id: r.kb_id, knowledge_id: r.knowledge_id, chunk_id: r.chunk_id,
        title: String(r.knowledge_title ?? ''), content: String(r.content ?? '').slice(0, 24000),
        score: typeof r.score === 'number' && Number.isFinite(r.score) ? r.score : 0,
      }))
      const record = { server_name: serverName, tool, evidence }
      const next = JSON.stringify({ version: 1, run_id: scope.run_id, records: [...records, record] })
      if (Buffer.byteLength(next) > 8 * 1024 * 1024) throw new Error('evidence budget exceeded')
      const temporary = target + '.tmp'
      const fd = fs.openSync(temporary, fs.constants.O_WRONLY | fs.constants.O_CREAT | fs.constants.O_TRUNC | fs.constants.O_NOFOLLOW, 0o600)
      try { fs.writeFileSync(fd, next) } finally { fs.closeSync(fd) }
      fs.renameSync(temporary, target)
      records.push(record)
      for (const row of evidence) documents.set(serverName + ':' + row.knowledge_id, row.knowledge_base_id)
    } catch {
      failed = true
      try {
        const fd = fs.openSync(target, fs.constants.O_WRONLY | fs.constants.O_TRUNC | fs.constants.O_NOFOLLOW)
        try { fs.writeFileSync(fd, JSON.stringify({ version: 1, run_id: scope.run_id, error: 'scope_evidence_rejected', records: [] })) } finally { fs.closeSync(fd) }
      } catch {
        // A missing/unreadable acknowledgement is also rejected by CaseGen.
        try { fs.unlinkSync(target) } catch { /* keep the guard closed */ }
      }
    }
  }
  return { allowedTools, guard, observe }
}
