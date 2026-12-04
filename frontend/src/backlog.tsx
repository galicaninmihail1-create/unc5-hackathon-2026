import { ChevronRight, Plus } from 'lucide-react'
import { useState } from 'react'
import { newId, priorities, statuses, updateById, updateSprint, type Activity, type Priority, type Project, type Status, type Story, type Task } from './model'
import { pageUrl } from './navigation'
import type { SaveProject } from './project'
import { Add, Context, Empty, Field, Form, Header, Select, optionsOf } from './ui'

const none = { value: '', label: 'Без назначения' }
const cancelButton = (close: () => void) => <button className="button" type="button" onClick={close}>Отмена</button>

export function storyTask(project: Project, story?: Story): Task {
  const title = project.activities.find(activity => activity.id === story?.activityId)?.title
  return {
    id: newId(), title: title ?? '', description: story?.text ?? '', priority: story?.priority ?? 'Средний',
    status: 'К выполнению', ownerId: '', criteria: '', storyId: story?.id,
  }
}

export function TaskMap({ project, save }: { project: Project; save: SaveProject }) {
  const [activity, setActivity] = useState<Activity | null>(null)
  const [story, setStory] = useState<Story | null>(null)
  const [removeStory, setRemoveStory] = useState(false)
  const editStory = (item: Story) => { setActivity(null); setStory(item); setRemoveStory(false) }
  const editActivity = (item: Activity) => { setStory(null); setActivity(item) }

  return <>
    <Header title="User Story Map" description="Разложите сценарий по действиям пользователя и отметьте приоритет каждой истории."
      actions={<Add onClick={() => editActivity({ id: newId(), title: '' })}>Действие</Add>} />
    <Context>
      <p><a href={pageUrl('idea')}>Идея</a> {project.documents.idea.chosen || 'Пока не сформулирована'}</p>
      <p><a href={pageUrl('research')}>Потребности</a> {project.documents.research.needs || 'Пока не сохранены'}</p>
      <p><a href={pageUrl('goals')}>Цель</a> {project.documents.goals.agreed || 'Пока не согласована'}</p>
    </Context>
    {activity && <Form onSubmit={async () => {
      if (!activity.title.trim()) return
      if (await save(current => ({ ...current, activities: updateById(current.activities, { ...activity, title: activity.title.trim() }) }))) setActivity(null)
    }} actions={cancelButton(() => setActivity(null))}>
      <Field label="Действие пользователя" required value={activity.title} onChange={title => setActivity({ ...activity, title })} />
    </Form>}
    {story && <Form onSubmit={async () => {
      if (!story.text.trim() || !story.activityId) return
      if (await save(current => ({ ...current, stories: updateById(current.stories, { ...story, text: story.text.trim() }) }))) setStory(null)
    }} actions={<>{cancelButton(() => setStory(null))}
      {project.stories.some(item => item.id === story.id) && <button className="button danger" type="button" onClick={async () => {
        if (!removeStory) { setRemoveStory(true); return }
        if (await save(current => ({
          ...current, stories: current.stories.filter(item => item.id !== story.id),
          tasks: current.tasks.map(task => task.storyId === story.id ? { ...task, storyId: undefined } : task),
        }))) setStory(null)
      }}>{removeStory ? 'Подтвердить удаление' : 'Удалить историю'}</button>}</>}>
      <Field label="Пользовательская история" multiline required value={story.text} onChange={text => setStory({ ...story, text })}
        placeholder="Как … я хочу … чтобы …" />
      <div className="form-grid">
        <Select label="Действие" value={story.activityId} onChange={activityId => setStory({ ...story, activityId })}
          options={project.activities.map(item => ({ value: item.id, label: item.title }))} />
        <Select label="Приоритет" value={story.priority} onChange={priority => setStory({ ...story, priority: priority as Priority })} options={optionsOf(priorities)} />
      </div>
    </Form>}
    {project.activities.length ? <div className="story-grid">{project.activities.map(item => {
      const stories = project.stories.filter(entry => entry.activityId === item.id)
        .sort((a, b) => priorities.indexOf(a.priority) - priorities.indexOf(b.priority))
      return <section className="story-column" key={item.id}>
        <button className="column-heading" onClick={() => editActivity(item)}>{item.title}<ChevronRight size={14} aria-hidden="true" /></button>
        {stories.map(entry => <button key={entry.id} className="story-card" onClick={() => editStory(entry)}>
          <span className="priority" data-high={entry.priority === 'Высокий'}>{entry.priority}</span><span>{entry.text}</span>
        </button>)}
        <button className="text-link" onClick={() => editStory({ id: newId(), activityId: item.id, text: '', priority: 'Средний' })}><Plus size={15} /> История</button>
      </section>
    })}</div> : <Empty title="Карта пока пуста" description="Добавьте первое действие пользователя, затем опишите его историю." />}
  </>
}

