export function coverageKey(workspace: string | undefined, symbol: string): string {
  return JSON.stringify([workspace, symbol]);
}

export function coverageSource(workspace: string | undefined, source: string): string {
  return workspace === 'exness_forex' ? 'Exness Demo' :
    workspace === 'exness_forex_live' ? 'Exness Live' : source;
}
