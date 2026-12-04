import { ArrowRight, ChevronRight, Plus, Users } from 'lucide-react'
import { useState } from 'react'
import { completion, getSprint, newId, updateById, type Member, type Page, type Project, type SavedAdvice } from './model'
import { navigation, pageComplete, pageTitle, pageUrl, projectMentor, projectProgress } from './navigation'
import { Add, Empty, Field, Form, Header, ProgressLine } from './ui'

export type SaveProject = (change: (project: Project) => Project) => Promise<boolean>

export function ProjectDetails({ project, save }: { project: Project; save: SaveProject }) {
  const [projectForm, setProjectForm] = useState(false)
  const [member, setMember] = useState<Member | null>(null)
  const [removeMember, setRemoveMember] = useState(false)

  const editMember = (item: Member) => { setMember(item); setRemoveMember(false); setProjectForm(false) }

  return <>
    <Header title="Описание и команда" description={project.description || 'Добавьте краткое описание проекта.'}
      actions={<button className="button" onClick={() => { setProjectForm(true); setMember(null) }}>Редактировать проект</button>} />
    {projectForm && <ProjectForm project={project} onCancel={() => setProjectForm(false)}
      onSave={async (name, description) => {
        if (await save(current => ({ ...current, name, description }))) setProjectForm(false)
      }} />}
    <section className="content-block">
      <div className="section-head"><h2><Users size={17} aria-hidden="true" /> Команда</h2><Add onClick={() => editMember({ id: newId(), name: '', role: '' })}>Участник</Add></div>
      {member && <Form onSubmit={async () => {
        if (!member.name.trim()) return
        const saved = await save(current => ({ ...current, members: updateById(current.members, { ...member, name: member.name.trim(), role: member.role.trim() }) }))
        if (saved) setMember(null)
      }} actions={<>
        <button type="button" className="button" onClick={() => setMember(null)}>Отмена</button>
        {project.members.some(item => item.id === member.id) && <button className="button danger" type="button" onClick={async () => {
          if (!removeMember) { setRemoveMember(true); return }
          const saved = await save(current => ({
            ...current, members: current.members.filter(item => item.id !== member.id),
            tasks: current.tasks.map(task => task.ownerId === member.id ? { ...task, ownerId: '' } : task),
          }))
          if (saved) setMember(null)
        }}>{removeMember ? 'Подтвердить удаление' : 'Удалить участника'}</button>}
      </>}>
        <div className="form-grid">
          <Field label="Имя участника" required value={member.name} onChange={name => setMember({ ...member, name })} />
          <Field label="Роль" value={member.role} onChange={role => setMember({ ...member, role })} />
        </div>
      </Form>}
      {project.members.length ? <ul className="team-list">{project.members.map(item => <li key={item.id}>
        <button onClick={() => editMember(item)}><span className="member-name"><span className="avatar">{item.name.split(/\s+/).slice(0, 2).map(part => part[0]).join('')}</span>
          <strong>{item.name}</strong></span><span className="member-role">{item.role || 'Роль не указана'}</span><ChevronRight size={15} aria-hidden="true" /></button>
      </li>)}</ul> : <Empty title="Команда пока пуста" description="Добавьте участников, чтобы назначать им задачи." />}
    </section>
  </>
}

function ProjectForm({ project, onSave, onCancel }: {
  project?: Project; onSave: (name: string, description: string) => void; onCancel: () => void
}) {
  const [name, setName] = useState(project?.name ?? '')
  const [description, setDescription] = useState(project?.description ?? '')
  return <Form onSubmit={() => { if (name.trim()) onSave(name.trim(), description.trim()) }}
    actions={<button className="button" type="button" onClick={onCancel}>Отмена</button>}>
    <h2>{project ? 'Настройки проекта' : 'Новый проект'}</h2>
    <Field required label="Название проекта" value={name} onChange={setName} />
    <Field multiline label="Описание проекта" value={description} onChange={setDescription} />
  </Form>
}

export function Progress({ project }: { project: Project }) {
  const overall = completion(project.tasks)
  const sprint = getSprint(project)
  const sprintStats = completion(project.tasks.filter(task => sprint?.taskIds.includes(task.id)))
  const blockers = (sprint?.daily ?? []).filter(record => record.fields.blockers).sort((a, b) => b.date.localeCompare(a.date))

  return <>
    <Header title="Прогресс" description="Состояние бэклога, выбранного спринта и препятствий из Daily." />
    {overall.total ? <div className="metric-grid">
      <div><span>Всего задач</span><strong>{overall.total}</strong></div>
      <div><span>Выполнено</span><strong>{overall.done}</strong></div>
      <div><span>Осталось</span><strong>{overall.remaining}</strong></div>
      <div><span>Выполнение</span><strong>{overall.percent}%</strong></div>
    </div> : <Empty title="Пока нет данных о задачах" description="Добавьте задачи в бэклог, чтобы отслеживать их выполнение." />}
    <section className="content-block">
      <div className="section-head"><h2>{sprint ? sprint.title : 'Текущий спринт'}</h2><a className="text-link" href={pageUrl('sprints')}>План спринта <ArrowRight size={15} /></a></div>
      {sprintStats.total ? <ProgressLine label={sprintStats.done + ' из ' + sprintStats.total + ' задач выполнено'} value={sprintStats.percent} />
        : <Empty title={sprint ? 'В спринте пока нет задач' : 'Спринт ещё не выбран'} />}
    </section>
    <section className="content-block">
      <div className="section-head"><h2>Препятствия из Daily</h2></div>
      {blockers.length ? <ul className="record-list">{blockers.map(record => <li key={record.date}><time dateTime={record.date}>{record.date}</time><p>{record.fields.blockers}</p></li>)}</ul>
        : <Empty title="Препятствия пока не зафиксированы" />}
    </section>
  </>
}

