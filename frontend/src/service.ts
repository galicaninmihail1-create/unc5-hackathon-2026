import { newProject, type Fields, type MentorDraft, type Page, type Project, type Workspace, type MentorTurn } from './model'

export type CoachRequest = { project: Project; page: Page; date: string; question: string; agentTaskId: string; revise?: MentorDraft }
export type CoachReply = { id: string; text: string; suggestion?: MentorDraft }
type Data = Record<string, unknown>
type Artifact = { data: Data; version: number }
type ServerProject = { id: string; name: string; description: string; team: { name: string; role: string }[] }
type ServerReply = { id: string; mode: string; message: string; base_version: number | null; advice: { summary: string; recommendations: string[]; questions: string[]; warnings: string[]; draft: Data | null } }
const mappings = {
  idea: { problem: 'problem', audience: 'target_audience', ideal: 'ideal_result', variants: 'solutions', advantages: 'advantages', disadvantages: 'disadvantages', chosen: 'selected_idea', value: 'value' },
  canvas: { problem: 'problem', audience: 'target_audience', solution: 'solution', value: 'value', goals: 'goals', resources: 'resources', constraints: 'constraints', risks: 'risks', success: 'success_criteria' },
} as const
type Supported = keyof typeof mappings
export const supportedDocument = (page: Page): page is Supported => page === 'idea' || page === 'canvas'
const listKeys = new Set(['solutions','advantages','disadvantages','goals','resources','constraints','risks','success_criteria'])
const modes: Record<Page,string> = { overview:'idea', idea:'idea', plan:'research_plan', research:'user_research', goals:'smarter', canvas:'canvas', stories:'story_map', backlog:'backlog', sprints:'sprint', daily:'daily', demo:'demo', retro:'retro', progress:'progress' }
function decode(page: Supported, data: Data): Fields {
  return Object.fromEntries(Object.entries(mappings[page]).map(([key, server]) => {
    const value = data[server]
    return [key, Array.isArray(value) ? value.join('\n') : typeof value === 'string' ? value : '']
  }))
}
function encode(page: Supported, fields: Fields, before: Artifact | undefined): Data {
  const data = { ...before?.data }
  const old = decode(page, data)
  for (const [key, server] of Object.entries(mappings[page])) {
    const value = fields[key] ?? ''
    if (value !== old[key]) data[server] = listKeys.has(server) ? value.split('\n').map(s => s.trim()).filter(Boolean) : value
  }
  return data
}
class ApiError extends Error { constructor(public status: number, message: string) { super(message) } }
async function api<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await fetch('/api/v1' + path, { method, headers: body === undefined ? undefined : { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) })
  if (!response.ok) {
    const payload = await response.json().catch(() => null)
    throw new ApiError(response.status, payload?.error?.message || 'Ошибка API: ' + response.status)
  }
  return response.json() as Promise<T>
}
const root = (id: string) => '/projects/' + encodeURIComponent(id)
const cache = new Map<string, Partial<Record<Supported, Artifact>>>()
async function artifact(id: string, page: Supported): Promise<Artifact | undefined> {
  try { return await api<Artifact>(root(id) + '/artifacts/' + page) }
  catch (error) { if (error instanceof ApiError && error.status === 404) return undefined; throw error }
}
function turn(reply: ServerReply): MentorTurn {
  const page = (Object.keys(modes) as Page[]).find(p => p !== 'overview' && modes[p] === reply.mode) ?? 'idea'
  const a = reply.advice
  const text = [a.summary, ...a.recommendations, ...a.questions, ...a.warnings].join('\n\n')
  const draft: MentorDraft | undefined = supportedDocument(page) && a.draft && reply.base_version !== null
    ? { kind:'fields', fields:decode(page,a.draft), serverVersion:reply.base_version, serverData:a.draft } : undefined
  return { id:reply.id, page, question:reply.message, text, draft }
}
async function loadProject(p: ServerProject): Promise<Project> {
  const [idea, canvas, history] = await Promise.all([artifact(p.id,'idea'),artifact(p.id,'canvas'),api<ServerReply[]>(root(p.id)+'/coach')])
  cache.set(p.id,{idea,canvas})
  return { ...newProject(p.name,p.description), id:p.id, members:p.team.map(m=>({...m,id:m.name})), documents:{idea:decode('idea',idea?.data ?? {}),canvas:decode('canvas',canvas?.data ?? {}),plan:{},research:{},goals:{}}, mentor:{stage:'idea',turns:history.map(turn)} }
}
const equal = (a: unknown,b: unknown) => JSON.stringify(a) === JSON.stringify(b)
function profile(p: Project) { return {name:p.name,description:p.description,team:p.members.map(({name,role})=>({name,role}))} }
export const workspaceService = {
  async load(): Promise<Workspace> {
    const projects: Project[] = []
    for (let offset=0;;offset+=100) {
      const batch = await api<ServerProject[]>('/projects?limit=100&offset='+offset)
      projects.push(...await Promise.all(batch.map(loadProject)))
      if (batch.length<100) break
    }
    let selected = ''
    try { selected = localStorage.getItem('sprintmind.selectedProject') ?? '' } catch { /* optional UI preference */ }
    return {version:1,projects,selectedId:projects.find(p=>p.id===selected)?.id ?? projects[0]?.id ?? ''}
  },
  async save(next: Workspace, previous: Workspace): Promise<Workspace> {
    const projects: Project[] = []
    let selectedId = next.selectedId
    for (const p of next.projects) {
      const old = previous.projects.find(item=>item.id===p.id)
      if (!old) {
        if (p.example) throw new Error('Учебный проект недоступен в серверном режиме.')
        const created = await api<ServerProject>('/projects','POST',profile(p))
        if (selectedId===p.id) selectedId=created.id
        cache.set(created.id,{})
        projects.push({...p,id:created.id,members:created.team.map(m=>({...m,id:m.name}))})
        continue
      }
      if (!equal([p.activities,p.stories,p.tasks,p.sprints,p.activeSprintId,p.documents.plan,p.documents.research,p.documents.goals],[old.activities,old.stories,old.tasks,old.sprints,old.activeSprintId,old.documents.plan,old.documents.research,old.documents.goals])) throw new Error('Этот раздел пока не подключён к серверу.')
      const changed = (['idea','canvas'] as const).filter(page=>!equal(p.documents[page],old.documents[page]))
      const applied = p.mentor?.turns.find(t=>t.adviceId && !old.mentor?.turns.find(o=>o.id===t.id)?.adviceId)
      if (applied && supportedDocument(applied.page) && !changed.includes(applied.page)) changed.push(applied.page)
      const profileChanged = !equal(profile(p),profile(old))
      if (changed.length + Number(profileChanged)>1) throw new Error('Сохраняйте по одному материалу за раз.')
      let updated = p
      if (profileChanged) {
        const saved = await api<ServerProject>(root(p.id),'PATCH',profile(p))
        updated={...p,name:saved.name,description:saved.description,members:saved.team.map(m=>({...m,id:m.name}))}
      }
      for (const page of changed) {
        const entries=cache.get(p.id) ?? {}
        const before=entries[page]
        const draft=applied?.page===page ? applied.draft : undefined
        const base=draft?.serverVersion
        const source=base===undefined ? before : {version:base,data:draft?.serverData ?? {}}
        try {
          const saved=await api<Artifact>(root(p.id)+'/artifacts/'+page,'PUT',{data:encode(page,p.documents[page],source),expected_version:base ?? before?.version ?? 0})
          entries[page]=saved; cache.set(p.id,entries)
          updated={...updated,documents:{...updated.documents,[page]:decode(page,saved.data)}}
        } catch(error) {
          if(error instanceof ApiError && error.status===409) {
            const latest=await artifact(p.id,page)
            throw new Error('Конфликт версий. Ваши правки не сохранены. Актуальный материал: '+JSON.stringify(latest?.data ?? {})+'. Обновите страницу для повторного редактирования.')
          }
          throw error
        }
      }
      projects.push(updated)
    }
    try { localStorage.setItem('sprintmind.selectedProject',selectedId) } catch { /* optional UI preference */ }
    return {...next,projects,selectedId}
  },
  async ask(request: CoachRequest): Promise<CoachReply> {
    const message=request.revise ? request.question+'\nЧерновик для доработки: '+JSON.stringify(request.revise.fields) : request.question
    const reply=turn(await api<ServerReply>(root(request.project.id)+'/coach','POST',{mode:modes[request.page],message}))
    return {id:reply.id,text:reply.text,suggestion:request.page===reply.page ? reply.draft : undefined}
  },
}
