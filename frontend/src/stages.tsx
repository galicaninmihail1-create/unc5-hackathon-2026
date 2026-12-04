import { ArrowRight, Bot, ChevronRight } from 'lucide-react'
import { useState } from 'react'
import { completion, dateKey, getSprint, newId, sections, updateById, updateSprint, type AgentBrief, type DocumentSection, type Fields, type Project, type Ritual, type Sprint } from './model'
import { pageUrl } from './navigation'
import type { SaveProject } from './project'
import { Add, Context, Empty, Field, FieldsForm, Form, Header, ProgressLine, Select } from './ui'

const previous = {
  idea: [],
  plan: [{ page: 'idea', key: 'chosen', name: 'Выбранная идея' }, { page: 'idea', key: 'audience', name: 'Целевая аудитория' }],
  research: [{ page: 'plan', key: 'hypotheses', name: 'Гипотезы' }, { page: 'plan', key: 'criteria', name: 'Критерии проверки' }],
  goals: [{ page: 'idea', key: 'ideal', name: 'ИКР' }, { page: 'research', key: 'conclusions', name: 'Выводы исследования' }],
  canvas: [{ page: 'idea', key: 'chosen', name: 'Выбранная идея' }, { page: 'research', key: 'needs', name: 'Потребности' }, { page: 'goals', key: 'agreed', name: 'Цель SMARTER' }],
} satisfies Record<DocumentSection, { page: DocumentSection; key: string; name: string }[]>

export const tidy = (fields: Fields) => Object.fromEntries(Object.entries(fields).map(([key, value]) => [key, value.trim()]))

export function DocumentPage({ project, page, save }: { project: Project; page: DocumentSection; save: SaveProject }) {
  const section = sections[page]
  const [values, setValues] = useState(project.documents[page])

  return <>
    <Header title={section.title} description={section.description} />
    {previous[page].length > 0 && <Context>{previous[page].map(item => <p key={item.key}>
      <a href={pageUrl(item.page)}>{item.name}</a> {project.documents[item.page][item.key] || 'Пока нет материала'}
    </p>)}</Context>}
    {page === 'goals' && <p className="method-note">SMARTER: конкретика, измеримость, достижимость, соответствие потребности, срок, оценка и пересмотр.</p>}
    <FieldsForm fields={section.fields} values={values} onChange={setValues} canvas={page === 'canvas'}
      onSubmit={() => void save(current => ({ ...current, documents: { ...current.documents, [page]: tidy(values) } }))} />
  </>
}

