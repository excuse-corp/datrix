import { DEFAULT_INTERFACE_STYLE, InterfaceStyle, getInterfaceStyle } from '@/utils/interface-style';
import { useEffect, useState } from 'react';

export function useInterfaceStyle() {
  const [style, setStyle] = useState<InterfaceStyle>(DEFAULT_INTERFACE_STYLE);
  useEffect(() => {
    const update = () => setStyle(getInterfaceStyle());
    update();
    window.addEventListener('dataman-interface-style-change', update);
    window.addEventListener('storage', update);
    return () => {
      window.removeEventListener('dataman-interface-style-change', update);
      window.removeEventListener('storage', update);
    };
  }, []);
  return style;
}
