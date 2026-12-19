import './ForecastingVisual.css'

export default function ForecastingVisual() {
  return (
    <div className="forecasting-visual">
      <img
        src="/images/forecasting-banner.png"
        alt="Smart aquaculture forecasting"
        loading="lazy"
        decoding="async"
      />
      <div className="forecasting-overlay">
        <span>Predictive Intelligence</span>
        <h2>Forecasting the Future of Your Pond</h2>
        <p>Rolling-origin forecasts across 1h, 6h, and 24h horizons with explicit quality states and split-conformal prediction intervals.</p>
      </div>
    </div>
  )
}
