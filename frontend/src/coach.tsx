import { ArrowUp, BrainCircuit, Check, PanelRightClose } from 'lucide-react'
import { useState } from 'react'
import { storyTask } from './backlog'
import { getSprint, isRitual, newId, sections, updateSprint, type AgentBrief, type Fields, type Page, type Project, type SavedAdvice } from './model'
import { pageTitle } from './navigation'
import type { SaveProject } from './project'
import { workspaceService, type CoachReply } from './service'
import { agentLabels, tidy } from './stages'
import { Field } from './ui'

const starters: Record<Page, string> = {
  overview: 'С чего начать работу над проектом?', progress: 'Что сейчас мешает продвижению?',
  idea: 'Разбери проблему и предложи варианты решения.', plan: 'Как проверить гипотезу исследования?',
  research: 'Помоги с вопросами или разбором заметок.', goals: 'Проверь мою цель по SMARTER.',
  canvas: 'Заполни пропуски в Canvas из сохранённых данных.', stories: 'Предложи историю для первого действия.',
  backlog: 'Предложи задачу на основе карты и цели.', sprints: 'Разбери план или подготовь инструкцию для задачи.',
  daily: 'Предложи действия по итогам Daily.', demo: 'Помоги подготовить показ спринта.',
  retro: 'Какое изменение стоит проверить в следующем спринте?',
}

function adviceContext(page: Page, date: string, sprintId: string, taskId: string) {
  if (page === 'daily') return sprintId + ':' + date
  if (isRitual(page)) return sprintId
  if (page === 'sprints') return sprintId + ':' + taskId
  return ''
}

export function Coach({ project, page, date, agentTask, close, save, refresh }: {
  project: Project; page: Page; date: string; agentTask: string; close: () => void; save: SaveProject; refresh: () => void
}) {
  const [question, setQuestion] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const [draft, setDraft] = useState<CoachReply | null>(null)
  const [asked, setAsked] = useState('')
  const [confirm, setConfirm] = useState(false)
  const [editing, setEditing] = useState<SavedAdvice | null>(null)
  const sprint = getSprint(project)
  const context = adviceContext(page, date, sprint?.id ?? '', agentTask)
  const saved = project.advice.filter(item => item.context === context && item.page === page)
  const fieldLabels: Fields = draft?.suggestion?.kind === 'agent' ? agentLabels :
    draft?.suggestion?.kind === 'story' ? { text: 'Пользовательская история' } :
      draft?.suggestion?.kind === 'backlog' ? { title: 'Название задачи', description: 'Описание', criteria: 'Критерии готовности' } :
        page in sections ? sections[page as keyof typeof sections].fields : {}

  async function ask(input: string) {
    if (!input.trim() || pending) return
    setError(''); setPending(true); setAsked(input.trim()); setConfirm(false); setDraft(null); setEditing(null)
    try {
      setDraft(await workspaceService.ask({ project, page, date, question: input.trim(), agentTaskId: agentTask }))
      setQuestion('')
    } catch {
      setError('Тренер временно недоступен. Повторите запрос.')
    } finally { setPending(false) }
  }

  async function saveDraft() {
    if (!draft?.text.trim()) { setError('Введите текст рекомендации.'); return }
    const suggestion = draft.suggestion && { ...draft.suggestion, fields: tidy(draft.suggestion.fields) }
    if (suggestion?.kind === 'story' && !suggestion.fields.text || suggestion?.kind === 'backlog' && !suggestion.fields.title || suggestion?.kind === 'agent' && !suggestion.fields.prompt) {
      setError('Заполните основное поле черновика.'); return
    }
    const entry = { id: editing?.id ?? newId(), page, context, text: draft.text.trim(), question: asked }
    const stored = await save(current => {
      const updated = applySuggestion(current, page, date, agentTask, suggestion)
      const advice = [...updated.advice.filter(item => item.id !== entry.id), entry]
      return { ...updated, advice }
    })
    if (stored) {
      if (suggestion?.kind === 'fields' || suggestion?.kind === 'agent') refresh()
      setDraft(null); setEditing(null); setConfirm(false); setError('')
    }
  }

  return <>
    <header className="coach-head"><h2><BrainCircuit size={17} aria-hidden="true" /> ИИ-тренер</h2>
      <button className="icon-button" aria-label="Свернуть ИИ-тренера" onClick={close}><PanelRightClose size={17} /></button>
    </header>
    <div className="coach-body">
      <div className="coach-context"><span className="channel-dot" />Имитация ИИ <span>·</span> {pageTitle(page)}</div>
      {!draft && !pending && <button className="coach-starter" type="button" onClick={() => void ask(starters[page])}>{starters[page]} <ArrowUp size={15} /></button>}
      {pending && <p role="status">Готовлю учебный ответ…</p>}
      {error && <p className="alert" role="alert">{error}</p>}
      {draft && <section className="coach-draft">
        <h3>{editing ? 'Сохранённая рекомендация' : 'Черновик ответа'}</h3>
        <p className="coach-question">{asked}</p>
        <Field label="Рекомендация" multiline required value={draft.text} onChange={value => {
          setDraft({ ...draft, text: value }); setConfirm(false)
        }} />
        {draft.suggestion && Object.entries(draft.suggestion.fields).map(([key, value]) => <Field key={key}
          label={fieldLabels[key] ?? key} multiline value={value}
          onChange={next => {
            if (draft.suggestion) setDraft({ ...draft, suggestion: { ...draft.suggestion, fields: { ...draft.suggestion.fields, [key]: next } } })
            setConfirm(false)
          }} />)}
        {confirm && <p className="subtle">{draft.suggestion
          ? 'Поля черновика будут применены к сохранённым данным. Несохранённые правки открытой формы могут потеряться.'
          : 'Рекомендация будет сохранена в материалах этого этапа.'}</p>}
        <div className="actions">
          <button className="button primary" type="button" onClick={() => confirm ? void saveDraft() : setConfirm(true)}>
            <Check size={15} />{confirm ? 'Подтвердить и сохранить' : 'Проверить и сохранить'}
          </button>
          <button className="button" type="button" onClick={() => { setDraft(null); setEditing(null); setError(''); setConfirm(false) }}>Закрыть черновик</button>
        </div>
      </section>}
      {saved.length > 0 && <section className="coach-saved"><h3>Сохранённые рекомендации</h3>
        {[...saved].reverse().map(item => <article key={item.id}>
          <p>{item.text}</p>
          <button type="button" className="text-link" disabled={pending || Boolean(draft)} onClick={() => {
            setEditing(item); setAsked(item.question); setDraft({ text: item.text })
          }}>Редактировать</button>
        </article>)}
      </section>}
    </div>
    <form className="coach-form" onSubmit={event => { event.preventDefault(); void ask(question) }}>
      <label className="sr-only" htmlFor="coach-question">Вопрос тренеру</label>
      <textarea id="coach-question" rows={2} placeholder="Задайте вопрос о текущем этапе" maxLength={1000}
        value={question} onChange={event => setQuestion(event.target.value)} />
      <button className="icon-button" disabled={pending || Boolean(draft) || !question.trim()} aria-label="Отправить вопрос"><ArrowUp size={17} /></button>
    </form>
  </>
}