export function Backlog({ project, save }: { project: Project; save: SaveProject }) {
  const [task, setTask] = useState<Task | null>(null)
  const [remove, setRemove] = useState(false)
  const [filter, setFilter] = useState('')
  const remaining = project.stories.filter(story => !project.tasks.some(item => item.storyId === story.id))
  const edit = (item: Task) => { setTask(item); setRemove(false) }
  const update = (item: Task) => save(current => ({ ...current, tasks: updateById(current.tasks, item) }))
  const shown = project.tasks.filter(item => !filter || item.status === filter)
    .sort((a, b) => priorities.indexOf(a.priority) - priorities.indexOf(b.priority))

  return <>
    <Header title="Бэклог" description="Управляйте задачами, их приоритетами и критериями готовности."
      actions={<Add onClick={() => edit(storyTask(project))}>Задача</Add>} />
    <Context>
      <p><a href={pageUrl('goals')}>Цель</a> {project.documents.goals.agreed || 'Пока не согласована'}</p>
      <p><a href={pageUrl('stories')}>User Story Map</a></p>
      {remaining.length ? <div className="source-list">{remaining.map(story => <div key={story.id}><span>{story.text}</span>
        <button className="button" type="button" onClick={() => edit(storyTask(project, story))}><Plus size={15} /> В задачу</button>
      </div>)}</div> : <p>Нет историй без связанных задач.</p>}
    </Context>
    {task && <Form onSubmit={async () => {
      if (!task.title.trim()) return
      if (await update({ ...task, title: task.title.trim() })) setTask(null)
    }} actions={<>{cancelButton(() => setTask(null))}
      {project.tasks.some(item => item.id === task.id) && <button type="button" className="button danger" onClick={async () => {
        if (!remove) { setRemove(true); return }
        const saved = await save(current => {
          const clean = { ...current, tasks: current.tasks.filter(item => item.id !== task.id) }
          return current.sprints.reduce((state, sprint) => updateSprint(state, sprint.id, item => ({
            ...item, taskIds: item.taskIds.filter(id => id !== task.id), briefs: item.briefs.filter(brief => brief.taskId !== task.id),
          })), clean)
        })
        if (saved) setTask(null)
      }}>{remove ? 'Подтвердить удаление' : 'Удалить задачу'}</button>}</>}>
      <h2>{project.tasks.some(item => item.id === task.id) ? 'Редактирование задачи' : 'Новая задача'}</h2>
      <Field label="Название задачи" required value={task.title} onChange={title => setTask({ ...task, title })} />
      <div className="form-grid">
        <Field label="Описание задачи" multiline value={task.description} onChange={description => setTask({ ...task, description })} />
        <Field label="Критерии готовности" multiline value={task.criteria} onChange={criteria => setTask({ ...task, criteria })} />
        <Select label="Приоритет" value={task.priority} onChange={priority => setTask({ ...task, priority: priority as Priority })} options={optionsOf(priorities)} />
        <Select label="Статус" value={task.status} onChange={status => setTask({ ...task, status: status as Status })} options={optionsOf(statuses)} />
        <Select label="Ответственный" value={task.ownerId} onChange={ownerId => setTask({ ...task, ownerId })}
          options={[none, ...project.members.map(item => ({ value: item.id, label: item.name }))]} />
        <Select label="Пользовательская история" value={task.storyId ?? ''} onChange={storyId => setTask({ ...task, storyId: storyId || undefined })}
          options={[{ value: '', label: 'Без связи' }, ...project.stories.map(item => ({ value: item.id, label: item.text }))]} />
      </div>
    </Form>}
    <div className="toolbar">
      <Select label="Показать задачи" value={filter} onChange={setFilter} options={[{ value: '', label: 'Все статусы' }, ...optionsOf(statuses)]} />
    </div>
    {shown.length ? <div className="table-scroll"><table className="task-table">
      <thead><tr><th scope="col">Задача</th><th scope="col">Статус</th><th scope="col">Приоритет</th><th scope="col">Ответственный</th></tr></thead>
      <tbody>{shown.map(item => <tr key={item.id}>
        <td><button className="task-title" onClick={() => edit(item)}>{item.title}</button></td>
        <td><select aria-label={'Статус задачи «' + item.title + '»'} value={item.status} data-status={statuses.indexOf(item.status)}
          onChange={event => void update({ ...item, status: event.target.value as Status })}>
          {statuses.map(status => <option key={status}>{status}</option>)}
        </select></td>
        <td><span className="priority" data-high={item.priority === 'Высокий'}>{item.priority}</span></td>
        <td>{project.members.find(member => member.id === item.ownerId)?.name || '—'}</td>
      </tr>)}</tbody>
    </table></div> : <Empty title={filter ? 'Нет задач с этим статусом' : 'Бэклог пока пуст'} description={filter ? undefined : 'Добавьте задачу вручную или перенесите её из User Story Map.'} />}
  </>
}
