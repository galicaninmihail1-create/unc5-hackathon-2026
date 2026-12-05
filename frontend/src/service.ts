import { completion, getSprint, isRitual, type Fields, type MentorDraft, type Page, type Project, type Workspace } from './model'

export type CoachRequest = {
  project: Project; page: Page; date: string; question: string; agentTaskId: string
  revise?: MentorDraft
}
export type CoachReply = { text: string; suggestion?: MentorDraft }

// Временный интерфейс фронтенда. HTTP-модели будут определены согласованным API.
export interface WorkspaceService {
  load(): Promise<Workspace>
  save(workspace: Workspace): Promise<void>
  ask(request: CoachRequest): Promise<CoachReply>
}

export const storageKey = 'sprintmind.workspace.v1'

export const workspaceService: WorkspaceService = {
  async load() {
    const raw = localStorage.getItem(storageKey)
    if (!raw) return { version: 1, projects: [], selectedId: '' }
    const value = JSON.parse(raw) as Workspace
    if (value?.version !== 1 || !Array.isArray(value.projects)) {
      throw new Error('Не удалось прочитать сохранённое рабочее пространство.')
    }
    const selected = value.projects.find(project => project.id === value.selectedId) ?? value.projects[0]
    return { ...value, selectedId: selected?.id ?? '' }
  },
  async save(workspace) {
    localStorage.setItem(storageKey, JSON.stringify(workspace))
  },
  async ask(request) {
    if (!request.question.trim()) throw new Error('Введите вопрос для тренера.')
    await new Promise(resolve => setTimeout(resolve, 350))
    if (request.revise) return reviseDraft(request.revise, request.question.trim())
    return draftReply(request)
  },
}

function reviseDraft(draft: MentorDraft, instruction: string): CoachReply {
  const [first, ...others] = Object.keys(draft.fields)
  const key = others.includes('chosen') ? 'chosen' : first
  if (!key) return { text: 'Уточните, какую формулировку нужно подготовить.' }
  const current = draft.fields[key]
  const shorten = /^(сократ|короч|кратче)/i.test(instruction)
  const compact = current.split(/\n|(?<=[.!?])\s+/).find(Boolean) ?? current
  const next = shorten ? compact : instruction.replace(/^(замени[^:]*|добавь[^:]*)\s*:\s*/i, '').trim()
  if (!next || next === current) return { text: 'Укажите точную формулировку для правки или измените поле вручную.' }
  const value = /^добавь[^:]*:/i.test(instruction) ? current + '\n' + next : next
  return {
    text: 'Обновил первое смысловое поле черновика. Сравните с предыдущей версией и проверьте, остались ли важные детали.',
    suggestion: { ...draft, fields: { ...draft.fields, [key]: value } },
  }
}

