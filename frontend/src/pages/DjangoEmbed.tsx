/**
 * Transparent passthrough — embeds the existing Django page in an iframe.
 * Pages migrate from here to full React components one at a time.
 * This ensures ZERO regression during the transition.
 */
interface Props {
  djangoPath: string
  title: string
}

export function DjangoEmbed({ djangoPath, title }: Props) {
  return (
    <div className="flex flex-col h-full">
      <div className="shrink-0 px-4 py-2 border-b border-white/5 flex items-center justify-between">
        <span className="text-[10px] font-bold tracking-widest text-slate-500 uppercase">{title}</span>
        <a
          href={djangoPath}
          target="_blank"
          rel="noreferrer"
          className="text-[10px] text-blue-400 hover:text-blue-300 transition-colors"
        >
          Open full page ↗
        </a>
      </div>
      <iframe
        src={djangoPath}
        className="flex-1 w-full border-0"
        title={title}
      />
    </div>
  )
}
