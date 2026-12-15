import fs from 'node:fs'
import path from 'node:path'

export const CHAT_SCOPE_FILE = '.casegen-chat-scope.json'
export const DEFAULT_MAX_CHAT_MCP_CALLS = 200

const SERVER_NAME_RE = /^[A-Za-z0-9_-]{1,32}$/
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const MCP_TOOL_RE = /^mcp__([A-Za-z0-9_-]{1,32})__(search_knowledge|read_document|wiki_search|wiki_read_evidence)$/
const RESERVED_SCOPE_FILES = [
  '.casegen-chat-scope.json',
  '.casegen-retrieval-scope.json',
  '.casegen-retrieval-ledger.json',
]

function isIntegerInRange(value, min, max) {
  return Number.isInteger(value) && value >= min && value <= max
}

export function isReservedScopeFileAccess(exec) {
  const args = exec?.arguments
  if (!args || typeof args !== 'object') return false
  for (const key of ['path', 'file_path', 'filePath', 'pattern', 'target']) {
    const val = args[key]
    if (typeof val !== 'string') continue
    const normalized = val.replace(/\\/g, '/')
    if (RESERVED_SCOPE_FILES.some((name) => normalized === name || normalized.endsWith('/' + name) || normalized.includes(name))) {
      return true
    }
  }
  return false
}

// Written atomically by CaseGen before session creation and before every chat turn.
// DSH and CaseGen must share the project workspace filesystem.
export function loadChatScope(agent) {
  try {
    const cwd = agent?.session?.header?.cwd
    if (typeof cwd !== 'string' || !path.isAbsolute(cwd) || fs.realpathSync(cwd) !== cwd) {
      return null
    }
    const filename = path.join(cwd, CHAT_SCOPE_FILE)
    if (!fs.lstatSync(filename).isFile() || fs.statSync(filename).size > 65536) {
      return null
    }
    const raw = JSON.parse(fs.readFileSync(filename, 'utf8'))
    if (!raw || typeof raw !== 'object' || raw.version !== 1 || !Array.isArray(raw.sources)) {
      return null
    }
    const maxToolCalls = raw.max_tool_calls === undefined
      ? DEFAULT_MAX_CHAT_MCP_CALLS
      : raw.max_tool_calls
    if (!isIntegerInRange(maxToolCalls, 1, 500)) {
      return null
    }

    const servers = new Map()
    for (const source of raw.sources) {
      if (
        !source ||
        typeof source !== 'object' ||
        !['weknora', 'llm_wiki_django'].includes(source.provider_type) ||
        typeof source.mcp_server_name !== 'string' ||
        !SERVER_NAME_RE.test(source.mcp_server_name) ||
        typeof source.external_project_id !== 'string' ||
        !UUID_RE.test(source.external_project_id)
      ) {
        return null
      }
      const existing = servers.get(source.mcp_server_name)
      if (existing && existing.provider !== source.provider_type) {
        return null
      }
      const server = existing ?? { provider: source.provider_type, ids: new Set() }
      server.ids.add(source.external_project_id)
      servers.set(source.mcp_server_name, server)
    }

    const allowedTools = []
    for (const [serverName, server] of servers) {
      const tools = server.provider === 'weknora'
        ? ['search_knowledge', 'read_document']
        : ['wiki_search', 'wiki_read_evidence']
      for (const tool of tools) {
        allowedTools.push(`mcp__${serverName}__${tool}`)
      }
    }

    return {
      cwd,
      maxToolCalls,
      servers,
      allowedTools,
      allowedToolSet: new Set(allowedTools),
    }
  } catch {
    return null
  }
}