export function Sprints({ project, save, agentTask, setAgentTask, openCoach, revision }: {
  project: Project; save: SaveProject; agentTask: string; setAgentTask: (id: string) => void; openCoach: () => void; revision: number
}) {
  const sprint = getSprint(project)
  const [draft, setDraft] = useState<Sprint | null>(null)
  const [error, setError] = useState('')
  const newSprint = () => {
    setError('')
    setDraft({ id: newId(), title: '', goal: '', start: dateKey(), end: dateKey(), result: '', sequence: '',
      taskIds: [], briefs: [], daily: [], demo: {}, retro: {} })
  }
  const taskOptions = project.tasks.filter(task => sprint?.taskIds.includes(task.id))
  const selectedTask = taskOptions.find(task => task.id === agentTask)
  const lastRetro = project.sprints.slice().reverse().find(item => item.id !== sprint?.id && item.retro.actions)
  const edit = (value: Sprint) => { setError(''); setDraft(value) }

  return <>
    <Header title="Спринты и агенты" description="Соберите план из задач бэклога и подготовьте проверяемые инструкции для агентов."
      actions={<Add onClick={newSprint}>Спринт</Add>} />
    <Context>
      <p><a href={pageUrl('goals')}>Цель проекта</a> {project.documents.goals.agreed || 'Пока не согласована'}</p>
      <p><a href={pageUrl('backlog')}>Бэклог</a> {project.tasks.length ? project.tasks.length + ' задач' : 'Пока пуст'}</p>
      {lastRetro && <p><strong>Действие из Retro · {lastRetro.title}</strong> {lastRetro.retro.actions}</p>}
    </Context>
    {project.sprints.length > 0 && <div className="toolbar">
      <Select label="Выбранный спринт" value={sprint?.id ?? ''} options={project.sprints.map(item => ({ value: item.id, label: item.title }))}
        onChange={async id => {
          if (await save(current => ({ ...current, activeSprintId: id }))) { setDraft(null); setAgentTask('') }
        }} />
    </div>}
    {draft && <Form onSubmit={async () => {
      if (!draft.title.trim() || !draft.goal.trim() || !draft.start || !draft.end) {
        setError('Укажите название, цель и даты спринта.'); return
      }
      if (draft.end < draft.start) { setError('Дата окончания должна быть не раньше начала.'); return }
      const saved = await save(current => {
        const original = current.sprints.find(item => item.id === draft.id)
        const taskIds = draft.taskIds.filter(id => current.tasks.some(task => task.id === id))
        const item = {
          ...draft, title: draft.title.trim(), goal: draft.goal.trim(), taskIds,
          briefs: (original?.briefs ?? []).filter(brief => taskIds.includes(brief.taskId)),
          daily: original?.daily ?? [], demo: original?.demo ?? {}, retro: original?.retro ?? {},
        }
        return { ...current, activeSprintId: item.id, sprints: updateById(current.sprints, item) }
      })
      if (saved) {
        setDraft(null)
        if (!draft.taskIds.includes(agentTask)) setAgentTask('')
      }
    }} actions={<button type="button" className="button" onClick={() => setDraft(null)}>Отмена</button>}>
      <h2>{project.sprints.some(item => item.id === draft.id) ? 'Редактирование спринта' : 'Новый спринт'}</h2>
      <Field label="Название спринта" required value={draft.title} onChange={title => setDraft({ ...draft, title })} />
      <Field label="Цель спринта" multiline required value={draft.goal} onChange={goal => setDraft({ ...draft, goal })} />
      <div className="form-grid">
        <Field label="Начало" type="date" required value={draft.start} onChange={start => setDraft({ ...draft, start })} />
        <Field label="Окончание" type="date" required min={draft.start} value={draft.end} onChange={end => setDraft({ ...draft, end })} />
        <Field label="Ожидаемый результат" multiline value={draft.result} onChange={result => setDraft({ ...draft, result })} />
        <Field label="Порядок выполнения задач" multiline value={draft.sequence} onChange={sequence => setDraft({ ...draft, sequence })} />
      </div>
      <fieldset className="check-list"><legend>Задачи спринта</legend>
        {project.tasks.length ? project.tasks.map(task => <label key={task.id}>
          <input type="checkbox" checked={draft.taskIds.includes(task.id)} onChange={event => {
            const ids = event.target.checked ? [...draft.taskIds, task.id] : draft.taskIds.filter(id => id !== task.id)
            setDraft({ ...draft, taskIds: ids })
          }} />
          {task.title}
        </label>) : <p>Сначала добавьте задачи в бэклог.</p>}
      </fieldset>
      {error && <p role="alert" className="alert">{error}</p>}
    </Form>}
    {sprint ? <>
      <section className="content-block">
        <div className="section-head"><h2>{sprint.title}</h2><button className="button" onClick={() => edit(sprint)}>Редактировать спринт</button></div>
        <p className="subtle">{sprint.start} — {sprint.end} · {Math.round((Date.parse(sprint.end) - Date.parse(sprint.start)) / 86400000) + 1} дн.</p>
        <p>{sprint.goal}</p>
        {sprint.result && <p><strong>Ожидаемый результат</strong> · {sprint.result}</p>}
        {sprint.sequence && <p><strong>Порядок работы</strong> · {sprint.sequence}</p>}
        <ProgressLine label="Задачи спринта" value={completion(taskOptions).percent} />
        {taskOptions.length > 0 && <ul className="sprint-task-list">{taskOptions.map(task => <li key={task.id}>
          <div><strong>{task.title}</strong><span>{task.status}</span></div>
          <Select label={'Ответственный за «' + task.title + '»'} value={task.ownerId}
            options={[{ value: '', label: 'Без назначения' }, ...project.members.map(member => ({ value: member.id, label: member.name }))]}
            onChange={ownerId => void save(current => ({
              ...current, tasks: current.tasks.map(item => item.id === task.id ? { ...item, ownerId } : item),
            }))} />
        </li>)}</ul>}
      </section>
      <section className="content-block">
        <div className="section-head"><h2><Bot size={17} /> Инструкция агенту</h2></div>
        {taskOptions.length ? <div className="form-stack">
          <Select label="Задача для инструкции" value={selectedTask?.id ?? ''} onChange={setAgentTask}
            options={[{ value: '', label: 'Выберите задачу' }, ...taskOptions.map(task => ({
              value: task.id, label: task.title + (sprint.briefs.some(brief => brief.taskId === task.id) ? ' · есть инструкция' : ''),
            }))]} />
          {selectedTask && <>
            <button type="button" className="button self-start" onClick={openCoach}><Bot size={16} /> Открыть ИИ-тренера</button>
            <AgentForm key={sprint.id + selectedTask.id + revision} brief={sprint.briefs.find(item => item.taskId === selectedTask.id)}
              save={brief => void save(current => updateSprint(current, sprint.id, item => ({
                ...item, briefs: [...item.briefs.filter(existing => existing.taskId !== selectedTask.id), { ...brief, taskId: selectedTask.id }],
              })))} />
          </>}
        </div> : <Empty title="Задачи для агента пока не выбраны" description="Добавьте задачи в план спринта." />}
      </section>
    </> : <Empty title="Спринтов пока нет" description="Создайте спринт, чтобы планировать задачи и вести отчёты." />}
  </>
}

