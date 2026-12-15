// Bundled with the preset so DSH resolves the guard from the installed package.
import fs from 'node:fs'
import path from 'node:path'

export const name = 'casegen-review-tool-restrict'
export const inject = ['tools', 'agents', 'agentPresets']
export const ALLOWED_TOOL_NAMES = new Set(['read', 'glob', 'grep'])

function inside(root, target) {
  const relative = path.relative(root, target)
  return relative === '' || (!relative.startsWith('..' + path.sep) && relative !== '..' && !path.isAbsolute(relative))
}

function safePattern(pattern) {
  return typeof pattern === 'string' && !pattern.includes('..') && !/[\\\0:{}~]/.test(pattern)
    && !path.isAbsolute(pattern)
}

// Recursive search must not traverse a link out of the session, even when the
// explicitly supplied root itself is safe. Uploaded review material is small.
function checkTree(root, directory) {
  for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
    const child = path.join(directory, entry.name)
    if (entry.isSymbolicLink()) {
      if (!inside(root, fs.realpathSync(child))) return false
    } else if (entry.isDirectory() && !checkTree(root, child)) return false
  }
  return true
}

export function createGuard(agent) {
  return (exec) => {
    if (!ALLOWED_TOOL_NAMES.has(exec?.name)) return '工具不在评审只读白名单内'
    if (exec.agent !== agent) return '评审工具调用归属不匹配'
    const args = exec.arguments
    if (!args || typeof args !== 'object' || Array.isArray(args)) return '评审工具参数无效'
    try {
      // First-party DSH filesystem tools resolve paths from this same header.
      const cwd = agent.session?.header?.cwd
      if (typeof cwd !== 'string' || !path.isAbsolute(cwd)) return '评审工作目录不可用'
      const root = fs.realpathSync(cwd)
      const requested = exec.name === 'read' ? args.file_path : (args.path ?? '.')
      if (typeof requested !== 'string' || !requested || requested.includes('\0')) return '评审文件路径无效'
      const lexical = path.resolve(cwd, requested)
      if (!inside(path.resolve(cwd), lexical)) return '评审文件路径超出工作目录'
      const resolved = fs.realpathSync(lexical)
      if (!inside(root, resolved)) return '评审文件路径超出工作目录'
      if (exec.name === 'glob' && !safePattern(args.pattern)) return '评审搜索模式无效'
      if (exec.name === 'grep' && args.include !== undefined && !safePattern(args.include)) return '评审搜索模式无效'
      if (exec.name !== 'read' && fs.statSync(resolved).isDirectory() && !checkTree(root, resolved)) {
        return '评审搜索目录包含越界链接'
      }
    } catch {
      return '评审材料不存在或不可访问'
    }
  }
}

export function apply(ctx) {
  const installed = new Map()
  const install = (agent) => {
    if (installed.has(agent) || ctx.agentPresets.composedPreset(agent.ctx) !== 'casegen-review') return
    const dispose = agent.ctx.effect(() => {
      const restrict = agent.ctx.tools.restrict({ allow: [...ALLOWED_TOOL_NAMES] })
      const guard = agent.ctx.tools.guard(createGuard(agent))
      return () => { guard(); restrict() }
    }, 'casegen-review.readonly')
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