function validateDjangoSearchArgs(args, allowedIds) {
  const allowedKeys = new Set([
    'projectId',
    'query',
    'coreObjects',
    'scopeTerms',
    'requestedAttribute',
    'limit',
  ])
  for (const key of Object.keys(args)) {
    if (!allowedKeys.has(key)) return `检索参数包含未允许字段: ${key}`
  }
  if (typeof args.projectId !== 'string' || !UUID_RE.test(args.projectId.trim())) {
    return '检索参数 projectId 必须是合法 UUID'
  }
  if (!allowedIds.has(args.projectId.trim())) {
    return '知识库 projectId 不在当前项目绑定范围内'
  }
  if (typeof args.query !== 'string' || !args.query.trim() || args.query.length > 2000) {
    return '检索参数 query 必须为 1-2000 字符的非空字符串'
  }
  if (args.limit !== undefined && !isIntegerInRange(args.limit, 1, 20)) {
    return '检索参数 limit 必须为 1-20 的整数'
  }
  for (const listKey of ['coreObjects', 'scopeTerms']) {
    if (args[listKey] !== undefined) {
      if (
        !Array.isArray(args[listKey]) ||
        args[listKey].length > 8 ||
        args[listKey].some((item) => typeof item !== 'string' || !item.trim() || item.length > 80)
      ) {
        return `检索参数 ${listKey} 必须为最多 8 项的短语数组`
      }
    }
  }
  if (args.requestedAttribute !== undefined) {
    if (typeof args.requestedAttribute !== 'string' || args.requestedAttribute.length > 80) {
      return '检索参数 requestedAttribute 必须为不超过 80 字符的字符串'
    }
  }
  return undefined
}

function validateDjangoReadArgs(args, allowedIds) {
  const allowedKeys = new Set(['projectId', 'chunkId', 'offset', 'maxChars'])
  for (const key of Object.keys(args)) {
    if (!allowedKeys.has(key)) return `证据读取参数包含未允许字段: ${key}`
  }
  if (typeof args.projectId !== 'string' || !UUID_RE.test(args.projectId.trim())) {
    return '证据读取参数 projectId 必须是合法 UUID'
  }
  if (!allowedIds.has(args.projectId.trim())) {
    return '知识库 projectId 不在当前项目绑定范围内'
  }
  if (!isIntegerInRange(args.chunkId, 1, Number.MAX_SAFE_INTEGER)) {
    return '证据读取参数 chunkId 必须是正整数'
  }
  if (args.offset !== undefined && !isIntegerInRange(args.offset, 0, 100000000)) {
    return '证据读取参数 offset 必须为非负整数'
  }
  if (args.maxChars !== undefined && !isIntegerInRange(args.maxChars, 1000, 24000)) {
    return '证据读取参数 maxChars 必须为 1000-24000 的整数'
  }
  return undefined
}