function applySuggestion(project: Project, page: Page, date: string, agentTask: string, suggestion: CoachReply['suggestion']): Project {
  if (!suggestion) return project
  const { fields } = suggestion
  if (suggestion.kind === 'story') {
    const activity = project.activities[0]
    return activity ? { ...project, stories: [...project.stories, {
      id: newId(), activityId: activity.id, priority: 'Высокий', text: fields.text,
    }] } : project
  }
  if (suggestion.kind === 'backlog') {
    const story = project.stories.find(item => !project.tasks.some(task => task.storyId === item.id))
    return { ...project, tasks: [...project.tasks, { ...storyTask(project, story), title: fields.title, description: fields.description, criteria: fields.criteria }] }
  }
  const sprint = getSprint(project)
  if (suggestion.kind === 'agent') {
    if (!sprint?.taskIds.includes(agentTask)) return project
    const brief: AgentBrief = { taskId: agentTask, inputs: fields.inputs, limits: fields.limits, output: fields.output, checks: fields.checks, prompt: fields.prompt }
    return updateSprint(project, sprint.id, item => ({ ...item, briefs: [...item.briefs.filter(existing => existing.taskId !== agentTask), brief] }))
  }
  if (isRitual(page)) {
    if (!sprint) return project
    if (page !== 'daily') return updateSprint(project, sprint.id, item => ({ ...item, [page]: { ...item[page], ...fields } }))
    return updateSprint(project, sprint.id, item => ({
      ...item, daily: [...item.daily.filter(record => record.date !== date),
        { date, fields: { ...item.daily.find(record => record.date === date)?.fields, ...fields } }],
    }))
  }
  if (page === 'idea' || page === 'plan' || page === 'research' || page === 'goals' || page === 'canvas') {
    return { ...project, documents: { ...project.documents, [page]: { ...project.documents[page], ...fields } } }
  }
  return project
}
