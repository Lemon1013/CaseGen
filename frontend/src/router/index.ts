import { createRouter, createWebHistory } from 'vue-router'
import { pageId } from '../navigation'
import MainLayout from '../layouts/MainLayout.vue'
import { useAuthStore } from '../authStore'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/login',
      name: 'login',
      component: () => import('../views/LoginView.vue'),
      meta: { title: '登录' },
    },
    {
      path: '/setup',
      name: 'setup',
      component: () => import('../views/SetupView.vue'),
      meta: { title: '初始化管理员' },
    },
    {
      path: '/register',
      name: 'register',
      component: () => import('../views/RegisterView.vue'),
      meta: { title: '注册' },
    },
    {
      path: '/',
      component: MainLayout,
      meta: { requiresAuth: true },
      children: [
        {
          path: '',
          name: 'workbench',
          redirect: (to) => ({ path: '/tasks', query: to.query }),
        },
        {
          path: 'dashboard',
          name: 'dashboard',
          component: () => import('../views/DashboardView.vue'),
          meta: { title: '数据看板', description: '全站运营与用例生成质量概览', adminOnly: true, skipProjectGate: true },
        },
        {
          path: 'versions',
          name: 'versions',
          component: () => import('../views/VersionsView.vue'),
          meta: {
            title: '版本交付',
            description: '管理版本交付计划、关联子需求与双平台链接，按版本维度追溯全流程与产物',
          },
        },
        {
          path: 'versions/:id',
          name: 'version-detail',
          component: () => import('../views/VersionDetailView.vue'),
          meta: {
            title: '版本详情',
            description: '查看版本需求变更、交付文档在线预览、章节 Diff 对比、未关联变更与下游产物',
          },
        },
        {
          path: 'req-monitor',
          name: 'req-monitor',
          component: () => import('../views/ReqMonitorView.vue'),
          meta: {
            title: '需求监控',
            description: '监控交付压缩包解析、文档章节 Diff、Jira 匹配汇总与自动同步版本流水线',
          },
        },
        {
          path: 'requirements',
          name: 'requirements',
          component: () => import('../views/RequirementsView.vue'),
          meta: {
            title: '需求管理',
            description: '管理项目下的新功能与问题修复需求，绑定版本与双平台链接，追踪全流程进展',
          },
        },
        {
          path: 'requirements/:id',
          name: 'requirement-detail',
          component: () => import('../views/RequirementDetailView.vue'),
          meta: {
            title: '需求详情与编辑',
            description: '编辑需求基本信息、查看 4 类来源属性明细与全流程下游产物',
          },
        },
        {
          path: 'account/security',
          name: 'account-security',
          component: () => import('../views/AccountSecurityView.vue'),
          meta: { title: '账号安全', description: '修改登录密码，保护账号与项目数据安全', skipProjectGate: true },
        },
        {
          path: 'tasks',
          name: 'tasks',
          component: () => import('../views/TaskListView.vue'),
          meta: { title: '场景生成', description: '管理测试场景设计任务，或发起新的需求分析与场景生成' },
        },
        {
          path: 'tasks/new',
          name: 'task-new',
          component: () => import('../views/WorkbenchView.vue'),
          meta: { title: '新建场景设计', description: '填写需求并配置策略，启动测试场景生成流水线' },
        },
        {
          path: 'tasks/:id',
          name: 'task-detail',
          component: () => import('../views/TaskDetailView.vue'),
          meta: { title: '场景生成任务详情', description: '查看测试场景草稿、评审结果与执行时间线' },
        },
        {
          path: 'agent',
          name: 'agent-chat',
          component: () => import('../views/AgentChatView.vue'),
          meta: { title: 'Agent 对话', description: '选择专家技能，与 Agent 多轮对话生成测试用例' },
        },
        {
          path: 'cases',
          name: 'cases',
          component: () => import('../views/CasesView.vue'),
          meta: { title: '场景管理', description: '按需求管理已入库测试场景，编辑当前内容并导出 Markdown' },
        },
        {
          path: 'data-pools',
          name: 'data-pools',
          component: () => import('../views/DataPoolsView.vue'),
          meta: { title: '数据池', description: '导入并预览项目级实体数据与抽象测试数据', adminOnly: true },
        },
        {
          path: 'platform-adapters',
          name: 'platform-adapters',
          redirect: '/platform-management',
          meta: { adminOnly: true },
        },
        {
          path: 'platform-management',
          name: 'platform-management',
          component: () => import('../views/PlatformManagementView.vue'),
          meta: { title: '平台管理', description: '维护平台、示例类型及其格式样例', adminOnly: true },
        },
        {
          path: 'platform-case-generate',
          name: 'platform-case-generate',
          component: () => import('../views/PlatformCaseGeneratorView.vue'),
          meta: { title: '生成平台用例', description: '根据语义用例、示例类型和数据生成平台产物', adminOnly: true },
        },
        {
          path: 'platform-cases',
          name: 'platform-cases',
          component: () => import('../views/PlatformCasesView.vue'),
          meta: { title: '平台用例管理', description: '查看、预览和维护生成产物的管理副本', adminOnly: true },
        },
        {
          path: 'platform-upload',
          name: 'platform-upload',
          component: () => import('../views/PlatformUploadView.vue'),
          meta: { title: '上传至测试平台', description: '查看并下载生成产物，等待后续连接器推送', adminOnly: true },
        },
        {
          path: 'spaces',
          name: 'space-management',
          component: () => import('../views/SpaceManagementView.vue'),
          meta: { title: '项目管理', description: '管理项目与多外部知识库连接配置', adminOnly: true, skipProjectGate: true },
        },
        {
          path: 'agent-configs',
          name: 'agent-configs',
          component: () => import('../views/AgentConfigView.vue'),
          meta: { title: 'Agent 配置', description: '按系统全局与项目/模块维度管理 Agent 底座、Skill 与 Prompt 配置', adminOnly: true, skipProjectGate: true },
        },
        {
          path: 'prompts',
          name: 'prompts',
          component: () => import('../views/PromptsView.vue'),
          meta: { title: '提示词管理', description: '维护生成 / 测试点 / 评审等提示词模板', skipProjectGate: true },
        },
        {
          path: 'models',
          name: 'models',
          component: () => import('../views/ModelsView.vue'),
          meta: { title: '模型配置', description: '配置 OpenAI 兼容模型网关与默认模型', adminOnly: true, skipProjectGate: true },
        },
        {
          path: 'dsh-settings',
          name: 'dsh-settings',
          component: () => import('../views/DshSettingsView.vue'),
          meta: { title: 'DSH 配置', description: '配置本地 DSH 服务连接、鉴权与 Agent 对话参数', adminOnly: true, skipProjectGate: true },
        },
        {
          path: 'page-permissions',
          name: 'page-permissions',
          component: () => import('../views/PagePermissionsView.vue'),
          meta: { title: '页面权限', description: '统一设置普通用户可以访问的页面', adminOnly: true, skipProjectGate: true },
        },
        {
          path: 'users',
          name: 'users',
          component: () => import('../views/UsersView.vue'),
          meta: { title: '用户管理', description: '管理本地账号、角色与登录口令', adminOnly: true, skipProjectGate: true },
        },
      ],
    },
    {
      path: '/:pathMatch(.*)*',
      name: 'not-found',
      redirect: '/',
    },
  ],
})