function draftReply({ project, page, date, agentTaskId, question }: CoachRequest): CoachReply {
  const profile = /^(название|описание|участник)\s*:\s*(.+)$/is.exec(question)
  if (profile) {
    const [, label, value] = profile
    const fields: Fields = {}
    if (/^название$/i.test(label)) fields.name = value.slice(0, 140)
    else if (/^описание$/i.test(label)) fields.description = value
    else Object.assign(fields, { memberName: value.slice(0, 140), memberRole: '' })
    return { text: 'Подготовил изменение для раздела «Описание и команда». Проверьте его перед сохранением.', suggestion: { kind: 'profile', fields } }
  }
  const { idea, plan, research, goals, canvas } = project.documents
  const sprint = getSprint(project)
  const status = completion(project.tasks)
  const sprintTasks = project.tasks.filter(task => sprint?.taskIds.includes(task.id))
  const choice = (text: string, fields: Fields): CoachReply => ({
    text, suggestion: { kind: 'fields', fields, target: isRitual(page) ? { sprintId: sprint?.id, date } : undefined },
  })

  switch (page) {
    case 'idea':
      if (!idea.problem) return choice('Я записал вашу формулировку как рабочую гипотезу. Вспомните конкретный эпизод: кто столкнулся с проблемой и что пытался сделать? Уточните это в черновике перед сохранением.', {
        problem: question, audience: '',
      })
      if (!idea.audience) return choice('Проверьте, что описали людей с общим опытом, которых можно пригласить на интервью. После сохранения расскажите, какое решение хотите проверить первым.', {
        audience: question, ideal: 'Опишите, что пользователь сможет сделать, если проблема решена.',
      })
      return choice(`Для «${idea.audience}» сначала опишите полезный результат и проверьте его без разработки. Так команда сможет отличить проблему от выбранного способа её решить.`, {
        ideal: idea.ideal || `Пользователь решает проблему «${idea.problem}» доступным ему способом и может проверить результат.`,
        variants: idea.variants || '1. Упростить существующий процесс.\n2. Проверить новый процесс вручную.\n3. Собрать прототип одного критичного шага.',
        tradeoffs: idea.tradeoffs || 'Текущий процесс проще менять, но он сохраняет часть ограничений. Ручной пилот даёт наблюдения. Прототип проще показать, но его ещё предстоит проверить.',
        chosen: idea.chosen || question,
      })
    case 'plan':
      if (!idea.problem) return { text: 'Что известно о проблеме? Сохраните её в разделе «Идея и ИКР», чтобы привязать гипотезу к конкретной ситуации.' }
      return choice('Интервью о последнем опыте покажет фактические действия. Критерий проверки полезно записать до сбора ответов.', {
        objective: plan.objective || `Проверить, когда возникает проблема «${idea.problem}».`,
        hypotheses: plan.hypotheses || `Пользователи сталкиваются с ситуацией «${idea.problem}» и уже пробуют её обойти.`,
        audience: plan.audience || idea.audience || 'Уточнить, кто недавно столкнулся с проблемой.',
        methods: plan.methods || 'Полуструктурированное интервью и проверка одного сценария на прототипе.',
        plan: plan.plan || 'Найти участников → провести интервью → сгруппировать наблюдения → проверить гипотезу.',
        criteria: plan.criteria || 'Заранее согласовать порог повторяемости. Записывать подтверждающие и опровергающие примеры.',
      })
    case 'research':
      if (/^(наблюдения|заметки|результаты)\s*:/i.test(question)) return choice('Сохраним ваши заметки как наблюдения. Прежде чем делать вывод, выделите, что повторялось, и проверьте, есть ли исключения.', {
        findings: question.slice(question.indexOf(':') + 1).trim(),
      })
      if (!research.findings || /^(состав|подготов|предлож|сгенер).*вопрос/i.test(question)) return choice('После интервью добавьте наблюдения. Вопросы о конкретном прошлом опыте дают материал для проверки гипотезы.', {
        interview: research.interview || `Вспомните последний раз, когда возникла ситуация ${idea.problem || 'из исследования'}. Что вы сделали? Где потеряли время?`,
        survey: research.survey || 'Как часто возникала проблема за последний месяц? Каким способом вы её решали?',
        guidance: research.guidance || 'Спрашивайте о недавних действиях. Уточняйте детали и записывайте наблюдения без персональных данных.',
      })
      return choice('Сгруппируйте повторяющиеся наблюдения и сравните их с критериями гипотезы. Привяжите каждый вывод к исходным заметкам.', {
        needs: research.needs || `Проверьте потребности по сохранённой записи: ${research.findings}`,
        conclusions: research.conclusions || `Сопоставить наблюдения с критерием: ${plan.criteria || 'согласовать критерий в плане исследования'}. Отдельно записать исключения.`,
      })
    case 'goals': {
      const initial = goals.initial || idea.chosen || project.description
      if (!initial) return { text: 'Какого результата должна достичь команда? Сохраните первоначальную цель или выбранную идею для разбора.' }
      return choice('Измеримый результат позволит команде проверить цель на Demo. Укажите порог успеха и момент пересмотра.', {
        review: `S — уточнить результат «${initial}».\nM — определить измеримый порог.\nA — проверить ресурсы команды.\nR — связать с потребностью: ${research.needs || 'уточнить по исследованию'}.\nT — назначить срок.\nE — выбрать способ проверки.\nR — определить, когда пересматривать цель.`,
        agreed: goals.agreed || `До [дата] проверить результат «${initial}» на [аудитория] по порогу [критерий успеха].`,
        revision: goals.revision || 'На Demo сравнить фактический результат с порогом и уточнить цель по итогам обратной связи.',
      })
    }
    case 'canvas': {
      const values = {
        problem: idea.problem, audience: idea.audience, solution: idea.chosen, value: research.needs || idea.ideal,
        goals: goals.agreed, resources: '', constraints: '', risks: '', success: goals.agreed || plan.criteria,
      }
      const fields = Object.fromEntries(Object.entries(values).filter(([key, value]) => value && !canvas[key]))
      const empty = Object.keys(values).filter(key => !canvas[key] && !fields[key]).length
      const summary = empty ? `Разделов без исходных данных после автозаполнения: ${empty}. Проверьте согласованность проблемы, решения и измеримого критерия успеха.` :
        'Сравните ценность с результатами исследования, а критерии успеха со SMARTER-целью. Проверьте, как риски влияют на показ.'
      if (Object.keys(fields).length) return choice(summary, fields)
      return canvas.value ? choice(summary, { value: canvas.value, risks: canvas.risks ?? '' }) : { text: summary }
    }
    case 'stories': {
      const activity = project.activities[0]
      if (!activity) return { text: 'Добавьте первое действие пользователя. Опишите наблюдаемое действие, которое приближает его к нужному результату.' }
      return {
        text: `Начните с действия «${activity.title}». Проверьте историю по цели «${goals.agreed || idea.chosen || 'согласовать цель'}».`,
        suggestion: { kind: 'story', target: { activityId: activity.id }, fields: {
          text: `Как ${idea.audience || 'пользователь'}, я хочу выполнить действие «${activity.title}», чтобы ${research.needs || idea.ideal || 'достичь ожидаемого результата'}.`,
        } },
      }
    }
    case 'backlog': {
      const story = project.stories.find(item => !project.tasks.some(task => task.storyId === item.id))
      if (!story && !goals.agreed) return { text: 'Создайте пользовательскую историю или согласуйте измеримую цель перед генерацией задач. Приоритет зависит от вклада в цель.' }
      return {
        text: 'Приоритет отдайте задаче, которая снимает главный риск или открывает проверку пользовательского сценария.',
        suggestion: { kind: 'backlog', target: { storyId: story?.id }, fields: {
          title: story ? `Реализовать шаг «${project.activities.find(item => item.id === story.activityId)?.title || 'Сценарий'}»` : 'Проверить достижение цели на прототипе',
          description: story?.text || goals.agreed,
          criteria: `Зафиксировать ожидаемый и фактический результат. ${goals.agreed || 'Проверить, достиг ли пользователь результата истории.'}`,
        } },
      }
    }
    case 'sprints': {
      const task = sprintTasks.find(item => item.id === agentTaskId)
      if (!task) return { text: sprint
        ? `Цель спринта: ${sprint.goal}. Сначала возьмите задачи, от которых зависят остальные. Выберите задачу плана для подготовки инструкции агенту.`
        : 'Создайте спринт, определите ожидаемый результат и выберите задачи из бэклога.' }
      return {
        text: 'Задачу можно поручить агенту, если входные данные доступны и результат проверяется. Назначьте участника для проверки результата.',
        suggestion: { kind: 'agent', target: { sprintId: sprint?.id, taskId: task.id }, fields: {
          inputs: task.description || task.title, limits: 'Использовать предоставленные материалы. Отметить недостающие данные.',
          output: `Результат задачи «${task.title}» и список принятых допущений.`,
          checks: task.criteria || 'Участник команды воспроизводит результат и сверяет его с целью спринта.',
          prompt: `Выполни задачу «${task.title}». Контекст: ${sprint?.goal}. Входные данные: ${task.description || task.title}. Ограничение: используй предоставленные материалы. Результат: опиши решение и допущения. Проверка: ${task.criteria || 'укажи воспроизводимые шаги'}.`,
        } },
      }
    }
    case 'daily': {
      const note = sprint?.daily.find(item => item.date === date)?.fields
      if (!note) return { text: 'Сохраните отчёт Daily за выбранную дату. Для разбора нужны выполненная работа, планы и препятствия.' }
      return choice('На Daily полезно закончить конкретным следующим шагом и указать, кто за него отвечает.', {
        actions: note.blockers ? `Назначить ответственного и срок для препятствия «${note.blockers}». Проверить статус на следующем Daily.` :
          `Сверить план «${note.next || sprint?.goal}» с задачами спринта. Уточнить ближайший результат.`,
      })
    }
    case 'demo':
      if (!sprint) return { text: 'Выберите спринт, чтобы сравнить его цель с фактическими результатами.' }
      return choice('Сверьте каждое утверждение о готовности со своими данными проверки. На показе лучше пройти один сценарий целиком.', {
        comparison: `Цель: ${sprint.goal}\nЗафиксированный результат: ${sprint.demo.delivered || 'заполнить по итогам работы'}`,
        pending: sprintTasks.filter(task => task.status !== 'Выполнено').map(task => task.title).join('\n') || 'Сверить статус задач и результаты проверки перед показом.',
        script: 'Проблема → шаги пользователя → результат → вопросы и обратная связь.',
      })
    case 'retro':
      if (!sprint?.retro.issues) return { text: 'Запишите одну сложность спринта и конкретный эпизод. Это поможет отделить наблюдение от предположения о причине.' }
      return choice('Сравните возможную причину с отчётами Daily и обратной связью Demo. Сформулируйте действие, которое можно проверить в следующем спринте.', {
        causes: sprint.retro.causes || `Обсудить, что привело к проблеме «${sprint.retro.issues}» и на каком шаге её можно было заметить.`,
        actions: 'Выбрать одно изменение процесса, назначить ответственного и обсудить результат на следующем Retro.',
      })
    case 'progress':
    case 'overview': {
      const blockers = sprint?.daily.flatMap(record => record.fields.blockers ? [record.fields.blockers] : []) ?? []
      return {
        text: status.total ? `Выполнено задач: ${status.done} из ${status.total}. ${blockers.length ?
          `Разберите последнее препятствие: «${blockers.at(-1)}». Согласуйте владельца и шаг к устранению.` :
          status.remaining ? 'Сверьте оставшиеся задачи с целью спринта и начните с той, от которой зависят другие.' :
            'Сверьте выполненные задачи с критериями готовности и зафиксируйте результаты на Demo.'}` :
          'В бэклоге пока нет задач. Сформулируйте идею и цель, затем перенесите первую пользовательскую историю в бэклог.',
      }
    }
  }
}
