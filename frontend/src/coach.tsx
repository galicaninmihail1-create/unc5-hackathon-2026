import { ArrowDownRight, ArrowRight, ArrowUp, Check, FileText, MessageSquare, Pencil, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { applyMentorDraft, guidance } from './mentor'
import { newId, sections, updateById, type Fields, type MentorDraft, type MentorTurn, type Page, type Project } from './model'
import { pageComplete, pageTitle, projectMentor, stages } from './navigation'
import type { SaveProject } from './project'
import { workspaceService } from './service'
import { agentLabels, tidy } from './stages'
import { Drawer, Field } from './ui'

function artifactPage(turn: MentorTurn): Page {
  return turn.draft?.kind === 'profile' ? 'overview' : turn.page
}

export function Mentor({ project, date, agentTask, save, openMaterial, startStage }: {
  project: Project; date: string; agentTask: string; save: SaveProject
  openMaterial: (page: Page) => void; startStage: (page: Page) => void
}) {
  const { stage, turns } = projectMentor(project)
  const [input, setInput] = useState('')
  const [pending, setPending] = useState('')
  const [error, setError] = useState('')
  const [revision, setRevision] = useState<{ turnId: string; draft: MentorDraft }>()
  const [draftId, openDraft] = useState('')
  const composer = useRef<HTMLTextAreaElement>(null)
  const scroll = useRef<HTMLDivElement>(null)
  const draftTurn = turns.find(turn => turn.id === draftId)
  const revisingTurn = turns.find(turn => turn.id === revision?.turnId)
  const stageTurns = turns.some(turn => turn.page === stage)
  const guide = guidance[stage]
  const action = stage === 'sprints' && agentTask ? 'Подготовить инструкцию для задачи' :
    !stageTurns && (stage !== 'idea' || project.documents.idea.audience) ? guide.action : undefined

  useEffect(() => {
    if (scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight
  }, [turns.length, stage, pending])

  async function send(question: string) {
    const text = question.trim()
    if (!text || pending) return
    const page = revisingTurn?.page ?? stage
    setPending(text); setError('')
    try {
      const reply = await workspaceService.ask({ project, page, date, question: text, agentTaskId: agentTask, revise: revision?.draft })
      const id = reply.id
      const turn: MentorTurn = { id, page, question: text, text: reply.text, draft: reply.suggestion, revises: revisingTurn?.id }
      const { id: originalId } = revisingTurn ?? {}
      const saved = await save(current => {
        const mentor = projectMentor(current)
        return {
          ...current, mentor: { ...mentor, turns: [
            ...mentor.turns.map(item => item.id === originalId && turn.draft ? { ...item, replacedBy: id } : item), turn,
          ] },
        }
      })
      if (saved) {
        setInput('')
        if (turn.draft || !revisingTurn) setRevision(undefined)
      } else setInput(text)
    } catch (error) {
      setError(error instanceof Error ? error.message : 'Наставник временно недоступен. Повторите запрос.')
      setInput(text)
    } finally { setPending('') }
  }

  return <section className="mentor" aria-label="Диалог с наставником">
    <div className="dialog-scroll" ref={scroll}>
      <div className={'dialog-column' + (!turns.length ? ' dialog-empty' : '')}>
        {turns.length > 0 && <div className="dialog-history">{turns.map(turn => {
          const saved = project.advice.find(item => item.id === turn.adviceId)
          const next = stages[stages.indexOf(turn.page) + 1]
          const canAdvance = Boolean(saved && next && stage === turn.page && stages.includes(turn.page) && pageComplete(project, stage) && turn.draft?.kind !== 'profile')
          return <div key={turn.id} className="exchange">
            <div className="student-turn"><p>{turn.question}</p></div>
            <article className="mentor-turn">
              <span className="mentor-mark"><ArrowDownRight size={17} aria-hidden="true" /></span>
              <div className="turn-content">
                <div className="turn-heading"><strong>Наставник</strong><span>{pageTitle(turn.page)}{turn.revises && ' · Доработка'}</span></div>
                <p>{saved?.text ?? turn.text}</p>
                {turn.draft && <div className="artifact-card">
                  <FileText size={17} aria-hidden="true" />
                  <div><strong>{pageTitle(artifactPage(turn))}</strong><span>{saved ? 'Сохранено в проекте' : turn.replacedBy ? 'Есть новая версия' : 'Черновик для проверки'}</span></div>
                  <button className="button" type="button" onClick={() => saved ? openMaterial(artifactPage(turn)) : openDraft(turn.id)}>
                    {saved ? 'Открыть материал' : turn.replacedBy ? 'Предыдущая версия' : 'Открыть черновик'}
                  </button>
                </div>}
                {!turn.draft && <button className="text-link" type="button" onClick={() => openMaterial(turn.page)}>Открыть материал <ArrowRight size={14} /></button>}
                {canAdvance && <div className="move-forward">
                  <p>{pageTitle(next)} — следующий шаг. {guidance[next].goal}</p>
                  <button className="button" type="button" disabled={Boolean(pending)} onClick={() => startStage(next)}>Перейти к следующему этапу <ArrowRight size={15} /></button>
                </div>}
              </div>
            </article>
          </div>
        })}</div>}
        {!stageTurns && <div className="mentor-intro">
          <span className="step-label"><ArrowDownRight size={17} aria-hidden="true" />{pageTitle(stage)}</span>
          <h1>{stage === 'idea' && project.documents.idea.problem && !project.documents.idea.audience
            ? 'Кто сталкивается с этой проблемой?' : guide.question}</h1>
          <p>{guide.goal}</p>
        </div>}
        {pending && <div className="exchange" aria-busy="true">
          <div className="student-turn"><p>{pending}</p></div>
          <p className="pending-turn" role="status">Наставник готовит ответ…</p>
        </div>}
      </div>
    </div>
    <div className="mentor-composer">
      <div className="dialog-column">
        <div className="conversation-actions">
          {action && !revision &&
            <button type="button" className="button" disabled={Boolean(pending)} onClick={() => void send(action)}>{action} <ArrowRight size={15} /></button>}
          <button type="button" className="text-link" onClick={() => openMaterial(stage)}><FileText size={15} /> Материалы этапа</button>
        </div>
        {revisingTurn && <div className="revision-note"><Pencil size={15} /> Доработка · {pageTitle(artifactPage(revisingTurn))}
          <button type="button" className="icon-button" aria-label="Отменить доработку" onClick={() => setRevision(undefined)}><X size={15} /></button>
        </div>}
        {error && <p className="alert" role="alert">{error}</p>}
        <form className="composer" onSubmit={event => { event.preventDefault(); void send(input) }}>
          <label className="sr-only" htmlFor="mentor-input">Сообщение наставнику</label>
          <textarea id="mentor-input" ref={composer} value={input} onChange={event => setInput(event.target.value)} maxLength={1000} rows={2}
            placeholder={revisingTurn ? 'Например: «Замени: …» или «Сократи»' : 'Напишите наставнику'}
            onKeyDown={event => {
              if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault()
                void send(input)
              }
            }} />
          <button className="send-button" type="submit" disabled={!input.trim() || Boolean(pending)} aria-label="Отправить сообщение"><ArrowUp size={19} /></button>
        </form>
        <p className="composer-meta">ИИ-наставник <span>·</span> Ответы через сервер</p>
      </div>
    </div>
    {draftTurn?.draft && <DraftEditor key={draftTurn.id} project={project} turn={draftTurn} save={save}
      close={() => openDraft('')} revise={draft => {
        openDraft(''); setRevision({ turnId: draftTurn.id, draft }); requestAnimationFrame(() => composer.current?.focus())
      }} />}
  </section>
}

function DraftEditor({ project, turn, save, close, revise }: {
  project: Project; turn: MentorTurn; save: SaveProject; close: () => void; revise: (draft: MentorDraft) => void
}) {
  const draft = turn.draft!
  const [text, setText] = useState(turn.text)
  const [fields, setFields] = useState(draft.fields)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const labels: Fields = draft.kind === 'agent' ? agentLabels :
    draft.kind === 'profile' ? { name: 'Название проекта', description: 'Описание проекта', memberName: 'Имя участника', memberRole: 'Роль' } :
      draft.kind === 'story' ? { text: 'Пользовательская история' } :
        draft.kind === 'backlog' ? { title: 'Название задачи', description: 'Описание', criteria: 'Критерии готовности' } :
          turn.page in sections ? sections[turn.page as keyof typeof sections].fields : {}
  const requiredKey = draft.kind === 'agent' ? 'prompt' : draft.kind === 'backlog' ? 'title' : draft.kind === 'story' ? 'text' : undefined

  async function submit() {
    const values = tidy(fields)
    if (!text.trim() || !Object.values(values).some(Boolean) || (requiredKey && !values[requiredKey])) {
      setError('Заполните рекомендацию и основное поле черновика.')
      return
    }
    const update = (current: Project) => applyMentorDraft(current, turn.page, draft, values)
    if (!update(project)) { setError('Связанный материал изменился. Откройте его и запросите новый черновик.'); return }
    const adviceId = newId()
    setSaving(true); setError('')
    try {
      const stored = await save(current => {
        const mentor = projectMentor(current)
        const original = mentor.turns.find(item => item.id === turn.id)
        const updated = update(current)
        if (!updated || original?.adviceId || original?.replacedBy) throw new Error('Черновик уже изменён.')
        return {
          ...updated,
          advice: updateById(updated.advice, { id: adviceId, page: artifactPage(turn), context: draft.target?.sprintId ?? '', text: text.trim(), question: turn.question }),
          mentor: { ...mentor, turns: updateById(mentor.turns, { ...turn, text: text.trim(), draft: { ...draft, fields: values }, adviceId }) },
        }
      })
      if (stored) close()
      else setError('Не удалось сохранить черновик. Введённые правки доступны для повторной попытки.')
    } finally { setSaving(false) }
  }

  return <Drawer title={pageTitle(artifactPage(turn))} label="Черновик наставника" close={close}>
    <form className="form-stack" onSubmit={event => { event.preventDefault(); void submit() }}>
      <p className="subtle">{turn.replacedBy ? 'Эта версия сохранена в истории. Для работы откройте новый черновик в диалоге.' :
        'Проверьте формулировки. При сохранении поля черновика обновят материал проекта.'}</p>
      <fieldset disabled={Boolean(turn.replacedBy) || saving} className="form-stack">
        <Field label="Рекомендация наставника" multiline required value={text} onChange={setText} />
        {Object.entries(fields).map(([key, value]) => <Field key={key} label={labels[key] ?? key}
          multiline={!(key === 'name' || key === 'memberName' || key === 'memberRole' || key === 'title')}
          required={key === requiredKey} value={value} onChange={next => setFields(current => ({ ...current, [key]: next }))} />)}
        {error && <p className="alert" role="alert">{error}</p>}
        {!turn.replacedBy && <div className="form-actions">
          <button className="button primary" type="submit"><Check size={16} /> Сохранить в проект</button>
          <button className="button" type="button" onClick={() => revise({ ...draft, fields: tidy(fields) })}><MessageSquare size={15} /> Попросить доработать</button>
        </div>}
      </fieldset>
    </form>
  </Drawer>
}
