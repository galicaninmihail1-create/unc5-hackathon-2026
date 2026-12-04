import { getSprint, sections, type Page, type Project } from './model'

export const navigation: { name: string; links: { page: Page; title: string }[] }[] = [
  { name: 'Основа проекта', links: [{ page: 'overview', title: 'Описание и команда' }] },
  { name: 'Исследование и формулировка', links: [
    { page: 'idea', title: sections.idea.title },
    { page: 'plan', title: sections.plan.title },
    { page: 'research', title: sections.research.title },
    { page: 'goals', title: sections.goals.title },
  ] },
  { name: 'Структура продукта', links: [
    { page: 'canvas', title: sections.canvas.title },
    { page: 'stories', title: 'User Story Map' },
  ] },
  { name: 'Планирование', links: [
    { page: 'backlog', title: 'Бэклог' },
    { page: 'sprints', title: 'Спринты и инструкции агентам' },
  ] },
  { name: 'Ритуалы и рефлексия', links: [
    { page: 'daily', title: sections.daily.title },
    { page: 'demo', title: sections.demo.title },
    { page: 'retro', title: sections.retro.title },
  ] },
  { name: 'Прогресс', links: [{ page: 'progress', title: 'Задачи, спринт и препятствия' }] },
]

export const pages = navigation.flatMap(group => group.links)
export const pageTitle = (page: Page) => pages.find(item => item.page === page)?.title ?? page
export const projectListUrl = '#/projects'
export const mentorUrl = '#/workspace/mentor'
export const materialsUrl = '#/workspace/project'
export const pageUrl = (page: Page) => materialsUrl + '/' + page

export const stages: Page[] = [
  'idea', 'plan', 'research', 'goals', 'canvas', 'stories', 'backlog', 'sprints', 'daily', 'demo', 'retro',
]

export function projectMentor(project: Project) {
  // У старых проектов история наставника отсутствует. Учебный проект открывается с первого шага показа.
  return project.mentor ?? {
    stage: project.example ? 'idea' : stages.find(stage => !pageComplete(project, stage)) ?? 'retro',
    turns: [],
  }
}

export function projectProgress(project: Project) {
  return Math.round(100 * stages.filter(page => pageComplete(project, page)).length / stages.length)
}

export function pageComplete(project: Project, page: Page) {
  switch (page) {
    case 'idea': return Boolean(project.documents.idea.chosen)
    case 'plan': return Boolean(project.documents.plan.plan)
    case 'research': return Boolean(project.documents.research.findings && project.documents.research.conclusions)
    case 'goals': return Boolean(project.documents.goals.agreed)
    case 'canvas': return Object.keys(sections.canvas.fields).every(key => project.documents.canvas[key])
    case 'stories': return project.stories.length > 0
    case 'backlog': return project.tasks.length > 0
    case 'sprints': return Boolean(getSprint(project)?.taskIds.length)
    case 'daily': return Boolean(getSprint(project)?.daily.some(record => Object.values(record.fields).some(Boolean)))
    case 'demo': return Object.values(getSprint(project)?.demo ?? {}).some(Boolean)
    case 'retro': return Boolean(getSprint(project)?.retro.actions)
    default: return false
  }
}
