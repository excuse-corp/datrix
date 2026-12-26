import { STORAGE_INTERFACE_STYLE_KEY } from '@/utils/constants/index';

export type InterfaceStyle = 'default' | 'industrial' | 'terminal' | 'dashboard' | 'slate' | 'slate-light';

export const DEFAULT_INTERFACE_STYLE: InterfaceStyle = 'slate-light';

export const INTERFACE_STYLES: InterfaceStyle[] = ['slate-light', 'slate', 'dashboard'];

export function isSlateStyle(style: InterfaceStyle): boolean {
  return style === 'slate';
}

export function isSlateLightStyle(style: InterfaceStyle): boolean {
  return style === 'slate-light';
}

export function isWorkbenchStyle(style: InterfaceStyle): boolean {
  return style === 'slate' || style === 'slate-light';
}

export function isDashboardStyle(style: InterfaceStyle): boolean {
  return style === 'dashboard' || isWorkbenchStyle(style);
}

export function getInterfaceStyle(): InterfaceStyle {
  if (typeof window === 'undefined') return DEFAULT_INTERFACE_STYLE;
  const stored = window.localStorage.getItem(STORAGE_INTERFACE_STYLE_KEY);
  return INTERFACE_STYLES.includes(stored as InterfaceStyle) ? (stored as InterfaceStyle) : DEFAULT_INTERFACE_STYLE;
}

export function applyInterfaceStyle(style: InterfaceStyle) {
  document.documentElement.dataset.interfaceStyle = style;
  window.localStorage.setItem(STORAGE_INTERFACE_STYLE_KEY, style);
  window.dispatchEvent(new Event('dataman-interface-style-change'));
}

export function getNextInterfaceStyle(style: InterfaceStyle): InterfaceStyle {
  const index = INTERFACE_STYLES.indexOf(style);
  return INTERFACE_STYLES[(index + 1) % INTERFACE_STYLES.length];
}
