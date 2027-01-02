import { isTrainedElo, isTrainedXGBoost, promptSections } from '../api/strategies'
import type { AgentConfig, StrategyVersion } from '../api/strategies'

export const versionLabel = (version: StrategyVersion) => `v${version.version_number} — ${version.description}`

const cutoffFormat = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short', timeZone: 'UTC' })
const carryFormat = new Intl.NumberFormat(undefined, { style: 'percent', maximumFractionDigits: 4 })

export default function VersionSettings({ version, gameCount, saved = false }: { version: StrategyVersion; gameCount: number; saved?: boolean }) {
  if (isTrainedElo(version.config)) {
    const { cutoff, parameters } = version.config
    return <section className="version-settings statistical-version-settings" aria-label={saved ? 'Saved Elo version settings' : 'Selected version settings'}>
      <p>Version: <strong>{versionLabel(version)}</strong> <span className="badge">Trained</span></p>
      <dl>
        <div><dt>Data cutoff</dt><dd><time dateTime={cutoff}>{cutoffFormat.format(new Date(cutoff))} UTC</time></dd></div>
        <div><dt>Rating adjustment</dt><dd>Margin of victory</dd></div>
        <div><dt>K-factor / home advantage</dt><dd>{parameters.k} / {parameters.home_advantage} Elo points</dd></div>
        <div><dt>Season carryover</dt><dd>{carryFormat.format(parameters.carry)}</dd></div>
      </dl>
    </section>
  }
  if (isTrainedXGBoost(version.config)) {
    const { cutoff, metrics } = version.config
    return <section className="version-settings statistical-version-settings" aria-label={saved ? 'Saved XGBoost version settings' : 'Selected version settings'}>
      <p>Version: <strong>{versionLabel(version)}</strong> <span className="badge">Trained</span></p>
      <dl>
        <div><dt>Data cutoff</dt><dd><time dateTime={cutoff}>{cutoffFormat.format(new Date(cutoff))} UTC</time></dd></div>
        <div><dt>Test MAE</dt><dd>{metrics.test_mae.toFixed(2)} pts</dd></div>
      </dl>
    </section>
  }
  const config = version.config as Partial<AgentConfig>
  return <section className="version-settings" aria-label="Selected version settings">
    <p>Version: <strong>{versionLabel(version)}</strong></p>
    {config.model === undefined ? <p>Random baseline · No agent settings.</p> : <>
      <dl>
        <dt>Model</dt><dd>{config.model}</dd>
        <dt>Temperature</dt><dd>{config.temperature}</dd>
        <dt>Max searches per game</dt><dd>{config.max_searches_per_game}</dd>
        <dt>Max searches per run</dt><dd>{config.max_searches_per_run ?? `${(config.max_searches_per_game ?? 0) * gameCount} (derived from ${gameCount} selected games)`}</dd>
        <dt>Effective search ceiling for selected games</dt><dd>{Math.min((config.max_searches_per_game ?? 0) * gameCount, config.max_searches_per_run ?? Infinity)}</dd>
        <dt>Minimum confidence</dt><dd>{config.min_confidence}%</dd>
        <dt>Maximum AI steps</dt><dd>{config.max_iterations}</dd>
      </dl>
      <p>Provider quotas and global safety caps still apply.</p>
      <details><summary>Prediction prompt sections</summary>{promptSections.map(key => <section key={key}><h3>{key}</h3><p style={{ whiteSpace: 'pre-wrap' }}>{config.system_prompt?.[key]}</p></section>)}</details>
    </>}
  </section>
}
