import { ArrowDownRight, ArrowLeft, ArrowUpRight, Check, ChevronRight, Folder, Menu, Plus, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Backlog, TaskMap } from './backlog'
import { Mentor } from './coach'
import { demoWorkspace } from './demo'
import { dateKey, newProject, productName, type Page, type Project, type Workspace } from './model'
import { materialsUrl, mentorUrl, pages, pageTitle, projectMentor } from './navigation'
import { Materials, Progress, ProjectCreate, ProjectDetails, type SaveProject } from './project'
import { supportedDocument, workspaceService } from './service'
import { DocumentPage, RitualPage, Sprints } from './stages'
import { Brand, Drawer, Landing } from './ui'
import './styles.css'

type Route = { view: 'landing' | 'materials' } | { view: 'mentor'; create?: boolean } | { view: 'material'; page: Page }

function readRoute(): Route {
  const parts = window.location.hash.replace(/^#\/?/, '').split('/').filter(Boolean)
  if (parts[0] === 'projects') return { view: 'mentor', create: parts[1] === 'new' }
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
  const [creating, setCreating] = useState(route.view === 'mentor' && Boolean(route.create))
  const queue = useRef(Promise.resolve())
  const state = useRef<Workspace | null>(null)

  async function load() {
    setLoading(true); setLoadError('')
    try {
      const loaded = await workspaceService.load()
      state.current = loaded
      setWorkspace(loaded)
    } catch (error) {
      setLoadError(error instanceof Error ? error.message : 'Не удалось подключиться к серверу.')
    } finally { setLoading(false) }
  }

  useEffect(() => { void load() }, [])
  useEffect(() => {
    if (route.view === 'mentor' && route.create) setCreating(true)
  }, [route])
  useEffect(() => {
    if (notice !== 'Сохранено') return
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
        const saved = await workspaceService.save(next, state.current)
        state.current = saved
        setWorkspace(saved)
        setNotice('Сохранено')
        return true
      } catch (error) {
        setNotice('')
        setSaveError(error instanceof Error ? error.message : 'Не удалось сохранить изменения на сервере.')
        return false
      }
    })
    queue.current = result.then(() => undefined)
    return result
  }

  const project = workspace?.projects.find(item => item.id === workspace.selectedId)
  if (loading || loadError || !workspace) {
    return <main className="workspace-loading">
      <a href="#"><Brand /></a>
      {loading ? <p role="status">Загружаем рабочее пространство…</p> : <>
        <p role="alert">{loadError || 'Проект недоступен.'}</p>
        <button className="button" onClick={() => void load()}>Повторить попытку</button>
      </>}
    </main>
  }

  const open = async (id: string) => {
    if (await commit(current => current.selectedId === id ? current : { ...current, selectedId: id })) window.location.hash = mentorUrl
  }
  const finishCreation = (saved: boolean) => {
    if (saved) {
      setCreating(false)
      window.location.hash = mentorUrl
    }
    return saved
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
    return finishCreation(saved)
  }
  const openDemo = async () => {
    const saved = await commit(current => {
      const demo = current.projects.find(item => item.example)
      if (demo) return { ...current, selectedId: demo.id }
      const sample = demoWorkspace()
      return { ...current, projects: [...current.projects, ...sample.projects], selectedId: sample.selectedId }
    })
    return finishCreation(saved)
  }
  if (!project) return <EmptyDesk {...{ create, openDemo, saveError }} />

  const save: SaveProject = change => commit(current => ({
    ...current, projects: current.projects.map(item => item.id === project.id ? change(item) : item),
  }))
  const closeCreation = () => setCreating(false)
  return <>
    <Desk key={project.id} {...{ project, route, save, open, notice, saveError }}
      projects={workspace.projects} beginCreation={() => { setSaveError(''); setCreating(true) }} />
    {creating && <Drawer title="Новый проект" close={closeCreation}>
      {saveError && <p className="alert" role="alert">{saveError}</p>}
      <ProjectCreate create={create} cancel={closeCreation} openDemo={workspace.projects.some(item => item.example) ? undefined : openDemo} />
    </Drawer>}
  </>
}

