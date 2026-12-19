import type { ReactNode } from 'react'

const svgProps = {
  viewBox: '0 0 24 24',
  fill: 'none',
  stroke: 'currentColor',
  strokeWidth: 1.8,
  strokeLinecap: 'round' as const,
  strokeLinejoin: 'round' as const,
  'aria-hidden': true,
}

export function BrandMark() {
  return (
    <span className="brand-mark" aria-hidden="true">
      <svg {...svgProps}>
        <path d="M12 3.5c3.5 4.2 6.5 7.4 6.5 11A6.5 6.5 0 0 1 5.5 14.5c0-3.6 3-6.8 6.5-11Z" />
        <path d="M8.5 15.2c1.2 1.2 2.4 1.6 3.5 1.6 1.5 0 2.7-.7 3.5-1.6" />
      </svg>
    </span>
  )
}

export function KpiIcon({ label }: { label: string }): ReactNode {
  const key = label.toUpperCase()
  if (key.includes('FARM')) {
    return (
      <svg {...svgProps}>
        <path d="M3 10.5 12 4l9 6.5" />
        <path d="M5 10v9a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-9" />
      </svg>
    )
  }
  if (key.includes('HEALTHY')) {
    return (
      <svg {...svgProps}>
        <circle cx="12" cy="12" r="9" />
        <path d="m8.5 12.5 2.4 2.4 4.8-5.2" />
      </svg>
    )
  }
  if (key.includes('WARNING') || key.includes('CRITICAL') || key.includes('ALERT')) {
    return (
      <svg {...svgProps}>
        <path d="M10.3 4.8 2.8 18a2 2 0 0 0 1.7 3h15a2 2 0 0 0 1.7-3L13.7 4.8a2 2 0 0 0-3.4 0Z" />
        <path d="M12 9.5v4.5" />
        <circle cx="12" cy="17.2" r="0.6" fill="currentColor" />
      </svg>
    )
  }
  if (key.includes('SENSOR')) {
    return (
      <svg {...svgProps}>
        <circle cx="12" cy="12" r="2.2" />
        <path d="M7.5 16.5a6.4 6.4 0 0 1 0-9" />
        <path d="M16.5 7.5a6.4 6.4 0 0 1 0 9" />
      </svg>
    )
  }
  if (key.includes('NOTIFICATION')) {
    return (
      <svg {...svgProps}>
        <path d="M18 8a6 6 0 0 0-12 0c0 7-3 8-3 8h18s-3-1-3-8Z" />
        <path d="M10.3 20a1.9 1.9 0 0 0 3.4 0" />
      </svg>
    )
  }
  if (key.includes('POND')) {
    return (
      <svg {...svgProps}>
        <path d="m12 3 9 4.5-9 4.5-9-4.5Z" />
        <path d="m3 12 9 4.5 9-4.5" />
        <path d="m3 16.5 9 4.5 9-4.5" />
      </svg>
    )
  }
  return (
    <svg {...svgProps}>
      <path d="M12 3.5c3.5 4.2 6.5 7.4 6.5 11A6.5 6.5 0 0 1 5.5 14.5c0-3.6 3-6.8 6.5-11Z" />
    </svg>
  )
}

export function NavIcon({ id }: { id: string }): ReactNode {
  switch (id) {
    case 'overview':
      return (
        <svg {...svgProps}>
          <rect x="3" y="3" width="7" height="7" rx="1.5" />
          <rect x="14" y="3" width="7" height="5" rx="1.5" />
          <rect x="14" y="12" width="7" height="9" rx="1.5" />
          <rect x="3" y="14" width="7" height="7" rx="1.5" />
        </svg>
      )
    case 'farms':
      return (
        <svg {...svgProps}>
          <path d="M3 10.5 12 4l9 6.5" />
          <path d="M5 10v9a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-9" />
          <path d="M9 15c1.5-1 4.5-1 6 0" />
        </svg>
      )
    case 'analytics':
      return (
        <svg {...svgProps}>
          <path d="M4 19h16" />
          <path d="M6 15l4-4 3.5 3L19 7.5" />
          <circle cx="19" cy="7.5" r="1.5" />
        </svg>
      )
    case 'sensors':
      return (
        <svg {...svgProps}>
          <circle cx="12" cy="12" r="2.2" />
          <path d="M7.5 16.5a6.4 6.4 0 0 1 0-9" />
          <path d="M16.5 7.5a6.4 6.4 0 0 1 0 9" />
          <path d="M4.5 19.5a10.6 10.6 0 0 1 0-15" />
          <path d="M19.5 4.5a10.6 10.6 0 0 1 0 15" />
        </svg>
      )
    case 'alerts':
      return (
        <svg {...svgProps}>
          <path d="M10.3 4.8 2.8 18a2 2 0 0 0 1.7 3h15a2 2 0 0 0 1.7-3L13.7 4.8a2 2 0 0 0-3.4 0Z" />
          <path d="M12 9.5v4.5" />
          <circle cx="12" cy="17.2" r="0.6" fill="currentColor" />
        </svg>
      )
    case 'notifications':
      return (
        <svg {...svgProps}>
          <path d="M18 8a6 6 0 0 0-12 0c0 7-3 8-3 8h18s-3-1-3-8Z" />
          <path d="M10.3 20a1.9 1.9 0 0 0 3.4 0" />
        </svg>
      )
    default:
      return (
        <svg {...svgProps}>
          <circle cx="12" cy="12" r="3" />
          <path d="M19.4 15a1.6 1.6 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.6 1.6 0 0 0-1.8-.3 1.6 1.6 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.6 1.6 0 0 0-1-1.5 1.6 1.6 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.6 1.6 0 0 0 .3-1.8 1.6 1.6 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.6 1.6 0 0 0 1.5-1 1.6 1.6 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.6 1.6 0 0 0 1.8.3H9a1.6 1.6 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.6 1.6 0 0 0 1 1.5 1.6 1.6 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.6 1.6 0 0 0-.3 1.8V9a1.6 1.6 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.6 1.6 0 0 0-1.5 1Z" />
        </svg>
      )
  }
}
