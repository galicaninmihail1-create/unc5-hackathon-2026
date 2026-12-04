import { Activity, Boxes, ClipboardList, Compass, Flag, FlaskConical, Gauge, Lightbulb, ListTodo, Map, MessagesSquare, Presentation, Timer, type LucideIcon } from 'lucide-react'
import { getSprint, sections, type Page, type Project } from './model'

export const navigation: { name: string; links: { page: Page; title: string; icon: LucideIcon }[] }[] = [
  { name: 'Проект', links: [
    { page: 'overview', title: 'Обзор проекта', icon: Compass },
    { page: 'progress', title: 'Прогресс', icon: Gauge },
  ] },
  { name: 'Исследование', links: [
    { page: 'idea', title: sections.idea.title, icon: Lightbulb },
    { page: 'plan', title: sections.plan.title, icon: ClipboardList },
    { page: 'research', title: sections.research.title, icon: FlaskConical },
    { page: 'goals', title: sections.goals.title, icon: Flag },
  ] },
  { name: 'Проектирование', links: [
    { page: 'canvas', title: sections.canvas.title, icon: Boxes },
    { page: 'stories', title: 'User Story Map', icon: Map },
    { page: 'backlog', title: 'Бэклог', icon: ListTodo },
  ] },
  { name: 'Разработка', links: [
    { page: 'sprints', title: 'Спринты и агенты', icon: Timer },
    { page: 'daily', title: sections.daily.title, icon: Activity },
    { page: 'demo', title: sections.demo.title, icon: Presentation },
    { page: 'retro', title: sections.retro.title, icon: MessagesSquare },
  ] },
]

export const pages = navigation.flatMap(group => group.links)
export const pageTitle = (page: Page) => pages.find(item => item.page === page)?.title ?? page
export const pageUrl = (page: Page) => '#/workspace/' + page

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
    case 'demo': return Boolean(Object.values(getSprint(project)?.demo ?? {}).some(Boolean))
    case 'retro': return Boolean(getSprint(project)?.retro.actions)
    default: return false
  }
}