export const agentLabels = {
  inputs: 'Входные данные', limits: 'Ограничения', output: 'Ожидаемый результат',
  checks: 'Критерии проверки', prompt: 'Промпт агента',
}

function AgentForm({ brief, save }: { brief?: AgentBrief; save: (fields: Omit<AgentBrief, 'taskId'>) => void }) {
  const [values, setValues] = useState<Fields>(brief ?? {})
  return <FieldsForm fields={agentLabels} values={values} onChange={setValues}
    onSubmit={() => save({
      inputs: values.inputs?.trim() ?? '', limits: values.limits?.trim() ?? '',
      output: values.output?.trim() ?? '', checks: values.checks?.trim() ?? '', prompt: values.prompt?.trim() ?? '',
    })} />
}

export function RitualPage({ project, page, date, setDate, revision, save }: {
  project: Project; page: Ritual; date: string; setDate: (date: string) => void; revision: number; save: SaveProject
}) {
  const sprint = getSprint(project)
  const section = sections[page]
  return <>
    <Header title={section.title} description={section.description}
      actions={<a className="button" href={pageUrl('sprints')}>К спринту <ArrowRight size={15} /></a>} />
    {!sprint ? <Empty title="Сначала выберите спринт" description="Заметки встреч сохраняются в рамках спринта." /> : <>
      <Context>
        <p><a href={pageUrl('sprints')}>{sprint.title}</a> {sprint.goal}</p>
        {page === 'demo' && <ul>{project.tasks.filter(task => sprint.taskIds.includes(task.id)).map(task =>
          <li key={task.id}>{task.title} · {task.status}{task.criteria && ' · ' + task.criteria}</li>)}</ul>}
        {page === 'retro' && <p><a href={pageUrl('demo')}>Обратная связь Demo</a> {sprint.demo.feedback || 'Пока нет заметок'}</p>}
      </Context>
      {page === 'daily' && <div className="toolbar">
        <Field label="Дата Daily" value={date} type="date" onChange={value => { if (value) setDate(value) }} />
        {sprint.daily.some(item => item.date !== date) && <details className="daily-history">
          <summary>Другие записи <ChevronRight size={14} /></summary>
          {sprint.daily.filter(item => item.date !== date).sort((a, b) => b.date.localeCompare(a.date)).map(item =>
            <button type="button" className="text-link" key={item.date} onClick={() => setDate(item.date)}>{item.date}</button>)}
        </details>}
      </div>}
      <RitualForm key={[sprint.id, page, date, revision].join(':')}
        fields={section.fields} initial={page === 'daily' ? sprint.daily.find(entry => entry.date === date)?.fields : sprint[page]}
        save={values => void save(current => updateSprint(current, sprint.id, item => {
          if (page !== 'daily') return { ...item, [page]: values }
          return { ...item, daily: [...item.daily.filter(entry => entry.date !== date), { date, fields: values }] }
        }))} />
    </>}
  </>
}

function RitualForm({ initial, fields, save }: { initial?: Fields; fields: Fields; save: (fields: Fields) => void }) {
  const [values, setValues] = useState<Fields>(initial ?? {})
  return <FieldsForm fields={fields} values={values} onChange={setValues} onSubmit={() => save(tidy(values))} />
}
