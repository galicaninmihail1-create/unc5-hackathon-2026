import { ArrowRight, Check, ChevronRight, Flag, Users } from 'lucide-react'
import { useState } from 'react'
import { completion, getSprint, newId, updateById, type Member, type Project } from './model'
import { navigation, pageComplete, pageUrl } from './navigation'
import { Add, Empty, Field, Form, Header, ProgressLine } from './ui'

export type SaveProject = (change: (project: Project) => Project) => Promise<boolean>

export function Overview({ project, save, switchProject, allProjects, create }: {
  project: Project; save: SaveProject; switchProject: (id: string) => void
  allProjects: Project[]; create: (name: string, description: string) => Promise<boolean>
}) {
  const [projectForm, setProjectForm] = useState<'new' | 'edit' | null>(null)
  const [member, setMember] = useState<Member | null>(null)
  const [removeMember, setRemoveMember] = useState(false)
  const sprint = getSprint(project)
  const taskStats = completion(project.tasks)

  const editProject = (mode: 'new' | 'edit') => { setProjectForm(mode); setMember(null) }
  const editMember = (item: Member) => { setMember(item); setRemoveMember(false); setProjectForm(null) }

  return <>
    <Header title={project.name} description={project.description || 'Добавьте описание, чтобы команда видела контекст проекта.'}
      actions={<><button className="button" onClick={() => editProject('edit')}>Редактировать</button><Add onClick={() => editProject('new')}>Проект</Add></>} />
    {projectForm && <ProjectForm key={projectForm} project={projectForm === 'edit' ? project : undefined} onCancel={() => setProjectForm(null)}
      onSave={async (name, description) => {
        const saved = await (projectForm === 'new' ? create(name, description) : save(current => ({ ...current, name, description })))
        if (saved) setProjectForm(null)
      }} />}
    <div className="overview-grid">
      <section className="panel overview-panel">
        <div className="section-head"><h2><Flag size={17} aria-hidden="true" /> Текущий спринт</h2><a href={pageUrl('sprints')} aria-label="Перейти к плану спринта"><ArrowRight size={17} /></a></div>
        {sprint ? <><h3>{sprint.title}</h3><p>{sprint.goal}</p><ProgressLine label="Задачи спринта" value={completion(project.tasks.filter(task => sprint.taskIds.includes(task.id))).percent} /></>
          : <p>Создайте первый спринт и добавьте задачи из бэклога.</p>}
      </section>
      <section className="panel overview-panel">
        <div className="section-head"><h2>Бэклог</h2><a href={pageUrl('progress')} aria-label="Посмотреть прогресс проекта"><ArrowRight size={17} /></a></div>
        <div className="headline-number">{taskStats.done}<span> / {taskStats.total}</span></div>
        <p>{taskStats.total ? 'Задач выполнено' : 'Задач пока нет'}</p>
      </section>
    </div>
    <section className="content-block">
      <div className="section-head"><h2>Маршрут проекта</h2></div>
      <div className="milestones">
        {navigation.slice(1).map(group => <section key={group.name}>
          <h3>{group.name}</h3>
          {group.links.map(link => <a key={link.page} href={pageUrl(link.page)}>
            {pageComplete(project, link.page) ? <Check className="positive" size={15} aria-label="Заполнено" /> : <link.icon size={15} aria-hidden="true" />}
            <span>{link.title}</span><ChevronRight size={14} aria-hidden="true" />
          </a>)}
        </section>)}
      </div>
    </section>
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
    {allProjects.length > 1 && <section className="content-block">
      <div className="section-head"><h2>Другие проекты</h2></div>
      <ul className="team-list">{allProjects.filter(item => item.id !== project.id).map(item => <li key={item.id}>
        <button onClick={() => switchProject(item.id)}>{item.name}<ChevronRight size={15} aria-hidden="true" /></button>
      </li>)}</ul>
    </section>}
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