export function createChatScopeController(agent, options = {}) {
  const initialScope = loadChatScope(agent)
  const allowedMcpTools = initialScope ? [...initialScope.allowedTools] : []
  const configuredCap = Number(options.maxToolCalls ?? DEFAULT_MAX_CHAT_MCP_CALLS)
  const hardCap = isIntegerInRange(configuredCap, 1, 500) ? configuredCap : DEFAULT_MAX_CHAT_MCP_CALLS

  const accepted = new WeakSet()
  const documents = new Map() // `${serverName}:${knowledgeId}` -> knowledgeBaseId
  let calls = 0

  function guardMcp(exec) {
    if (exec?.agent && exec.agent !== agent) {
      return '知识库工具调用归属不匹配'
    }
    const toolName = exec?.name
    const match = typeof toolName === 'string' ? MCP_TOOL_RE.exec(toolName) : null
    if (!match) {
      return `工具 "${String(toolName ?? '')}" 不在 CaseGen 测试用例生产白名单内，已拒绝`
    }

    // Re-read the project scope on every call so unbinding or disabling a source
    // takes effect immediately for already-running chat sessions.
    const liveScope = loadChatScope(agent)
    if (!liveScope || !liveScope.allowedToolSet.has(toolName)) {
      return `工具 "${toolName}" 不在当前项目绑定的知识库白名单内，已拒绝`
    }

    const cap = Math.min(liveScope.maxToolCalls, hardCap)
    if (calls >= cap) {
      return `当前会话知识库查询次数已达到上限（${cap}）`
    }

    const args = exec.arguments
    if (!args || typeof args !== 'object' || Array.isArray(args)) {
      return '知识库工具参数无效'
    }

    const [, serverName, tool] = match
    const server = liveScope.servers.get(serverName)
    if (!server) {
      return `工具 "${toolName}" 不在当前项目绑定的知识库白名单内，已拒绝`
    }

    if (server.provider === 'weknora') {
      if (tool === 'search_knowledge') {
        const ids = args.knowledge_base_ids
        if (!Array.isArray(ids) || !ids.length || ids.some((id) => typeof id !== 'string' || !server.ids.has(id))) {
          return '搜索必须显式指定当前项目绑定的 knowledge_base_ids，禁止空范围或跨库查询'
        }
        if (Object.keys(args).some((k) => !['query', 'knowledge_base_ids', 'knowledge_ids', 'mode', 'limit'].includes(k))) {
          return '搜索参数包含未允许字段'
        }
        if (typeof args.query !== 'string' || !args.query.trim() || args.query.length > 2000) {
          return '搜索词无效'
        }
        if (args.mode !== undefined && !['hybrid', 'semantic', 'keyword'].includes(args.mode)) {
          return '检索模式无效'
        }
        if (
          args.knowledge_ids !== undefined &&
          (
            !Array.isArray(args.knowledge_ids) ||
            !args.knowledge_ids.length ||
            args.knowledge_ids.length > 100 ||
            args.knowledge_ids.some((id) => {
              const kb = documents.get(`${serverName}:${id}`)
              return !kb || !server.ids.has(kb) || !ids.includes(kb)
            })
          )
        ) {
          return '文档筛选超出本会话已验证的文档范围'
        }
        if (args.limit !== undefined && !isIntegerInRange(args.limit, 1, 30)) {
          return '搜索条数必须为 1-30'
        }
      } else if (tool === 'read_document') {
        if (Object.keys(args).some((k) => !['knowledge_id', 'offset', 'limit', 'query'].includes(k))) {
          return '阅读参数包含未允许字段'
        }
        const docKey = `${serverName}:${args.knowledge_id}`
        const kb = documents.get(docKey)
        if (!kb || !server.ids.has(kb)) {
          return '只允许读取本会话受限搜索已返回的当前项目文档'
        }
        if (args.offset !== undefined && !isIntegerInRange(args.offset, 0, 100000000)) {
          return '文档偏移无效'
        }
        if (args.limit !== undefined && !isIntegerInRange(args.limit, 1, 100)) {
          return '阅读条数必须为 1-100'
        }
        if (args.query !== undefined && (typeof args.query !== 'string' || args.query.length > 2000)) {
          return '文档查询无效'
        }
      } else {
        return `工具 "${toolName}" 不在当前项目绑定的知识库白名单内，已拒绝`
      }
    } else if (server.provider === 'llm_wiki_django') {
      const reason = tool === 'wiki_search'
        ? validateDjangoSearchArgs(args, server.ids)
        : tool === 'wiki_read_evidence'
          ? validateDjangoReadArgs(args, server.ids)
          : `工具 "${toolName}" 不在当前项目绑定的知识库白名单内，已拒绝`
      if (reason) return reason
    } else {
      return `工具 "${toolName}" 不在当前项目绑定的知识库白名单内，已拒绝`
    }

    calls += 1
    accepted.add(exec)
    return undefined
  }

  function observe(exec, result) {
    if (!accepted.has(exec) || result?.isError) return
    const match = typeof exec?.name === 'string'
      ? /^mcp__([A-Za-z0-9_-]{1,32})__search_knowledge$/.exec(exec.name)
      : null
    if (!match) return
    try {
      const [, serverName] = match
      const liveScope = loadChatScope(agent)
      const server = liveScope?.servers.get(serverName)
      if (!server || server.provider !== 'weknora') return
      const payload = result?.value?.structuredContent
      if (!payload || typeof payload !== 'object' || !Array.isArray(payload.results)) return
      const requestedIds = new Set(exec.arguments?.knowledge_base_ids ?? [])
      const verified = []
      for (const row of payload.results) {
        if (!row || typeof row !== 'object') return
        const kbId = row.knowledge_base_id
        const docId = row.knowledge_id
        const chunkId = row.chunk_id
        if (
          typeof kbId !== 'string' ||
          !requestedIds.has(kbId) ||
          !server.ids.has(kbId) ||
          typeof docId !== 'string' ||
          !UUID_RE.test(docId) ||
          typeof chunkId !== 'string' ||
          !UUID_RE.test(chunkId)
        ) {
          return
        }
        verified.push([`${serverName}:${docId}`, kbId])
      }
      for (const [docKey, kbId] of verified) {
        documents.set(docKey, kbId)
      }
    } catch {
      // Ignore malformed payloads; unverified documents will not be registered.
    }
  }

  return { allowedMcpTools, guardMcp, observe }
}
