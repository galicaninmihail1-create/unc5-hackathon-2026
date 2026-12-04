import { isRitual, newId, storyTask, updateSprint, type AgentBrief, type Fields, type MentorDraft, type Page, type Project } from './model'

export const guidance: Record<Page, { goal: string; question: string; action?: string }> = {
  overview: { goal: 'Определите, кто участвует в проекте и какой результат ждёт команда.', question: 'Что стоит уточнить в проекте?' },
  idea: { goal: 'Вспомните конкретную ситуацию. Это поможет сформулировать проблему, которую можно проверить.', question: 'Какую проблему вы хотите решить?', action: 'Разобрать идею проекта' },
  plan: { goal: 'Проверьте своё предположение до разработки. Решите, с кем поговорить и что будет признаком проблемы.', question: 'Что нужно узнать у пользователей?', action: 'Подготовить план исследования' },
  research: { goal: 'Вопросы подготовят интервью. Чтобы разобрать результаты, начните сообщение со слова «Наблюдения:» и добавьте свои записи.', question: 'Что вы узнали о пользователях?', action: 'Разобрать исследование' },
  goals: { goal: 'Договоритесь, как команда узнает, что достигла цели, и когда её пересмотрит.', question: 'Как вы поймёте, что продукт помог?', action: 'Разобрать цель по SMARTER' },
  canvas: { goal: 'Свяжите проблему, людей и решение. Проверьте, где не хватает исходных данных.', question: 'Какие данные уже можно перенести в Canvas?', action: 'Подготовить черновик Canvas' },
  stories: { goal: 'Начните с одного действия, которое пользователь может выполнить, и результата, который он получит.', question: 'Что пользователь делает первым?', action: 'Предложить пользовательскую историю' },
  backlog: { goal: 'Выберите задачу, которая помогает проверить самый важный сценарий.', question: 'Какая задача приблизит вас к проверке идеи?', action: 'Подготовить задачу из карты' },
  sprints: { goal: 'Выберите задачи под один проверяемый результат. Для инструкции агенту сначала выберите задачу в плане спринта.', question: 'Что команда покажет после спринта?', action: 'Разобрать план спринта' },
  daily: { goal: 'Свяжите препятствие с ближайшим действием команды.', question: 'Что сегодня мешает закончить работу?', action: 'Разобрать сохранённый Daily' },
  demo: { goal: 'Покажите один пользовательский сценарий и подтвердите результат своими проверками.', question: 'Что уже можно показать на Demo?', action: 'Подготовить план показа' },
  retro: { goal: 'Выберите одно изменение процесса, которое команда сможет проверить в следующем спринте.', question: 'Что стоит изменить в работе команды?', action: 'Разобрать сохранённый Retro' },
  progress: { goal: 'Сверьте выполнение задач с целью спринта и заметками о препятствиях.', question: 'Что замедляет работу команды?', action: 'Посмотреть рекомендации по прогрессу' },
}

export function applyMentorDraft(project: Project, page: Page, draft: MentorDraft, fields: Fields): Project | null {
  const target = draft.target
  if (draft.kind === 'profile') {
    return {
      ...project, name: fields.name || project.name,
      description: fields.description ?? project.description,
      members: fields.memberName
        ? [...project.members, { id: newId(), name: fields.memberName, role: fields.memberRole ?? '' }]
        : project.members,
    }
  }
  if (draft.kind === 'story') {
    const activity = project.activities.find(item => item.id === target?.activityId)
    return activity ? {
      ...project, stories: [...project.stories, { id: newId(), activityId: activity.id, priority: 'Высокий', text: fields.text }],
    } : null
  }
  if (draft.kind === 'backlog') {
    const story = project.stories.find(item => item.id === target?.storyId)
    if (target?.storyId && !story) return null
    return { ...project, tasks: [...project.tasks, {
      ...storyTask(project, story), title: fields.title, description: fields.description, criteria: fields.criteria,
    }] }
  }
  if (draft.kind === 'agent') {
    const taskId = target?.taskId
    const sprint = project.sprints.find(item => item.id === target?.sprintId)
    if (!sprint || !taskId || !sprint.taskIds.includes(taskId)) return null
    const brief: AgentBrief = { taskId, inputs: fields.inputs, limits: fields.limits, output: fields.output, checks: fields.checks, prompt: fields.prompt }
    return updateSprint(project, sprint.id, item => ({ ...item, briefs: [...item.briefs.filter(existing => existing.taskId !== taskId), brief] }))
  }
  if (isRitual(page)) {
    const sprint = project.sprints.find(item => item.id === target?.sprintId)
    if (!sprint) return null
    if (page !== 'daily') return updateSprint(project, sprint.id, item => ({ ...item, [page]: { ...item[page], ...fields } }))
    const date = target?.date
    if (!date) return null
    return updateSprint(project, sprint.id, item => ({
      ...item, daily: [...item.daily.filter(record => record.date !== date),
        { date, fields: { ...item.daily.find(record => record.date === date)?.fields, ...fields } }],
    }))
  }
  if (page === 'idea' || page === 'plan' || page === 'research' || page === 'goals' || page === 'canvas') {
    return { ...project, documents: { ...project.documents, [page]: { ...project.documents[page], ...fields } } }
  }
  return null
}
