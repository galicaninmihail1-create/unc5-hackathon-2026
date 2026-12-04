import { ArrowRight, Check, ChevronRight, Circle, CornerDownRight, Plus, X } from 'lucide-react'
import { useEffect, useId, useRef, type FormEvent, type ReactNode } from 'react'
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

export function Drawer({ title, label, close, children }: {
  title: string; label?: string; close: () => void; children: ReactNode
}) {
  const panel = useRef<HTMLDialogElement>(null)
  const titleId = useId()
  useEffect(() => { panel.current?.showModal() }, [])

  return <dialog ref={panel} className="artifact-drawer" aria-labelledby={titleId} onCancel={close}>
    <div className="drawer-heading">
      <div>{label && <p>{label}</p>}<h2 id={titleId}>{title}</h2></div>
      <button className="icon-button" type="button" aria-label="Закрыть панель" onClick={close}><X size={18} /></button>
    </div>
    <div className="drawer-content">{children}</div>
  </dialog>
}

export function Landing() {
  return <main className="landing">
    <header className="landing-top"><a href="#" aria-label={productName}><Brand /></a></header>
    <div className="landing-scene" aria-hidden="true">
      <svg className="liquid-form" viewBox="0 0 980 690" fill="none">
        <defs>
          <linearGradient id="glass-base" x1="152" y1="190" x2="796" y2="580" gradientUnits="userSpaceOnUse">
            <stop stopColor="#111"/><stop offset=".18" stopColor="#b4b4b4"/><stop offset=".31" stopColor="#252525"/>
            <stop offset=".52" stopColor="#080808"/><stop offset=".72" stopColor="#111"/><stop offset=".86" stopColor="#989898"/><stop offset="1" stopColor="#151515"/>
          </linearGradient>
          <linearGradient id="glass-rim" x1="223" y1="91" x2="770" y2="615" gradientUnits="userSpaceOnUse">
            <stop stopColor="white" stopOpacity=".85"/><stop offset=".29" stopColor="white" stopOpacity=".03"/>
            <stop offset=".56" stopColor="white" stopOpacity=".14"/><stop offset=".78" stopColor="white" stopOpacity=".64"/><stop offset="1" stopColor="white" stopOpacity=".02"/>
          </linearGradient>
          <linearGradient id="glass-light" x1="260" y1="140" x2="706" y2="568" gradientUnits="userSpaceOnUse">
            <stop stopColor="#fff"/><stop offset=".32" stopColor="#fff" stopOpacity=".08"/><stop offset=".66" stopColor="#fff" stopOpacity="0"/><stop offset="1" stopColor="#fff" stopOpacity=".86"/>
          </linearGradient>
          <filter id="glass-soft"><feGaussianBlur stdDeviation="9"/></filter>
          <filter id="glass-bloom"><feGaussianBlur stdDeviation="24"/></filter>
          <path id="glass-shell" fillRule="evenodd" d="M491 98c109-25 279-50 348 51 60 88-26 168-49 225-30 73 47 131-2 186-63 72-171 31-266 26-121-6-199 54-298 9-91-41-106-148-69-224 22-47 76-61 99-108 30-60 12-118 76-154 54-31 93 5 161-11Zm-6 69c-64 4-116-19-148 32-19 31 1 73-36 128-32 48-86 70-79 128 8 68 75 84 127 73 82-17 127-47 208-30 56 12 141 35 159 1 11-21-19-61-10-118 9-56 59-112 52-167-8-64-80-79-144-67-49 9-88 17-129 20Z"/>
          <clipPath id="glass-clip"><use href="#glass-shell" clipRule="evenodd"/></clipPath>
        </defs>
        <use href="#glass-shell" stroke="#bababa" strokeOpacity=".20" strokeWidth="24" filter="url(#glass-bloom)"/>
        <use href="#glass-shell" fill="url(#glass-base)" fillOpacity=".70" stroke="url(#glass-rim)" strokeWidth="1.5"/>
        <g clipPath="url(#glass-clip)">
          <path d="M166 500C108 298 283 304 280 175c-2-75 132-109 212-72 66 30 242-74 333 52" stroke="url(#glass-light)" strokeWidth="27" filter="url(#glass-soft)"/>
          <path d="M187 537c74 148 219 37 318 37 93 0 207 55 275-22 41-46-31-106-3-186 35-99 93-118 56-213" stroke="url(#glass-light)" strokeWidth="17" filter="url(#glass-soft)"/>
          <path d="M182 457c1-88 91-107 105-176 16-78-7-119 53-151 55-29 92-7 148-13 104-11 236-69 313 38m-568 398c94 83 187-11 282-6 87 4 200 59 241-10 34-57-33-97-2-184" stroke="url(#glass-rim)" strokeWidth="2" opacity=".8"/>
          <path d="M324 169c32-40 103-12 153-20 114-17 216-64 272 7m-478 363c94 45 148-57 277-35 47 8 112 39 159 19" stroke="url(#glass-rim)" strokeWidth="4" opacity=".4"/>
        </g>
      </svg>
    </div>
    <section className="hero">
      <h1>От идеи до продукта.<span>Вместе с ИИ-наставником.</span></h1>
      <p>Учитесь создавать продукты, создавая их.</p>
      <a href="#/workspace/mentor" className="button primary">Начать проект <ArrowRight size={17} aria-hidden="true" /></a>
    </section>
  </main>
}
