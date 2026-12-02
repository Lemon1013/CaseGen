// Bundled with the preset so DSH resolves the guard from the installed package.
import { createScopeController, loadScope } from './retrieval-scope.mjs'
export const name = 'casegen-retrieval-tool-restrict'
export const inject = ['tools', 'agents', 'agentPresets']

export const DEFAULT_SERVER_NAME = 'casegen_wiki'
export const DEFAULT_MAX_TOOL_CALLS = 24
const PRESET_ID = 'casegen-retrieval'
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const SERVER_NAME_RE = /^[A-Za-z0-9_-]{1,32}$/

export function buildAllowedToolNames(serverName = DEFAULT_SERVER_NAME) {
  const safe = typeof serverName === 'string' && SERVER_NAME_RE.test(serverName.trim())
    ? serverName.trim()
    : DEFAULT_SERVER_NAME
  return new Set([
    `mcp__${safe}__wiki_search`,
    `mcp__${safe}__wiki_read_evidence`,
  ])
}

export const ALLOWED_TOOL_NAMES = buildAllowedToolNames(DEFAULT_SERVER_NAME)

function isIntegerInRange(value, min, max) {
  return Number.isInteger(value) && value >= min && value <= max
}

function validateSearchArgs(args) {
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

function validateReadEvidenceArgs(args) {
  const allowedKeys = new Set(['projectId', 'chunkId', 'offset', 'maxChars'])
  for (const key of Object.keys(args)) {
    if (!allowedKeys.has(key)) return `证据读取参数包含未允许字段: ${key}`
  }
  if (typeof args.projectId !== 'string' || !UUID_RE.test(args.projectId.trim())) {
    return '证据读取参数 projectId 必须是合法 UUID'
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

export function createGuard(agent, options = {}) {
  const allowedTools = buildAllowedToolNames(options.serverName ?? DEFAULT_SERVER_NAME)
  const rawMax = Number(options.maxToolCalls ?? DEFAULT_MAX_TOOL_CALLS)
  const maxToolCalls = Number.isInteger(rawMax) && rawMax > 0 ? rawMax : DEFAULT_MAX_TOOL_CALLS
  let callCount = 0

  return (exec) => {
    if (!allowedTools.has(exec?.name)) return '工具不在知识检索只读白名单内'
    if (exec.agent !== agent) return '知识检索工具调用归属不匹配'
    const args = exec.arguments
    if (!args || typeof args !== 'object' || Array.isArray(args)) {
      return '知识检索工具参数无效'
    }
    if (callCount >= maxToolCalls) {
      return `知识检索工具调用次数已达到上限（${maxToolCalls}）`
    }

    const reason = exec.name.endsWith('__wiki_search')
      ? validateSearchArgs(args)
      : validateReadEvidenceArgs(args)
    if (reason) return reason

    callCount += 1
    return undefined
  }
}

export function apply(ctx, config = {}) {
  const installed = new Map()

  const install = (agent) => {
    if (installed.has(agent) || ctx.agentPresets.composedPreset(agent.ctx) !== PRESET_ID) return
    const dispose = agent.ctx.effect(() => {
      const scope = loadScope(agent)
      let controller = null
      try {
        if (scope) {
          const cap = Number(config?.maxToolCalls ?? DEFAULT_MAX_TOOL_CALLS)
          scope.max_tool_calls = Math.min(scope.max_tool_calls, Number.isInteger(cap) && cap > 0 ? cap : DEFAULT_MAX_TOOL_CALLS)
          controller = createScopeController(agent, scope)
        }
      } catch { /* Invalid trusted configuration must not leave tools unrestricted. */ }
      const restrict = agent.ctx.tools.restrict({ allow: controller?.allowedTools ?? [] })
      const guard = agent.ctx.tools.guard(controller ? (exec) => {
        if (exec.name.endsWith('__wiki_search')) {
          const reason = validateSearchArgs(exec.arguments ?? {})
          if (reason) return reason
        } else if (exec.name.endsWith('__wiki_read_evidence')) {
          const reason = validateReadEvidenceArgs(exec.arguments ?? {})
          if (reason) return reason
        }
        return controller.guard(exec)
      } : () => '检索任务范围缺失或无效，拒绝调用知识库工具')
      const observer = controller ? agent.ctx.on('tools/result', controller.observe) : null
      return () => {
        observer?.()
        guard()
        restrict()
      }
    }, 'casegen-retrieval.readonly')
    installed.set(agent, dispose)
  }

  for (const agent of ctx.agents.list()) install(agent)
  ctx.on('agent/created', ({ agent }) => install(agent))
  ctx.on('agent/disposed', ({ agent }) => {
    installed.get(agent)?.()
    installed.delete(agent)
  })
  ctx.effect(() => () => {
    for (const dispose of installed.values()) dispose()
    installed.clear()
  })
}