function ProjectSidebar({ project, projects, mentoring, mobileNav, close, open, beginCreation }: {
  project?: Project; projects: Project[]; mentoring: boolean; mobileNav: boolean
  close: () => void; open?: (id: string) => Promise<void>; beginCreation: () => void
}) {
  return <>
    {mobileNav && <button className="scrim" onClick={close} aria-label="Закрыть меню" />}
    <aside className="sidebar" data-open={mobileNav}>
      <div className="side-head"><a href="#"><Brand /></a>
        <button className="icon-button mobile-only" aria-label="Закрыть навигацию" onClick={close}><X size={17} /></button>
      </div>
      <nav className="side-projects" aria-labelledby="project-nav-title">
        <div className="side-project-heading"><h2 id="project-nav-title">Проекты</h2>
          <button type="button" className="icon-button" onClick={beginCreation} aria-label="Новый проект"><Plus size={16} aria-hidden="true" /></button>
        </div>
        <ul>{projects.map(item => {
          const selected = item.id === project?.id
          return <li key={item.id}>
            <button type="button" className="project-row" aria-expanded={selected} aria-controls={selected ? 'current-project-tabs' : undefined}
              onClick={() => { close(); void open?.(item.id) }}>
              <ChevronRight className="project-chevron" size={16} aria-hidden="true" /><span>{item.name}</span>
            </button>
            {selected && <div className="project-tabs" id="current-project-tabs">
              <a href={mentorUrl} onClick={close} aria-current={mentoring ? 'page' : undefined}><ArrowDownRight size={16} aria-hidden="true" /> Наставник</a>
              <a href={materialsUrl} onClick={close} aria-current={!mentoring ? 'page' : undefined}><Folder size={16} aria-hidden="true" /> Мой проект</a>
            </div>}
          </li>
        })}</ul>
      </nav>
    </aside>
  </>
}

function EmptyDesk({ create, openDemo, saveError }: {
  create: (name: string) => Promise<boolean>; openDemo: () => Promise<boolean>; saveError: string
}) {
  const [mobileNav, setMobileNav] = useState(false)
  const formArea = useRef<HTMLElement>(null)
  return <div className="desk" onKeyDown={event => {
    if (event.key === 'Escape') setMobileNav(false)
  }}>
    <ProjectSidebar projects={[]} mentoring={false} mobileNav={mobileNav} close={() => setMobileNav(false)}
      beginCreation={() => { setMobileNav(false); formArea.current?.querySelector('input')?.focus() }} />
    <div className="workspace-main">
      <header className="workspace-bar">
        <div className="workspace-title">
          <button className="icon-button mobile-only" onClick={() => setMobileNav(true)} aria-label="Открыть навигацию"><Menu size={18} /></button>
          <div className="workspace-identity"><strong>Рабочее пространство</strong></div>
        </div>
      </header>
      <div className="work-scroll">
        <main className="work-content project-start page-content" ref={formArea}>
          <h1>Создайте первый проект</h1>
          {saveError && <p className="alert" role="alert">{saveError}</p>}
          <ProjectCreate create={create} openDemo={openDemo} />
        </main>
      </div>
    </div>
  </div>
}

function Desk({ project, route, save, open, projects, beginCreation, notice, saveError }: {
  project: Project; route: Route; save: SaveProject; open: (id: string) => Promise<void>; projects: Project[]
  beginCreation: () => void; notice: string; saveError: string
}) {
  const [mobileNav, setMobileNav] = useState(false)
  const [artifact, setArtifact] = useState<Page | null>(null)
  const [date, setDate] = useState(dateKey)
  const [agentTask, setAgentTask] = useState('')
  const workScroll = useRef<HTMLDivElement>(null)
  const stage = projectMentor(project).stage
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
    if (page !== 'overview' && !supportedDocument(page)) return <p role="status">Раздел пока не подключён к серверу. Доступны описание проекта, Идея и ИКР, Project Canvas и наставник.</p>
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
    <ProjectSidebar {...{ project, projects, mentoring, mobileNav, open }} close={() => setMobileNav(false)}
      beginCreation={() => { setMobileNav(false); beginCreation() }} />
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