export function ProjectPicker({ projects, beginCreating, create, open }: {
  projects: Project[]; beginCreating?: boolean; create: (name: string) => Promise<boolean>; open: (id: string) => Promise<void>
}) {
  const [creating, setCreating] = useState(Boolean(beginCreating))
  const [busy, setBusy] = useState(false)
  const [name, setName] = useState('')
  return <section className="project-picker">
    <Header title="Проекты" actions={<button className="button primary" onClick={() => setCreating(true)} disabled={creating || busy}>
      <Plus size={16} /> Новый проект
    </button>} />
    {creating && <form className="editor form-stack" onSubmit={async event => {
      event.preventDefault()
      if (busy) return
      setBusy(true)
      if (!await create(name.trim())) setBusy(false)
    }}>
      <Field label="Название проекта" value={name} onChange={setName} placeholder="Можно указать позже" />
      <div className="form-actions">
        <button className="button primary" type="submit" disabled={busy}>Начать с наставником <ArrowRight size={16} /></button>
        <button className="button" type="button" onClick={() => setCreating(false)} disabled={busy}>Отмена</button>
      </div>
    </form>}
    <ul className="picker-list">{projects.map(project => <li key={project.id}>
      <button type="button" disabled={busy} onClick={() => void open(project.id)}>
        <span className="project-initial">{project.name.charAt(0).toUpperCase()}</span>
        <span className="picker-info"><strong>{project.name}</strong><small>{project.example ? 'Учебный проект · ' : ''}{pageTitle(projectMentor(project).stage)}</small></span>
        <span className="picker-progress" aria-label="Готовность материалов">{projectProgress(project)}%</span>
        <ArrowRight size={16} aria-hidden="true" />
      </button>
    </li>)}</ul>
  </section>
}

function materialSummary(project: Project, page: Page) {
  const sprint = getSprint(project)
  switch (page) {
    case 'overview': return project.description || (project.members.length ? 'Участников: ' + project.members.length : 'Укажите описание и добавьте участников')
    case 'idea': return project.documents.idea.chosen || project.documents.idea.problem
    case 'plan': return project.documents.plan.objective || project.documents.plan.plan
    case 'research': return project.documents.research.conclusions || project.documents.research.findings
    case 'goals': return project.documents.goals.agreed || project.documents.goals.initial
    case 'canvas': return project.documents.canvas.solution || project.documents.canvas.problem
    case 'stories': return project.stories.length ? 'Историй: ' + project.stories.length : ''
    case 'backlog': return project.tasks.length ? 'Задач: ' + project.tasks.length : ''
    case 'sprints': return sprint ? sprint.title + ' · Инструкций: ' + sprint.briefs.length : ''
    case 'daily': return sprint?.daily.length ? 'Записей: ' + sprint.daily.length : ''
    case 'demo': return sprint?.demo.delivered || sprint?.demo.script
    case 'retro': return sprint?.retro.actions || sprint?.retro.issues
    case 'progress': {
      const tasks = completion(project.tasks)
      return tasks.total ? 'Выполнено задач: ' + tasks.done + ' из ' + tasks.total : ''
    }
  }
}

export function Materials({ project, save }: { project: Project; save: SaveProject }) {
  return <>
    <Header title="Мой проект" description={project.name} />
    <div className="materials-stage">
      <span>Текущий этап <strong>{pageTitle(projectMentor(project).stage)}</strong></span>
      <span>Готовность материалов <strong>{projectProgress(project)}%</strong></span>
    </div>
    <div className="materials-grid">{navigation.map(group => <section key={group.name}>
      <h2>{group.name}</h2>
      <ul>{group.links.map(({ page, title }) => <li key={page}>
        <a href={pageUrl(page)}>
          <div className="material-info"><span>{title}</span><small>{materialSummary(project, page) || (pageComplete(project, page) ? 'Есть материалы' : 'Можно заполнить')}</small></div>
          <ChevronRight size={15} aria-hidden="true" />
        </a>
      </li>)}</ul>
    </section>)}</div>
    <SavedRecommendations project={project} save={save} />
  </>
}

function SavedRecommendations({ project, save }: { project: Project; save: SaveProject }) {
  const [editing, setEditing] = useState<SavedAdvice | null>(null)
  if (!project.advice.length) return null
  return <details className="recommendations">
    <summary>Сохранённые рекомендации <span>{project.advice.length}</span></summary>
    {editing && <Form onSubmit={async () => {
      if (!editing.text.trim()) return
      if (await save(current => ({ ...current, advice: updateById(current.advice, { ...editing, text: editing.text.trim() }) }))) setEditing(null)
    }} actions={<button type="button" className="button" onClick={() => setEditing(null)}>Отмена</button>}>
      <Field label="Рекомендация наставника" multiline required value={editing.text} onChange={text => setEditing({ ...editing, text })} />
    </Form>}
    {[...project.advice].reverse().map(item => <article key={item.id}>
      <strong>{pageTitle(item.page)}</strong><p>{item.text}</p>
      <button type="button" className="text-link" onClick={() => setEditing(item)}>Редактировать рекомендацию</button>
    </article>)}
  </details>
}