router.beforeEach(async (to, from) => {
  const auth = useAuthStore()
  await auth.restoreSession()

  if (auth.restoreUnavailable) {
    if (to.name === 'login' || to.name === 'setup') return true
    return { name: 'login', query: to.fullPath === '/' ? undefined : { redirect: to.fullPath } }
  }

  if (auth.setupRequired) {
    if (to.name === 'setup') return true
    return { name: 'setup', query: to.fullPath === '/' ? undefined : { redirect: to.fullPath } }
  }
  if (to.name === 'setup') return { name: 'login' }
  if (from.meta.requiresAuth && to.meta.requiresAuth && to.path !== from.path) {
    await auth.refreshPermissions()
  }
  if (to.meta.requiresAuth && !auth.isAuthenticated) {
    return { name: 'login', query: to.fullPath === '/' ? undefined : { redirect: to.fullPath } }
  }
  if (to.meta.requiresAuth && !auth.isAdmin && to.name !== 'account-security'
      && (to.meta.adminOnly || !auth.canAccessPage(pageId(to.path)))) {
    const { project_id, space_id } = to.query
    return { path: auth.landingPath, query: { project_id, space_id }, replace: true }
  }
  if ((to.name === 'login' || to.name === 'setup' || to.name === 'register') && auth.isAuthenticated) {
    return { path: auth.landingPath }
  }
  return true
})

export default router
