export const productName = 'SprintMind'

export const statuses = ['К выполнению', 'В работе', 'На проверке', 'Выполнено'] as const
export const priorities = ['Высокий', 'Средний', 'Низкий'] as const
export type Status = typeof statuses[number]
export type Priority = typeof priorities[number]

export const sections = {
  idea: {
    title: 'Идея и ИКР', description: 'Опишите проблему и идеальный результат. Сравните способы его достичь.',
    fields: {
      problem: 'Проблема', audience: 'Целевая аудитория', ideal: 'Идеальный конечный результат',
      variants: 'Варианты решения', advantages: 'Преимущества', disadvantages: 'Недостатки', chosen: 'Выбранная идея', value: 'Ценность',
    },
  },
  plan: {
    title: 'План исследования', description: 'Определите, что нужно выяснить перед разработкой.',
    fields: {
      objective: 'Цель исследования', hypotheses: 'Гипотезы', audience: 'Участники исследования',
      methods: 'Методы исследования', plan: 'Порядок действий', criteria: 'Критерии проверки гипотез',
    },
  },
  research: {
    title: 'Исследование', description: 'Подготовьте вопросы и запишите наблюдения. Отделяйте выводы от исходных данных.',
    fields: {
      interview: 'Вопросы для интервью', survey: 'Вопросы для опроса', guidance: 'Рекомендации по проведению',
      findings: 'Результаты интервью и опросов', needs: 'Потребности и проблемы', conclusions: 'Выводы и рекомендации',
    },
  },
  goals: {
    title: 'Цели SMARTER', description: 'Сформулируйте цель, способ её проверки и условия пересмотра.',
    fields: { initial: 'Первоначальная цель', review: 'Оценка по критериям SMARTER', agreed: 'Согласованная цель', revision: 'Оценка результата и корректировка' },
  },
  canvas: {
    title: 'Project Canvas', description: 'Соберите модель проекта из идеи, результатов исследования и целей.',
    fields: {
      problem: 'Проблема', audience: 'Аудитория', solution: 'Решение', value: 'Ценность', goals: 'Цели',
      resources: 'Ресурсы', constraints: 'Ограничения', risks: 'Риски', success: 'Критерии успеха',
    },
  },
  daily: {
    title: 'Daily', description: 'Зафиксируйте, как продвигается команда и где нужна помощь.',
    fields: { done: 'Что сделано', next: 'Что дальше', blockers: 'Препятствия', actions: 'Разбор и следующие действия' },
  },
  demo: {
    title: 'Demo', description: 'Сопоставьте результаты с целью спринта и подготовьте показ.',
    fields: {
      delivered: 'Что реализовано', comparison: 'Сравнение с целью', checks: 'Критерии готовности и результаты проверки',
      pending: 'Что не завершено', script: 'План демонстрации', feedback: 'Обратная связь',
    },
  },
  retro: {
    title: 'Retro', description: 'Запишите, что сработало, разберите причины проблем и выберите изменения на следующий спринт.',
    fields: { wins: 'Что сработало', issues: 'Что мешало', causes: 'Причины', actions: 'Действия на следующий спринт' },
  },
} as const

export type Section = keyof typeof sections
export type Ritual = 'daily' | 'demo' | 'retro'
export type DocumentSection = Exclude<Section, Ritual>
export type Page = Section | 'overview' | 'stories' | 'backlog' | 'sprints' | 'progress'
export type Fields = Record<string, string>
export type Member = { id: string; name: string; role: string }
export type Activity = { id: string; title: string }
export type Story = { id: string; activityId: string; text: string; priority: Priority }
export type Task = {
  id: string; title: string; description: string; criteria: string; priority: Priority; status: Status
  ownerId: string; storyId?: string
}
export type AgentBrief = { taskId: string; inputs: string; limits: string; output: string; checks: string; prompt: string }
export type Daily = { date: string; fields: Fields }
export type Sprint = {
  id: string; title: string; goal: string; start: string; end: string; result: string; sequence: string
  taskIds: string[]; briefs: AgentBrief[]; daily: Daily[]; demo: Fields; retro: Fields
}
export type SavedAdvice = { id: string; page: Page; context: string; text: string; question: string }
export type DraftTarget = { sprintId?: string; date?: string; taskId?: string; activityId?: string; storyId?: string }
export type MentorDraft = {
  kind: 'fields' | 'story' | 'backlog' | 'agent' | 'profile'
  fields: Fields
  target?: DraftTarget
  serverVersion?: number
  serverData?: Record<string, unknown>
}
export type MentorTurn = {
  id: string; page: Page; question: string; text: string
  draft?: MentorDraft; adviceId?: string; replacedBy?: string; revises?: string
}
export type Project = {
  id: string; name: string; description: string; example: boolean; members: Member[]
  documents: Record<DocumentSection, Fields>
  activities: Activity[]; stories: Story[]; tasks: Task[]; sprints: Sprint[]; activeSprintId: string
  advice: SavedAdvice[]
  mentor?: { stage: Page; turns: MentorTurn[] }
}
export type Workspace = { version: 1; projects: Project[]; selectedId: string }

export const isRitual = (page: Page): page is Ritual => page === 'daily' || page === 'demo' || page === 'retro'
export const getSprint = (project: Project) => project.sprints.find(sprint => sprint.id === project.activeSprintId)
export const newId = () => globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(36).slice(2)}`
export const dateKey = (date = new Date()) => [date.getFullYear(), date.getMonth() + 1, date.getDate()]
  .map(part => String(part).padStart(2, '0')).join('-')

export function newProject(name: string, description = ''): Project {
  return {
    id: newId(), name, description, example: false, members: [],
    documents: { idea: {}, plan: {}, research: {}, goals: {}, canvas: {} },
    activities: [], stories: [], tasks: [], sprints: [], activeSprintId: '', advice: [],
    mentor: { stage: 'idea', turns: [] },
  }
}

export function completion(tasks: Task[]) {
  const total = tasks.length
  const done = tasks.filter(task => task.status === 'Выполнено').length
  return { total, done, remaining: total - done, percent: total ? Math.round(done / total * 100) : null }
}

export function updateSprint(project: Project, sprintId: string, update: (sprint: Sprint) => Sprint): Project {
  return { ...project, sprints: project.sprints.map(sprint => sprint.id === sprintId ? update(sprint) : sprint) }
}

export function updateById<T extends { id: string }>(items: T[], item: T): T[] {
  return items.some(existing => existing.id === item.id)
    ? items.map(existing => existing.id === item.id ? item : existing)
    : [...items, item]
}

export function storyTask(project: Project, story?: Story): Task {
  const title = project.activities.find(activity => activity.id === story?.activityId)?.title
  return {
    id: newId(), title: title ?? '', description: story?.text ?? '', priority: story?.priority ?? 'Средний',
    status: 'К выполнению', ownerId: '', criteria: '', storyId: story?.id,
  }
}
