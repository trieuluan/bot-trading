import { useSyncExternalStore } from 'react';
import {
  UNIFIED_PAIRS,
  type EnvFilter,
  type ShellPageId,
} from './shell-config';

const VALID_PAGES = new Set<ShellPageId>([
  'overview',
  'chart',
  'brain',
  'orders',
  'analytics',
  'strategies',
  'risk',
  'data',
  'system',
  'states',
  'login',
]);

const VALID_ENVS = new Set<EnvFilter>(['all', 'paper', 'demo', 'shadow']);

export interface ShellRouteState {
  page: ShellPageId;
  symbol: string;
  env: EnvFilter;
  legacyWorkspace?: string;
}

export function parseShellRoute(search = window.location.search): ShellRouteState {
  const params = new URLSearchParams(search);
  const rawPage = params.get('page') as ShellPageId | null;
  const page: ShellPageId = rawPage && VALID_PAGES.has(rawPage) ? rawPage : 'overview';

  const rawSymbol = params.get('symbol');
  const symbol =
    rawSymbol && UNIFIED_PAIRS.some((p) => p.symbol === rawSymbol)
      ? rawSymbol
      : 'NEAR_USDT';

  const rawEnvParam = params.get('env');
  const mappedEnv =
    rawEnvParam === 'futures'
      ? 'paper'
      : rawEnvParam === 'forex'
        ? 'demo'
        : (rawEnvParam as EnvFilter | null);
  const env: EnvFilter = mappedEnv && VALID_ENVS.has(mappedEnv) ? mappedEnv : 'all';

  const legacyWorkspace = params.get('workspace') ?? undefined;

  return { page, symbol, env, legacyWorkspace };
}

export function setShellRoute(
  update: Partial<ShellRouteState>,
  options: { replace?: boolean } = {},
) {
  const current = parseShellRoute();
  const next: ShellRouteState = {
    page: update.page ?? current.page,
    symbol: update.symbol ?? current.symbol,
    env: update.env ?? current.env,
    legacyWorkspace:
      'legacyWorkspace' in update ? update.legacyWorkspace : current.legacyWorkspace,
  };

  const params = new URLSearchParams(window.location.search);
  params.set('page', next.page);
  params.set('symbol', next.symbol);
  if (next.env === 'all') {
    params.delete('env');
  } else {
    params.set('env', next.env);
  }
  if (next.legacyWorkspace) {
    params.set('workspace', next.legacyWorkspace);
  } else {
    params.delete('workspace');
  }

  const query = params.toString();
  const nextUrl = `${window.location.pathname}?${query}${window.location.hash}`;

  if (window.location.search !== `?${query}`) {
    if (options.replace) {
      window.history.replaceState(null, '', nextUrl);
    } else {
      window.history.pushState(null, '', nextUrl);
    }
    window.dispatchEvent(new Event('app:shellroute'));
  }
}

function subscribe(onChange: () => void) {
  window.addEventListener('popstate', onChange);
  window.addEventListener('app:shellroute', onChange);
  return () => {
    window.removeEventListener('popstate', onChange);
    window.removeEventListener('app:shellroute', onChange);
  };
}

export function useShellRoute(): [ShellRouteState, typeof setShellRoute] {
  const search = useSyncExternalStore(subscribe, () => window.location.search);
  return [parseShellRoute(search), setShellRoute];
}
