import { ArrowUpRight, BrainCircuit, Check, ChevronRight, Menu, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Backlog, TaskMap } from './backlog'
import { Coach } from './coach'
import { dateKey, getSprint, isRitual, newProject, productName, updateById, type Page, type Project, type Workspace } from './model'
import { navigation, pages, pageTitle, pageUrl } from './navigation'
import { Overview, Progress, type SaveProject } from './project'
import { workspaceService } from './service'
import { DocumentPage, RitualPage, Sprints } from './stages'
import { Brand, Landing } from './ui'
import './styles.css'

function readPage(): Page | null {
  const match = window.location.hash.match(/^#\/workspace(?:\/([^/]+))?\/?$/)
  if (!match) return null
  return pages.find(item => item.page === match[1])?.page ?? 'overview'
}

function App() {
  const [page, setPage] = useState(readPage)
  useEffect(() => {
    const navigate = () => { setPage(readPage()); window.scrollTo(0, 0) }
    window.addEventListener('hashchange', navigate)
    return () => window.removeEventListener('hashchange', navigate)
  }, [])

  return page ? <WorkspaceApp page={page} /> : <Landing />
}

function WorkspaceApp({ page }: { page: Page }) {
  const [workspace, setWorkspace] = useState<Workspace | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [notice, setNotice] = useState('')
  const [saveError, setSaveError] = useState('')
  const saving = useRef(false)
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

  async function commit(change: (current: Workspace) => Workspace) {
    if (!state.current || saving.current) return false
    saving.current = true
    setNotice('Сохранение…'); setSaveError('')
    try {
      const next = change(state.current)
      await workspaceService.save(next)
      state.current = next
      setWorkspace(next)
      setNotice('Сохранено в браузере')
      return true
    } catch {
      setNotice('')
      setSaveError('Не удалось сохранить изменения. Проверьте локальное хранилище браузера и попробуйте ещё раз.')
      return false
    } finally { saving.current = false }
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
  const create = async (name: string, description: string) => {
    const item = newProject(name, description)
    return commit(current => ({ ...current, projects: updateById(current.projects, item), selectedId: item.id }))
  }
  const switchProject = (id: string) => void commit(current => ({ ...current, selectedId: id }))

  return <Desk key={project.id} {...{ project, page, save, create, switchProject, notice, saveError }} allProjects={workspace.projects} />
}

function Desk({ project, page, save, switchProject, allProjects, create, notice, saveError }: {
  project: Project; page: Page; save: SaveProject; switchProject: (id: string) => void; allProjects: Project[]
  create: (name: string, description: string) => Promise<boolean>; notice: string; saveError: string
}) {
  const [coachOpen, setCoachOpen] = useState(() => !window.matchMedia('(max-width: 1050px)').matches)
  const [mobileNav, setMobileNav] = useState(false)
  const [date, setDate] = useState(dateKey)
  const [agentTask, setAgentTask] = useState('')
  const [revision, setRevision] = useState(0)
  const mainRef = useRef<HTMLDivElement>(null)
  const sprint = getSprint(project)
  const group = navigation.find(item => item.links.some(link => link.page === page))

  useEffect(() => { mainRef.current?.scrollTo(0, 0) }, [page])

  const content = () => {
    switch (page) {
      case 'overview': return <Overview {...{ project, save, switchProject, allProjects, create }} />
      case 'progress': return <Progress project={project} />
      case 'stories': return <TaskMap project={project} save={save} />
      case 'backlog': return <Backlog project={project} save={save} />
      case 'sprints': return <Sprints {...{ project, save, agentTask, setAgentTask, revision }} openCoach={() => setCoachOpen(true)} />
      case 'daily':
      case 'demo':
      case 'retro': return <RitualPage {...{ project, page, date, setDate, revision, save }} />
      default: return <DocumentPage key={revision} {...{ project, page, save }} />
    }
  }

  return <div className="desk" data-coach={coachOpen} onKeyDown={event => {
    if (event.key === 'Escape') { setMobileNav(false); setCoachOpen(false) }
  }}>
    <a className="skip" href="#work-content" onClick={event => {
      event.preventDefault()
      document.getElementById('work-content')?.focus()
    }}>К рабочей области</a>
    {mobileNav && <button className="scrim" onClick={() => setMobileNav(false)} aria-label="Закрыть навигацию" />}
    <aside className="sidebar" data-open={mobileNav}>
      <div className="side-head"><a href="#"><Brand /></a>
        <button className="icon-button mobile-only" aria-label="Закрыть навигацию" onClick={() => setMobileNav(false)}><X size={17} /></button>
      </div>
      <a className="project-shortcut" href={pageUrl('overview')} onClick={() => setMobileNav(false)}>
        <span className="project-initial">{project.name.charAt(0).toUpperCase()}</span>
        <span><strong>{project.name}</strong><small>{project.example ? 'Учебный проект' : 'Рабочее пространство'}</small></span><ChevronRight size={14} aria-hidden="true" />
      </a>
      <nav aria-label="Этапы проекта">{navigation.map(item => <section key={item.name} className="nav-group">
        <h2>{item.name}</h2>
        {item.links.map(link => <a key={link.page} href={pageUrl(link.page)} onClick={() => setMobileNav(false)} aria-current={link.page === page ? 'page' : undefined}>
          <link.icon size={16} aria-hidden="true" />{link.title}
        </a>)}
      </section>)}</nav>
      <footer className="side-foot"><a href="#">Главная <ArrowUpRight size={14} aria-hidden="true" /></a></footer>
    </aside>
    <div className="workspace-main">
      <header className="workspace-bar">
        <div className="breadcrumbs">
          <button className="icon-button mobile-only" onClick={() => setMobileNav(true)} aria-label="Открыть навигацию"><Menu size={18} /></button>
          <a href={pageUrl('overview')}>{group?.name}</a><ChevronRight size={14} aria-hidden="true" /><strong>{pageTitle(page)}</strong>
        </div>
        <div className="bar-actions">
          <span className="save-notice" role="status">{notice && <><Check size={14} />{notice}</>}</span>
          <button type="button" className="button coach-toggle" aria-expanded={coachOpen} aria-controls="coach-panel" onClick={() => setCoachOpen(open => !open)}>
            <BrainCircuit size={16} /> <span>ИИ-тренер</span>
          </button>
        </div>
      </header>
      <div className="work-scroll" ref={mainRef}>
        <main className="work-content" id="work-content" tabIndex={-1}>
          {project.example && <p className="demo-label"><span className="channel-dot" /> Демонстрация · учебные данные</p>}
          {saveError && <p className="alert" role="alert">{saveError}</p>}
          <div className="page-content" key={page}>{content()}</div>
        </main>
      </div>
    </div>
    <aside className="coach-panel" id="coach-panel" aria-label="ИИ-тренер" hidden={!coachOpen}>
      <Coach key={[page, isRitual(page) || page === 'sprints' ? sprint?.id : '', page === 'daily' ? date : '', page === 'sprints' ? agentTask : ''].join(':')}
        {...{ project, page, date, agentTask, save }} close={() => setCoachOpen(false)} refresh={() => setRevision(value => value + 1)} />
    </aside>
  </div>
}

document.title = productName
createRoot(document.getElementById('root')!).render(<App />)
