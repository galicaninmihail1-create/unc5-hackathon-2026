import { ArrowDownRight, ArrowRight, Check, ChevronRight, Circle, CornerDownRight, Plus } from 'lucide-react'
import { useId, type FormEvent, type ReactNode } from 'react'
import { productName, type Fields } from './model'

export function Brand() {
  return <span className="brand"><svg aria-hidden="true" viewBox="0 0 32 32" width="30" height="30">
    <path d="M5 24 16 6h11L16 24H5Zm11 0 5 2 6-10" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round" />
  </svg>{productName}</span>
}

export function Header({ title, description, actions }: { title: string; description?: string; actions?: ReactNode }) {
  return <header className="page-heading">
    <div><h1>{title}</h1>{description && <p>{description}</p>}</div>
    {actions && <div className="actions">{actions}</div>}
  </header>
}

export function Empty({ title, description, action }: { title: string; description?: string; action?: ReactNode }) {
  return <div className="empty"><Circle aria-hidden="true" size={18} /><div>
    <strong>{title}</strong>{description && <p>{description}</p>}
  </div>{action}</div>
}

export function Save({ label = 'Сохранить' }: { label?: string }) {
  return <button className="button primary" type="submit"><Check size={16} aria-hidden="true" />{label}</button>
}

export function Add({ children, onClick }: { children: ReactNode; onClick: () => void }) {
  return <button className="button" type="button" onClick={onClick}><Plus size={16} aria-hidden="true" />{children}</button>
}

export function Field({ label, value, onChange, multiline = false, required = false, type = 'text', placeholder, min }: {
  label: string; value: string; onChange: (value: string) => void; multiline?: boolean
  required?: boolean; type?: 'text' | 'date'; placeholder?: string; min?: string
}) {
  const id = useId()
  const maxLength = multiline ? 6000 : 140
  return <div className="field"><label htmlFor={id}>{label}</label>
    {multiline
      ? <textarea id={id} value={value} onChange={event => {
        const { value } = event.target
        event.target.setCustomValidity(required && value && !value.trim() ? 'Введите текст.' : '')
        onChange(value)
      }} required={required} maxLength={maxLength} placeholder={placeholder} rows={3} />
      : <input id={id} value={value} onChange={event => onChange(event.target.value)} required={required} type={type} min={min} maxLength={maxLength} placeholder={placeholder}
        pattern={required && type === 'text' ? '.*\\S.*' : undefined} />}
  </div>
}

export function Select({ label, value, onChange, options, required }: {
  label: string; value: string; onChange: (value: string) => void
  options: { value: string; label: string }[]; required?: boolean
}) {
  const id = useId()
  return <div className="field"><label htmlFor={id}>{label}</label><select id={id} required={required} value={value} onChange={event => onChange(event.target.value)}>
    {options.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
  </select></div>
}

export const optionsOf = (items: readonly string[]) => items.map(value => ({ value, label: value }))

export function FieldsForm({ fields, values, onChange, onSubmit, canvas = false }: {
  fields: Fields; values: Fields; onChange: (values: Fields) => void; onSubmit: () => void; canvas?: boolean
}) {
  return <form className="form-stack" onSubmit={event => { event.preventDefault(); onSubmit() }}>
    <div className={canvas ? 'canvas-grid' : 'form-grid'}>
      {Object.entries(fields).map(([key, label]) => <Field key={key} label={label} multiline value={values[key] ?? ''}
        placeholder={canvas ? 'Заполните этот блок' : undefined}
        onChange={value => onChange({ ...values, [key]: value })} />)}
    </div>
    <div className="form-actions"><Save /></div>
  </form>
}

export function Form({ children, onSubmit, actions }: { children: ReactNode; onSubmit: () => void; actions?: ReactNode }) {
  const submit = (event: FormEvent<HTMLFormElement>) => { event.preventDefault(); onSubmit() }
  return <form className="editor form-stack" onSubmit={submit}>{children}
    <div className="form-actions"><Save />{actions}</div>
  </form>
}

export function Context({ children }: { children: ReactNode }) {
  return <details className="context"><summary><CornerDownRight aria-hidden="true" size={16} /> Материалы для этого этапа <ChevronRight className="context-arrow" aria-hidden="true" size={14} /></summary>
    <div>{children}</div>
  </details>
}

export function ProgressLine({ value, label }: { value: number | null; label: string }) {
  return <div className="progress-line"><span>{label}</span><strong>{value === null ? '—' : value + '%'}</strong>
    <progress max={100} value={value ?? 0} aria-label={label} />
  </div>
}

export function Landing() {
  return <main className="landing">
    <header className="landing-top"><a href="#" aria-label={productName}><Brand /></a><span>Тренажёр продуктовой разработки</span></header>
    <div className="landing-body">
      <section className="hero">
        <h1>Проведите идею<br />до демо</h1>
        <p>Пройдите путь от проверки проблемы до показа результата вместе с командой и ИИ-тренером.</p>
        <a href="#/workspace/overview" className="button primary">Начать работу <ArrowRight size={17} aria-hidden="true" /></a>
      </section>
      <section className="landing-preview" aria-label="Пример рабочего пространства">
        <div className="preview-heading"><span><span className="preview-dot" />Кампус без очередей</span><span>Учебный проект</span></div>
        <div className="preview-body">
          <div className="preview-label"><ArrowDownRight aria-hidden="true" size={17} /> User Story Map</div>
          <div className="preview-grid">
            <section><h2>Найти время</h2><p>Увидеть свободные интервалы</p><p>Выбрать лабораторию</p></section>
            <section><h2>Записаться</h2><p className="preview-focus">Подтвердить запись</p><p>Увидеть время и место</p></section>
            <section><h2>Подготовиться</h2><p>Узнать, что взять с собой</p></section>
          </div>
        </div>
        <div className="preview-bottom"><span>Идея</span><span>Исследование</span><span>Спринт</span><span>Demo</span></div>
      </section>
    </div>
  </main>
}
