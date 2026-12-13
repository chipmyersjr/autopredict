import type { AgentConfig, Strategy, StrategyVersion } from '../../src/api/strategies'

// Deliberately use server-supplied identities other than the standard seed IDs.
export const basketballId = '40000000-0000-4000-8000-000000000013'
export const footballId = '40000000-0000-4000-8000-000000000012'
const timestamps = { created_at: '2026-12-12T00:00:00Z', updated_at: '2026-12-12T00:00:00Z' }
export const basketballStrategies: Strategy[] = [
  { ...timestamps, id: footballId, name: 'FootballAnalysisExpert', description: 'Football availability and matchup research', type: 'agent', config: { profile: 'FootballAnalysisExpert' }, is_active: true },
  { ...timestamps, id: 'random', name: 'Random Strategy', description: 'Random eligible spread', type: 'random', config: {}, is_active: true },
  { ...timestamps, id: basketballId, name: 'BasketballExpert', description: 'College basketball spread analysis from the server', type: 'agent', config: { profile: 'BasketballExpert' }, is_active: true },
]
export const basketballConfig: AgentConfig = {
  model: 'controlled-local-model', temperature: 0.2, max_searches_per_game: 3,
  max_searches_per_run: null, min_confidence: 0, max_iterations: 10,
  system_prompt: {
    role: 'You are an evidence-driven college basketball analyst. Be analytical, skeptical and balanced.',
    research: 'Prioritize player availability and rotation, opponent-adjusted efficiency and pace, then the most important matchup or context gap. Consider shooting, turnovers, rebounding, free throws, venue, rest and travel when supported by evidence. Adapt follow-up searches to remaining gaps and avoid duplicate queries.',
    evidence: 'Prefer verified, timely pregame facts and independent sources. Distinguish facts, opinions and assumptions; acknowledge conflicting or missing evidence.',
    prediction: 'Compare both supplied spread selections, not just the likely winner. Consider the saved spread and supplied prices; never replace them with a searched line.',
    confidence: 'Estimate a realistic probability of covering the saved spread conditional on a decisive outcome. Account for uncertain lineups, sample size, opponent quality and missing evidence; avoid unwarranted certainty.',
    reasoning: 'Explain the key supporting factors concisely, distinguishing evidence from assumptions.',
  },
  reflection_model: 'controlled-reflection-model', reflection_temperature: 0.2,
  reflection_prompt: 'Review saved evidence only',
  prompt_assembly_revision: 'sections-v1', probability_contract_revision: 'decisive-spread-v1',
}
export const basketballVersion = (n = 1): StrategyVersion => ({
  id: `90000000-0000-4000-8000-${String(n).padStart(12, '0')}`, strategy_id: basketballId,
  version_number: n, description: `Basketball configuration ${n}`, config: structuredClone(basketballConfig),
  parent_version_id: n > 1 ? '90000000-0000-4000-8000-000000000001' : null,
  reflection_id: null, created_at: timestamps.created_at,
})
export const footballVersion: StrategyVersion = {
  ...basketballVersion(), id: 'football-v1', strategy_id: footballId, description: 'Football baseline',
  config: { ...basketballConfig, system_prompt: { ...basketballConfig.system_prompt, role: 'Football analyst', research: 'Football injuries and matchups' } },
}
