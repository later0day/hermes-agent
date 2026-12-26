export interface PresentationText {
  [key: string]: string
  automationAuto: string
  automationManual: string
  automationUnknown: string
  flow: string
  states: string
  attention: string
  history: string
  clarify: string
  waiting: string
  working: string
  validation: string
  completed: string
  other: string
  awaiting: string
  dependency: string
  scheduled: string
  unassigned: string
  queued: string
  reviewQueue: string
  implementing: string
  reviewing: string
  unknownRun: string
  blocked: string
  empty: string
  noAttention: string
  actionsHint: string
  recent: string
}

export const presentationCopy: Record<'en' | 'ja' | 'zh' | 'zh-hant', PresentationText> = {
  en: {
    automationAuto: 'Automatic decomposition · new tasks enter Triage',
    automationManual: 'Manual decomposition · new tasks stay in Triage until started',
    automationUnknown: 'Automation mode unavailable',
    flow: 'Workflow',
    states: 'Original states',
    attention: 'Needs attention',
    history: 'Delivery history',
    clarify: 'Clarify',
    waiting: 'Waiting to run',
    working: 'Working',
    validation: 'Validation',
    completed: 'Completed',
    other: 'Other states',
    awaiting: 'Waiting for dependencies or manual promotion',
    dependency: 'Waiting for dependencies',
    scheduled: 'Waiting for scheduled wake-up',
    unassigned: 'No execution agent assigned',
    queued: 'Waiting for dispatch',
    reviewQueue: 'Waiting for a reviewer',
    implementing: 'Implementing',
    reviewing: 'Reviewing',
    unknownRun: 'Running · type unavailable',
    blocked: 'Blocked',
    empty: 'No tasks here',
    noAttention: 'No tasks need attention',
    actionsHint: 'Use the task status menu for transitions; groups do not change scheduling.',
    recent: 'Recent completions'
  },
  ja: {
    automationAuto: '自動分解・新規タスクは要整理へ',
    automationManual: '手動分解・要整理から手動で開始',
    automationUnknown: '自動化モードを取得できません',
    flow: 'ワークフロー',
    states: '元の状態',
    attention: '要対応',
    history: '納品履歴',
    clarify: '要整理',
    waiting: '実行待ち',
    working: '実行中',
    validation: '検証',
    completed: '完了',
    other: 'その他の状態',
    awaiting: '依存タスクまたは手動処理待ち',
    dependency: '依存タスク待ち',
    scheduled: '予定時刻待ち',
    unassigned: '実行エージェント未割り当て',
    queued: 'ディスパッチ待ち',
    reviewQueue: 'レビュー担当待ち',
    implementing: '実装中',
    reviewing: 'レビュー中',
    unknownRun: '実行中・種類不明',
    blocked: 'ブロック中',
    empty: 'タスクなし',
    noAttention: '対応が必要なタスクはありません',
    actionsHint: '状態変更はタスクのメニューから行います。表示グループは実行順序を変更しません。',
    recent: '最近の完了'
  },
  zh: {
    automationAuto: '自动拆解 · 新需求进入待分类后可自动处理',
    automationManual: '手动拆解 · 新需求进入待分类，需要手动发起处理',
    automationUnknown: '暂时无法读取编排模式',
    flow: '工作流',
    states: '原始状态',
    attention: '需处理',
    history: '交付记录',
    clarify: '待澄清',
    waiting: '待执行',
    working: '执行中',
    validation: '待验收',
    completed: '已完成',
    other: '其他状态',
    awaiting: '等待依赖或手动推进',
    dependency: '等待依赖完成',
    scheduled: '等待计划时间',
    unassigned: '未分配执行 Agent',
    queued: '等待调度',
    reviewQueue: '等待审核领取',
    implementing: '实现中',
    reviewing: '审核中',
    unknownRun: '进行中 · 类型未知',
    blocked: '阻塞',
    empty: '暂无任务',
    noAttention: '当前没有需要处理的任务',
    actionsHint: '通过任务状态菜单进行流转；展示分组不改变调度规则。',
    recent: '近期完成'
  },
  'zh-hant': {
    automationAuto: '自動拆解 · 新需求進入待分類後可自動處理',
    automationManual: '手動拆解 · 新需求進入待分類，需要手動發起處理',
    automationUnknown: '暫時無法讀取編排模式',
    flow: '工作流程',
    states: '原始狀態',
    attention: '需處理',
    history: '交付紀錄',
    clarify: '待釐清',
    waiting: '待執行',
    working: '執行中',
    validation: '待驗收',
    completed: '已完成',
    other: '其他狀態',
    awaiting: '等待相依任務或手動推進',
    dependency: '等待相依任務完成',
    scheduled: '等待計劃時間',
    unassigned: '未指派執行 Agent',
    queued: '等待排程',
    reviewQueue: '等待審核領取',
    implementing: '實作中',
    reviewing: '審核中',
    unknownRun: '進行中 · 類型未知',
    blocked: '阻塞',
    empty: '暫無任務',
    noAttention: '目前沒有需要處理的任務',
    actionsHint: '透過任務狀態選單進行流轉；顯示分組不改變排程規則。',
    recent: '近期完成'
  }
}
