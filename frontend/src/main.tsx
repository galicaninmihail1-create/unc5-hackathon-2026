import { ArrowDownRight, ArrowLeft, ArrowUpRight, Check, Folder, Menu, Plus, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Backlog, TaskMap } from './backlog'
import { Mentor } from './coach'
import { dateKey, newProject, productName, type Page, type Project, type Workspace } from './model'
import { materialsUrl, mentorUrl, pages, pageTitle, projectListUrl, projectMentor, projectProgress } from './navigation'
import { Materials, Progress, ProjectDetails, ProjectPicker, type SaveProject } from './project'
import { workspaceService } from './service'
import { DocumentPage, RitualPage, Sprints } from './stages'
import { Brand, Drawer, Landing } from './ui'
import './styles.css'

type Route = { view: 'landing' | 'mentor' | 'materials' } | { view: 'projects'; create?: boolean } | { view: 'material'; page: Page }

function readRoute(): Route {
  const parts = window.location.hash.replace(/^#\/?/, '').split('/').filter(Boolean)
  if (parts[0] === 'projects') return { view: 'projects', create: parts[1] === 'new' }
  if (parts[0] !== 'workspace') return { view: 'landing' }
  const route = parts[1] === 'project' ? parts[2] : parts[1]
  if (parts[1] === 'project' && !route) return { view: 'materials' }
  const page = pages.find(item => item.page === route)?.page
  return page ? { view: 'material', page } : { view: 'mentor' }
}

function App() {
  const [route, setRoute] = useState(readRoute)
  useEffect(() => {
    const navigate = () => { setRoute(readRoute()); window.scrollTo(0, 0) }
    window.addEventListener('hashchange', navigate)
    return () => window.removeEventListener('hashchange', navigate)
  }, [])

  return route.view === 'landing' ? <Landing /> : <WorkspaceApp route={route} />
}

function WorkspaceApp({ route }: { route: Route }) {
  const [workspace, setWorkspace] = useState<Workspace | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [notice, setNotice] = useState('')
  const [saveError, setSaveError] = useState('')
  const queue = useRef(Promise.resolve())
  const state = useRef<Workspace | null>(null)

  async function load() {
    setLoading(true); setLoadError('')
    try {
      const loaded = await workspaceService.load()
      state.current = loaded
      setWorkspace(loaded)
    } catch {
      setLoadError('Не удалось открыть сохранённые данные. Проверьте доступ браузера к локальному хранилищу и повторите попытку.')
    } finally { setLoading(false) }
  }

  useEffect(() => { void load() }, [])
  useEffect(() => {
    if (notice !== 'Сохранено в браузере') return
    const timer = window.setTimeout(() => setNotice(''), 3500)
    return () => window.clearTimeout(timer)
  }, [notice])

  function commit(change: (current: Workspace) => Workspace) {
    const result = queue.current.then(async () => {
      if (!state.current) return false
      try {
        const next = change(state.current)
        if (next === state.current) return true
        setNotice('Сохранение…'); setSaveError('')
        await workspaceService.save(next)
        state.current = next
        setWorkspace(next)
        setNotice('Сохранено в браузере')
        return true
      } catch {
        setNotice('')
        setSaveError('Не удалось сохранить изменения. Проверьте локальное хранилище браузера и попробуйте ещё раз.')
        return false
      }
    })
    queue.current = result.then(() => undefined)
    return result
  }

  const project = workspace?.projects.find(item => item.id === workspace.selectedId)
  if (loading || loadError || !project || !workspace) {
    return <main className="workspace-loading">
      <a href="#"><Brand /></a>
      {loading ? <p role="status">Загружаем рабочее пространство…</p> : <>
        <p role="alert">{loadError || 'Проект недоступен.'}</p>
        <button className="button" onClick={() => void load()}>Повторить попытку</button>
      </>}
    </main>
  }

  const save: SaveProject = change => commit(current => ({
    ...current, projects: current.projects.map(item => item.id === project.id ? change(item) : item),
  }))
  const open = async (id: string) => {
    if (await commit(current => current.selectedId === id ? current : { ...current, selectedId: id })) window.location.hash = mentorUrl
  }
  const create = async (name: string) => {
    const saved = await commit(current => {
      let title = name || 'Новый проект'
      if (!name) {
        for (let suffix = 2; current.projects.some(item => item.name === title); suffix++) title = 'Новый проект ' + suffix
      }
      const item = newProject(title)
      return { ...current, projects: [...current.projects, item], selectedId: item.id }
    })
    if (saved) window.location.hash = mentorUrl
    return saved
  }
  if (route.view === 'projects') {
    return <main className="project-index">
      <header className="index-top"><a href="#"><Brand /></a></header>
      {saveError && <p className="alert" role="alert">{saveError}</p>}
      <ProjectPicker key={String(route.create)} projects={workspace.projects} beginCreating={route.create} {...{ create, open }} />
    </main>
  }
  return <Desk key={project.id} {...{ project, route, save, open, notice, saveError }} projects={workspace.projects} />
}

function Desk({ project, route, save, open, projects, notice, saveError }: {
  project: Project; route: Route; save: SaveProject; open: (id: string) => Promise<void>; projects: Project[]
  notice: string; saveError: string
}) {
  const [mobileNav, setMobileNav] = useState(false)
  const [artifact, setArtifact] = useState<Page | null>(null)
  const [date, setDate] = useState(dateKey)
  const [agentTask, setAgentTask] = useState('')
  const workScroll = useRef<HTMLDivElement>(null)
  const stage = projectMentor(project).stage
  const progress = projectProgress(project)
  const mentoring = route.view === 'mentor'

  useEffect(() => {
    workScroll.current?.scrollTo(0, 0)
    setArtifact(null)
    setMobileNav(false)
  }, [route])

  async function startStage(page: Page) {
    if (await save(current => ({ ...current, mentor: { ...projectMentor(current), stage: page } }))) {
      setArtifact(null)
      window.location.hash = mentorUrl
    }
  }

  function editor(page: Page) {
    switch (page) {
      case 'overview': return <ProjectDetails project={project} save={save} />
      case 'progress': return <Progress project={project} />
      case 'stories': return <TaskMap project={project} save={save} />
      case 'backlog': return <Backlog project={project} save={save} />
      case 'sprints': return <Sprints {...{ project, save, agentTask, setAgentTask }} openCoach={() => void startStage('sprints')} />
      case 'daily':
      case 'demo':
      case 'retro': return <RitualPage {...{ project, page, date, setDate, save }} />
      default: return <DocumentPage {...{ project, page, save }} />
    }
  }

  return <div className="desk" onKeyDown={event => {
    if (event.key === 'Escape' && mobileNav) setMobileNav(false)
  }}>
    <a className="skip" href="#work-content" onClick={event => {
      event.preventDefault()
      document.getElementById('work-content')?.focus()
    }}>К рабочей области</a>
    {mobileNav && <button className="scrim" onClick={() => setMobileNav(false)} aria-label="Закрыть меню" />}
    <aside className="sidebar" data-open={mobileNav}>
      <div className="side-head"><a href="#"><Brand /></a>
        <button className="icon-button mobile-only" aria-label="Закрыть навигацию" onClick={() => setMobileNav(false)}><X size={17} /></button>
      </div>
      <nav className="project-tabs" aria-label="Вкладки проекта">
        <a href={mentorUrl} onClick={() => setMobileNav(false)} aria-current={mentoring ? 'page' : undefined}><ArrowDownRight size={17} /> Наставник</a>
        <a href={materialsUrl} onClick={() => setMobileNav(false)} aria-current={!mentoring ? 'page' : undefined}><Folder size={17} /> Мой проект</a>
      </nav>
      <div className="side-projects">
        <div className="side-project-heading"><a href={projectListUrl}>Проекты</a>
          <a className="icon-button" href={projectListUrl + '/new'} aria-label="Новый проект"><Plus size={16} /></a>
        </div>
        <ul>{projects.map(item => <li key={item.id}>
          <button type="button" aria-current={item.id === project.id ? 'true' : undefined} onClick={() => {
            setMobileNav(false)
            void open(item.id)
          }}><span className="project-dot" />{item.name}</button>
        </li>)}</ul>
      </div>
      <footer className="project-status">
        <p><span>Готовность материалов</span><strong>{progress}%</strong></p>
        <progress value={progress} max={100} aria-label="Готовность материалов" />
        <p>{pageTitle(stage)}</p>
      </footer>
    </aside>
    <div className="workspace-main">
      <header className="workspace-bar">
        <div className="workspace-title">
          <button className="icon-button mobile-only" onClick={() => setMobileNav(true)} aria-label="Открыть навигацию"><Menu size={18} /></button>
          <div className="workspace-identity"><strong>{project.name}</strong>{project.example && <small>Учебный проект</small>}</div>
        </div>
        <div className="bar-actions">
          <span className="save-notice" role="status">{notice && <><Check size={14} />{notice}</>}</span>
          {mentoring && <span className="workspace-step"><ArrowDownRight size={15} />{pageTitle(stage)}</span>}
        </div>
      </header>
      {saveError && <p className="alert workspace-alert" role="alert">{saveError}</p>}
      {mentoring ? <main className="mentor-main" id="work-content" tabIndex={-1}>
        <Mentor {...{ project, date, agentTask, save, startStage }} openMaterial={setArtifact} />
      </main> : <div className="work-scroll" ref={workScroll}>
        <main className="work-content" id="work-content" tabIndex={-1}>
          {route.view === 'material' ? <div className="page-content" key={route.page}>
            <div className="material-toolbar">
              <a className="text-link" href={materialsUrl}><ArrowLeft size={15} /> Мой проект</a>
              <button type="button" className="text-link" onClick={() => void startStage(route.page)}>Обсудить с наставником <ArrowUpRight size={15} /></button>
            </div>
            {editor(route.page)}
          </div> : <div className="page-content"><Materials project={project} save={save} /></div>}
        </main>
      </div>}
    </div>
    {artifact && <Drawer title="Материал проекта" close={() => setArtifact(null)}>
      <div className="page-content" key={artifact}>{editor(artifact)}</div>
    </Drawer>}
  </div>
}

document.title = productName
createRoot(document.getElementById('root')!).render(<App />)
