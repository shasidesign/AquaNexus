interface SectionHeroProps {
  image: string
  alt: string
  eyebrow: string
  title: string
  description: string
}

export function SectionHero({ image, alt, eyebrow, title, description }: SectionHeroProps) {
  return (
    <div className="section-hero">
      <img src={image} alt={alt} loading="lazy" decoding="async" />
      <div className="section-hero-overlay">
        <span>{eyebrow}</span>
        <h2>{title}</h2>
        <p>{description}</p>
      </div>
    </div>
  )
}
